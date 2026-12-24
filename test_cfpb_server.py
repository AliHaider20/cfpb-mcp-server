import tempfile
from pathlib import Path
from unittest.mock import patch, MagicMock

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
