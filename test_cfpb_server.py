import os
import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock

import pytest
from fastmcp.exceptions import ToolError

import cfpb_server

# These tests mock the HTTP layer, and _aggregations() writes whatever it gets to
# disk. Without this the fixtures overwrite the real cache and the server then
# serves two fake company names to live callers for a day.
cfpb_server._CACHE_FILE = Path(tempfile.mkdtemp(prefix="cfpb-test-")) / "aggs.json"

AGG_RESPONSE = {
    "aggregations": {
        "company": {
            "company": {
                "buckets": [
                    {"key": "BANK OF AMERICA, NATIONAL ASSOCIATION"},
                    {"key": "TRANSUNION INTERMEDIATE HOLDINGS, INC."},
                ]
            }
        }
    }
}

SOURCE = {
    "product": "Mortgage", "sub_product": "FHA mortgage", "issue": "Loan servicing",
    "sub_issue": None, "company": "BANK OF AMERICA, NATIONAL ASSOCIATION",
    "company_response": "Closed", "state": "CA", "date_received": "2024-01-01",
    "complaint_id": "123", "timely": "Yes", "tags": None,
    # fields that should be stripped:
    "submitted_via": "Web", "zip_code": "90210",
}

HIT = {"_index": "complaint-public-v1", "_id": "123", "_score": None,
       "_source": SOURCE, "sort": [1.0, "123"]}


def _mock_get(url, params=None, timeout=30):
    m = MagicMock()
    m.raise_for_status = MagicMock()
    if params and params.get("size") == 0:
        m.json.return_value = AGG_RESPONSE
    else:
        m.json.return_value = {"hits": {"hits": [HIT], "total": {"value": 1}}}
    return m


def _clear_cache():
    """Tests must hit the mocked HTTP layer, not a cache from a previous run."""
    cfpb_server._aggregations.cache_clear()
    cfpb_server._CACHE_FILE.unlink(missing_ok=True)


def test_match_company_fuzzy():
    _clear_cache()
    with patch("cfpb_server.SESSION.get", side_effect=_mock_get):
        result = cfpb_server.match_company_from_db("bank of america")
    assert result[0]["company"] == "BANK OF AMERICA, NATIONAL ASSOCIATION"
    assert result[0]["score"] == 100.0


def test_match_company_no_match():
    _clear_cache()
    with patch("cfpb_server.SESSION.get", side_effect=_mock_get):
        result = cfpb_server.match_company_from_db("zzzunknownzzzz")
    assert result == []


def test_fetch_complaints_strips_fields():
    _clear_cache()
    with patch("cfpb_server.SESSION.get", side_effect=_mock_get):
        results = cfpb_server.fetch_complaints(company="bank of america")
    assert len(results) == 1
    row = results[0]
    # kept fields present
    assert row["complaint_id"] == "123"
    assert row["product"] == "Mortgage"
    # stripped fields absent
    assert "submitted_via" not in row
    assert "zip_code" not in row


def test_fetch_complaint_by_id_unwraps_envelope():
    m = MagicMock()
    m.raise_for_status = MagicMock()
    m.json.return_value = {"took": 5, "_shards": {}, "hits": {"hits": [
        {"_source": {"complaint_id": "999", "product": "Credit card"}}]}}
    with patch("cfpb_server.SESSION.get", return_value=m):
        result = cfpb_server.fetch_complaint_by_id("999")
    assert result == {"complaint_id": "999", "product": "Credit card"}
    assert "took" not in result and "hits" not in result


def test_fetch_complaint_by_id_missing():
    m = MagicMock()
    m.raise_for_status = MagicMock()
    m.json.return_value = {"hits": {"hits": []}}
    with patch("cfpb_server.SESSION.get", return_value=m):
        assert "error" in cfpb_server.fetch_complaint_by_id("nope")


def test_valid_filter_values_rejects_unknown_field():
    result = cfpb_server.valid_filter_values("nonsense")
    assert "error" in result


def test_valid_filter_values_lists_products():
    _clear_cache()
    agg = {"aggregations": {"product": {"product": {"buckets": [
        {"key": "Mortgage"}, {"key": "Debt collection"}]}}}}
    m = MagicMock()
    m.raise_for_status = MagicMock()
    m.json.return_value = agg
    with patch("cfpb_server.SESSION.get", return_value=m):
        result = cfpb_server.valid_filter_values("product")
    assert result["values"] == ["Mortgage", "Debt collection"]
    assert result["count"] == 2


def test_ambiguous_company_returns_choices_not_results():
    """Two equally good candidates must come back as a shortlist, never as data."""
    _clear_cache()
    two_banks = {"aggregations": {"company": {"company": {"buckets": [
        {"key": "BANK OF AMERICA, NATIONAL ASSOCIATION"},
        {"key": "BANK OF AMERICA CORPORATION"},
    ]}}}}

    def _ambiguous_get(url, params=None, timeout=30, **kw):
        m = MagicMock()
        m.raise_for_status = MagicMock()
        m.json.return_value = two_banks if params and params.get("size") == 0 else {
            "hits": {"hits": [HIT], "total": {"value": 1}}}
        return m

    with patch("cfpb_server.SESSION.get", side_effect=_ambiguous_get):
        result = cfpb_server.fetch_complaints(company="bank of america")
    assert result.get("needs_company_choice") is True
    assert len(result["candidates"]) == 2, "both banks should be offered"
    assert "complaint_id" not in str(result), "must not return complaint data on a guess"


def test_exact_company_name_is_used_as_given():
    _clear_cache()
    with patch("cfpb_server.SESSION.get", side_effect=_mock_get):
        name, choice = cfpb_server._resolve_company("TRANSUNION INTERMEDIATE HOLDINGS, INC.")
    assert name == "TRANSUNION INTERMEDIATE HOLDINGS, INC."
    assert choice is None


def test_brand_alias_beats_fuzzy_word_overlap():
    """'chase bank' fuzzy-ranks CATHAY BANK first; the alias must win."""
    names = ["CATHAY BANK", "JPMORGAN CHASE & CO.", "TD BANK US HOLDING COMPANY", "U.S. BANCORP"]
    with patch("cfpb_server._bucket_keys", return_value=names):
        assert cfpb_server._resolve_company("Chase Bank") == ("JPMORGAN CHASE & CO.", None)
        assert cfpb_server._resolve_company("US Bank") == ("U.S. BANCORP", None)
        assert cfpb_server._resolve_company("U.S. Bank") == ("U.S. BANCORP", None)
        assert cfpb_server.find_company("chase bank")["resolved"] == "JPMORGAN CHASE & CO."


def test_alias_to_a_missing_company_falls_back_to_fuzzy():
    with patch("cfpb_server._bucket_keys", return_value=["CATHAY BANK"]):
        name, _ = cfpb_server._resolve_company("chase bank")
    assert name != "JPMORGAN CHASE & CO."


def test_unknown_company_reports_error():
    _clear_cache()
    with patch("cfpb_server.SESSION.get", side_effect=_mock_get):
        name, choice = cfpb_server._resolve_company("zzzunknownzzzz")
    assert name is None
    assert "error" in choice and choice["candidates"] == []


def test_find_company_resolves_a_clear_winner_without_asking():
    """A 100-vs-80 match must not tell the model to confirm: that is the whole point."""
    _clear_cache()
    with patch("cfpb_server.SESSION.get", side_effect=_mock_get):
        result = cfpb_server.find_company("bank of america")
    assert result["resolved"] == "BANK OF AMERICA, NATIONAL ASSOCIATION"
    assert "needs_company_choice" not in result
    assert "not ask the user to confirm" in result["note"]


def test_find_company_asks_when_candidates_are_close():
    _clear_cache()
    two_banks = {"aggregations": {"company": {"company": {"buckets": [
        {"key": "BANK OF AMERICA, NATIONAL ASSOCIATION"},
        {"key": "BANK OF AMERICA CORPORATION"}]}}}}

    def _get(url, params=None, timeout=30, **kw):
        m = MagicMock()
        m.raise_for_status = MagicMock()
        m.json.return_value = two_banks
        return m

    with patch("cfpb_server.SESSION.get", side_effect=_get):
        result = cfpb_server.find_company("bank of america")
    assert result["needs_company_choice"] is True
    assert "resolved" not in result
    assert len(result["candidates"]) == 2


def test_find_company_and_search_tools_agree():
    """One rule, not two: whatever find_company says, the search tool must do."""
    _clear_cache()
    with patch("cfpb_server.SESSION.get", side_effect=_mock_get):
        lookup = cfpb_server.find_company("bank of america")
        resolved, choice = cfpb_server._resolve_company("bank of america")
    assert lookup.get("resolved") == resolved and choice is None


STATS_RESPONSE = {
    "hits": {"total": {"value": 828208}},
    "aggregations": {
        "issue": {"issue": {"buckets": [
            {"key": "Incorrect information on your report", "doc_count": 437368},
            {"key": "Improper use of your report", "doc_count": 182344}]}},
        "state": {"state": {"buckets": [
            {"key": "TX", "doc_count": 828208}, {"key": "FL", "doc_count": 810044}]}},
        "product": {"product": {"buckets": [{"key": "Credit reporting", "doc_count": 800000}]}},
    },
}


def _stats_get(url, params=None, timeout=30, **kw):
    m = MagicMock()
    m.raise_for_status = MagicMock()
    if params and params.get("size") == 0 and "state" not in params:
        m.json.return_value = AGG_RESPONSE
    else:
        m.json.return_value = STATS_RESPONSE
    return m


def test_complaint_stats_returns_counts_not_records():
    _clear_cache()
    with patch("cfpb_server.SESSION.get", side_effect=_stats_get):
        result = cfpb_server.complaint_stats(state="TX")
    assert result["total_complaints"] == 828208
    assert result["breakdowns"]["issue"][0]["complaints"] == 437368
    assert "complaint_id" not in str(result), "stats must never carry records"


def test_complaint_stats_omits_filtered_field_breakdown():
    """The API's breakdowns ignore their own filter, so a filtered field's counts lie."""
    _clear_cache()
    with patch("cfpb_server.SESSION.get", side_effect=_stats_get):
        result = cfpb_server.complaint_stats(state="TX")
    assert "state" not in result["breakdowns"], "state breakdown would list other states"
    assert "state" in result["omitted_breakdowns"]
    assert "issue" in result["breakdowns"]


def test_complaint_stats_resolves_company_or_asks():
    _clear_cache()
    two_banks = {"aggregations": {"company": {"company": {"buckets": [
        {"key": "BANK OF AMERICA, NATIONAL ASSOCIATION"},
        {"key": "BANK OF AMERICA CORPORATION"}]}}}}

    def _get(url, params=None, timeout=30, **kw):
        m = MagicMock()
        m.raise_for_status = MagicMock()
        m.json.return_value = two_banks if params.get("size") == 0 and "company" not in params else STATS_RESPONSE
        return m

    with patch("cfpb_server.SESSION.get", side_effect=_get):
        result = cfpb_server.complaint_stats(company="bank of america")
    assert result.get("needs_company_choice") is True


def test_fetch_all_complaints_is_gone():
    assert not hasattr(cfpb_server, "fetch_all_complaints")


def test_sub_product_and_sub_issue_params_are_gone():
    """The API has no sub_product/sub_issue query parameters -- it drops them and returns
    the parent's total, so both tools reported e.g. 49,280 Bank of America checking
    complaints as 49,280 CDs when the real figure was 512. Measured across 12
    company/product/issue combinations: wrong by 1.0x to 96.3x, always HTTP 200. The
    working form is product='Mortgage<bullet>FHA mortgage'. They stay in KEEP because the
    API does return them as response fields."""
    import inspect
    for tool in (cfpb_server.fetch_complaints, cfpb_server.complaint_stats):
        params = inspect.signature(tool).parameters
        assert "sub_product" not in params, tool.__name__
        assert "sub_issue" not in params, tool.__name__
    assert "sub_product" in cfpb_server.KEEP and "sub_issue" in cfpb_server.KEEP


# --- product taxonomy groups -------------------------------------------------
# CFPB renamed its products twice and kept the old names live, so a single-value
# filter undercounts. These cover the widening and the rejection of bad values.

PRODUCT_AGGS = {
    "aggregations": {
        "product": {
            "product": {
                "buckets": [
                    {"key": "Credit card"},
                    {"key": "Credit card or prepaid card"},
                    {"key": "Prepaid card"},
                    {"key": "Mortgage"},
                    {"key": "Payday loan"},
                    {"key": "Payday loan, title loan, or personal loan"},
                    {"key": "Payday loan, title loan, personal loan, or advance loan"},
                ]
            }
        }
    }
}


def _mock_products(url, params=None, timeout=30):
    m = MagicMock()
    m.raise_for_status = MagicMock()
    if params and params.get("size") == 0 and "product" not in (params or {}):
        m.json.return_value = PRODUCT_AGGS
    else:
        m.json.return_value = {"hits": {"hits": [HIT], "total": {"value": 1}},
                               "aggregations": {}}
    return m


def test_renamed_product_widens_to_its_whole_group():
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_products) as g:
        result = cfpb_server.complaint_stats(product="Payday loan")
    sent = g.call_args.kwargs["params"]["product"]
    assert "Payday loan, title loan, personal loan, or advance loan" in sent, sent
    assert "product_note" in result


def test_merged_card_generation_is_claimed_by_sub_product_not_whole():
    """Credit and prepaid cards were merged 2017-2023 then split again. Grouping either
    live value with the whole merged bucket gave BOTH of them all 206,356 of it, so
    product="Prepaid card" reported 231,752 complaints when the real figure is 44,963."""
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_products) as g:
        cfpb_server.complaint_stats(product="Prepaid card")
    sent = g.call_args.kwargs["params"]["product"]
    assert "Credit card or prepaid card" not in sent, "claims the credit card half too"
    assert cfpb_server._CCP + "Payroll card" in sent, sent

    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_products) as g:
        cfpb_server.complaint_stats(product="Credit card")
    sent = g.call_args.kwargs["params"]["product"]
    assert "Credit card or prepaid card" not in sent, "claims the prepaid half too"
    assert cfpb_server._CCP + "Store credit card" in sent, sent
    # the two halves must not overlap, or a sum of both over-counts
    assert not (set(cfpb_server.PRODUCT_GROUPS[1][1:])
                & set(cfpb_server.PRODUCT_GROUPS[2][1:]))


def test_product_with_no_retired_name_is_left_alone():
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_products) as g:
        result = cfpb_server.complaint_stats(product="Mortgage")
    assert g.call_args.kwargs["params"]["product"] == ["Mortgage"]
    assert "product_note" not in result  # nothing to disclose, so stay quiet


def test_unknown_product_is_rejected_not_silently_zero():
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_products):
        with pytest.raises(ToolError) as e:
            cfpb_server.complaint_stats(product="Mortgages")
    assert "Mortgage" in str(e.value)  # names the value the caller probably meant


def test_bulleted_product_reaches_the_api():
    """The API takes a sub-product only as "Parent<bullet>Child" and the vocabulary lists
    parents alone, so validating the whole string would reject the one form that works:
    product="Mortgage<bullet>FHA mortgage" is 66,693 complaints, "Mortgage" is 471,538."""
    _clear_cache()
    value = "Mortgage" + cfpb_server.BULLET + "FHA mortgage"
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_products) as g:
        cfpb_server.complaint_stats(product=value)
    assert g.call_args.kwargs["params"]["product"] == [value]


def test_bulleted_product_is_not_widened():
    """A retired parent names its sub-products differently, so widening a bulleted value
    would send pairs the API has never heard of."""
    _clear_cache()
    value = "Credit card" + cfpb_server.BULLET + "General-purpose credit card"
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_products) as g:
        result = cfpb_server.complaint_stats(product=value)
    assert g.call_args.kwargs["params"]["product"] == [value]
    assert "product_note" not in result


def test_unknown_parent_is_still_rejected_through_a_bullet():
    """Splitting on the bullet must not become a way to smuggle a bad parent past."""
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_products):
        with pytest.raises(ToolError) as e:
            cfpb_server.complaint_stats(product="Mortgages" + cfpb_server.BULLET + "FHA")
    assert "Mortgage" in str(e.value)


def test_product_accepts_a_list():
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_products) as g:
        cfpb_server.complaint_stats(product=["Mortgage", "Payday loan"])
    sent = g.call_args.kwargs["params"]["product"]
    assert "Mortgage" in sent
    assert "Payday loan, title loan, personal loan, or advance loan" in sent


def test_fetch_complaints_widens_product_too():
    """The search tool and the counting tool must filter on the same set."""
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_products) as g:
        cfpb_server.fetch_complaints(product="Payday loan", size=1)
    sent = g.call_args.kwargs["params"]["product"]
    assert len(sent) == 3, sent


# --- issue taxonomy groups ---------------------------------------------------

ISSUE_AGGS = {
    "aggregations": {
        "issue": {
            "issue": {
                "buckets": [
                    {"key": "Incorrect information on your report"},
                    {"key": "Incorrect information on credit report"},
                    {"key": "Written notification about debt"},
                    {"key": "Balance transfer"},
                    {"key": "Balance transfer fee"},
                ]
            }
        }
    }
}


def _mock_issues(url, params=None, timeout=30):
    m = MagicMock()
    m.raise_for_status = MagicMock()
    if params and params.get("size") == 0 and "issue" not in (params or {}):
        m.json.return_value = ISSUE_AGGS
    else:
        m.json.return_value = {"hits": {"hits": [HIT], "total": {"value": 1}},
                               "aggregations": {}}
    return m


def test_renamed_issue_widens_to_its_group():
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_issues) as g:
        result = cfpb_server.complaint_stats(issue="Incorrect information on your report")
    assert "Incorrect information on credit report" in g.call_args.kwargs["params"]["issue"]
    assert "issue_note" in result


def test_similar_but_different_issues_are_not_merged():
    """'Balance transfer' scores 88.9 against 'Balance transfer fee' but is a different
    issue. Merging them would over-count, so only curated renames are grouped."""
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_issues) as g:
        result = cfpb_server.complaint_stats(issue="Balance transfer")
    assert g.call_args.kwargs["params"]["issue"] == ["Balance transfer"]
    assert "issue_note" not in result


def test_unknown_issue_is_rejected():
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_issues):
        with pytest.raises(ToolError) as e:
            cfpb_server.complaint_stats(issue="Incorrect info on my report")
    assert "issue" in str(e.value)


# --- enum filter fields ------------------------------------------------------
# tags, timely, submitted_via and the two response types are plain enums with no
# retired names, but the API answers a near miss with total=0 rather than an error,
# so a case slip reads as "no complaints found". Measured against TransUnion:
# submitted_via='web' -> 0 where 'Web' -> 5,529,524; timely='yes' -> 0 where
# 'Yes' -> 5,570,436; tags='Older Americans' -> 0 where 'Older American' -> 18,566.

ENUM_AGGS = {
    "aggregations": {
        "tags": {"tags": {"buckets": [
            {"key": "Servicemember"},
            {"key": "Older American"},
            {"key": "Older American, Servicemember"},
        ]}},
        "timely": {"timely": {"buckets": [{"key": "Yes"}, {"key": "No"}]}},
        "submitted_via": {"submitted_via": {"buckets": [
            {"key": "Web"}, {"key": "Phone"}, {"key": "Referral"},
        ]}},
        "company_response": {"company_response": {"buckets": [
            {"key": "Closed with explanation"},
            {"key": "Closed with non-monetary relief"},
            {"key": "Closed"},
        ]}},
        "company_public_response": {"company_public_response": {"buckets": [
            {"key": "Company chooses not to provide a public response"},
        ]}},
    }
}


def _mock_enums(url, params=None, timeout=30):
    m = MagicMock()
    m.raise_for_status = MagicMock()
    if params == {"size": 0}:          # the vocabulary fetch, which sends nothing else
        m.json.return_value = ENUM_AGGS
    else:
        m.json.return_value = {"hits": {"hits": [HIT], "total": {"value": 1}},
                               "aggregations": {}}
    return m


@pytest.mark.parametrize("field,typo,meant", [
    ("tags", "Older Americans", "Older American"),
    ("timely", "yes", "Yes"),
    ("submitted_via", "web", "Web"),
    ("company_response", "closed with explanation", "Closed with explanation"),
])
def test_mistyped_enum_filter_is_rejected_not_silently_zero(field, typo, meant):
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_enums):
        with pytest.raises(ToolError) as e:
            cfpb_server.complaint_stats(**{field: typo})
    assert meant in str(e.value)       # names the value the caller probably meant


def test_correct_enum_value_is_passed_through_unwidened():
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_enums) as g:
        result = cfpb_server.complaint_stats(timely="Yes", tags="Older American")
    sent = g.call_args.kwargs["params"]
    assert sent["timely"] == ["Yes"], sent
    assert sent["tags"] == ["Older American"], sent
    assert "product_note" not in result and "issue_note" not in result


def test_real_value_resembling_a_longer_one_is_not_rejected():
    """'Closed' is its own response type (17,611 complaints), not a truncation of
    'Closed with explanation'. Validation must let it through."""
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_enums) as g:
        cfpb_server.complaint_stats(company_response="Closed")
    assert g.call_args.kwargs["params"]["company_response"] == ["Closed"]


def test_fetch_complaints_validates_enum_filters_too():
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_enums):
        with pytest.raises(ToolError) as e:
            cfpb_server.fetch_complaints(submitted_via="web")
    assert "Web" in str(e.value)
    # the fifth field reaches only fetch_complaints, so it needs its own cover
    _clear_cache()
    with patch.object(cfpb_server.SESSION, "get", side_effect=_mock_enums):
        with pytest.raises(ToolError):
            cfpb_server.fetch_complaints(company_public_response="company chooses not to")


@pytest.mark.skipif(os.getenv("CFPB_LIVE") != "1",
                    reason="hits the live CFPB API; run with CFPB_LIVE=1")
def test_grouped_values_match_the_live_vocabulary():
    """PRODUCT_GROUPS and ISSUE_GROUPS are hand-typed. A typo, or a value CFPB retires
    from its aggregations, would make the server reject a legitimate filter."""
    cfpb_server._CACHE_FILE = Path(tempfile.mkdtemp(prefix="cfpb-live-")) / "aggs.json"
    _clear_cache()
    missing = [
        (field, value)
        for field, groups in cfpb_server.VALUE_GROUPS.items()
        for group in groups
        for value in group
        # only the parent half of a bulleted member is in the vocabulary, which is the
        # same half _expand_filter validates
        if value.split(cfpb_server.BULLET)[0] not in set(cfpb_server._bucket_keys(field))
    ]
    assert not missing, f"not in the CFPB vocabulary: {missing}"


def test_company_profile_prompt_keeps_the_rules_the_tools_rely_on():
    text = cfpb_server.company_profile("Navient")
    assert "needs_company_choice" in text      # must not guess the company
    assert "complaint_stats" in text           # numbers come from stats, not rows
    assert "unverified" in text                # allegations, not findings of fact
