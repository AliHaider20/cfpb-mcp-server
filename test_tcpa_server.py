import os
from unittest.mock import MagicMock, patch

import pytest
from fastmcp.exceptions import ToolError

import tcpa_server as t

VOCAB = {
    "issue": ("Unwanted Calls", "Robocalls", "Billing",
              "Telemarketing (including do not call and spoofing)", "Junk Faxes"),
    "call_type": ("Prerecorded Voice", "Text Message"),
    "method": ("Wired",),
}


@pytest.fixture(autouse=True)
def vocab():
    with patch("tcpa_server._fcc_values", side_effect=lambda f: VOCAB[f]):
        yield


def _resp(payload, status=200):
    m = MagicMock(status_code=status)
    m.json.return_value = payload
    return m


@pytest.mark.parametrize("raw", ["217-863-7210", "(217) 863 7210", "+1 217.863.7210", "2178637210"])
def test_phone_any_format_normalises(raw):
    assert t._phone10(raw) == "2178637210"


@pytest.mark.parametrize("raw", ["06/10/2026", "123", ""])
def test_phone_rejects_non_numbers(raw):
    with pytest.raises(ToolError):
        t._phone10(raw)


def test_where_defaults_to_tcpa_issues_and_matches_both_numbers():
    where, applied = t._fcc_where(None, None, None, "ca", "(217) 863-7210",
                                  "2026-01-01", "2026-01-31")
    assert applied["issue"] == list(t.TCPA_ISSUES)
    assert "state = 'CA'" in where
    assert "advertiser_business_phone_number = '217-863-7210' OR caller_id_number = '217-863-7210'" in where
    assert "date_created < '2026-02-01'" in where, "max date must include its whole day"


def test_issue_all_drops_the_issue_filter():
    where, applied = t._fcc_where("all", None, None, None, None, None, None)
    assert where == "" and "issue" not in applied


def test_near_miss_value_is_rejected_not_silently_zero():
    with pytest.raises(ToolError, match="Valid values"):
        t._fcc_where("robocalls", None, None, None, None, None, None)


def test_quote_escapes_single_quotes():
    assert t._quote("O'Brien") == "'O''Brien'"


def test_bad_state_and_date_rejected():
    with pytest.raises(ToolError):
        t._fcc_where(None, None, None, "Narnia", None, None, None)
    with pytest.raises(ToolError):
        t._fcc_where(None, None, None, None, None, "last week", None)


def test_stats_skips_breakdowns_for_filtered_fields():
    calls = []

    def fake_get(url, params=None, timeout=60):
        calls.append(params)
        if params["$select"] == "count(*) AS n":
            return _resp([{"n": "42"}])
        col = params["$group"]
        return _resp([{col: "x", "n": "7"}])

    with patch("tcpa_server.SESSION.get", side_effect=fake_get):
        out = t.fcc_complaint_stats(state="CA", phone_number="2178637210")
    assert out["total_complaints"] == 42
    assert set(out["breakdowns"]) == {"call_type", "method"}
    assert {"issue", "state", "advertiser_number", "caller_id_number"} <= set(out["omitted_breakdowns"])
    assert all("!= ''" in c["$where"] for c in calls[1:]), "blank values must not rank"


def test_ftc_needs_a_key():
    with patch.dict(os.environ, {}, clear=True), pytest.raises(ToolError, match="api.data.gov"):
        t.ftc_dnc_complaints()


def test_ftc_drops_shifted_rows_and_sends_documented_params():
    good = {"company-phone-number": "4244382092", "created-date": "2026-12-21 15:13:04",
            "violation-date": "2026-12-21 11:09:00", "consumer-state": "Illinois",
            "consumer-area-code": "312", "subject": "Debt", "recorded-message-or-robocall": "Y"}
    shifted = {"company-phone-number": "06/10/2026", "created-date": "20261235",
               "consumer-state": "Transcend Therapeutics, Inc."}
    sent = {}

    def fake_get(url, params=None, timeout=60):
        sent.update(params)
        return _resp({"data": [{"attributes": shifted}, {"attributes": good},
                               {"attributes": {**good, "company-phone-number": ""}}]})

    with patch.dict(os.environ, {"FTC_API_KEY": "k"}), \
            patch("tcpa_server.SESSION.get", side_effect=fake_get):
        out = t.ftc_dnc_complaints(is_robocall=True, date_received_min="2026-12-01")

    assert out["dropped_corrupt_rows"] == 1, "only the shifted row is dropped"
    assert out["complaints"][1]["company_phone_number"] is None, "blank number is still a complaint"
    assert out["complaints"][:1] == [{
        "company_phone_number": "4244382092", "date_received": "2026-12-21",
        "violation_date": "2026-12-21", "consumer_state": "Illinois",
        "consumer_area_code": "312", "subject": "Debt", "robocall": True}]
    assert sent["is_robocall"] == '"true"'
    assert sent["created_date_from"] == '"2026-12-01 00:00:00"', "date-only matches nothing"
    assert sent["created_date_to"].endswith(' 23:59:59"'), "FTC requires both ends of a range"


def test_ftc_filter_it_ignored_is_an_error_not_wrong_rows():
    """Live behaviour: with state set, the FTC drops the date range and returns other dates."""
    row = {"company-phone-number": "5128619850", "created-date": "2026-12-21 15:00:00",
           "consumer-state": "Texas", "consumer-area-code": "512",
           "recorded-message-or-robocall": "N"}
    sent = {}

    def fake_get(url, params=None, timeout=60):
        sent.update(params)
        return _resp({"data": [{"attributes": row}]})

    with patch.dict(os.environ, {"FTC_API_KEY": "k"}), \
            patch("tcpa_server.SESSION.get", side_effect=fake_get):
        with pytest.raises(ToolError, match="date_received_max"):
            t.ftc_dnc_complaints(state="TX", date_received_min="2026-12-10",
                                 date_received_max="2026-12-12")
        assert sent["state"] == '"Texas"', "two-letter code is sent as the FTC's full name"
        assert t.ftc_dnc_complaints(state="TX")["complaints"][0]["consumer_state"] == "Texas"


def test_ftc_rate_limit_is_a_clear_error():
    with patch.dict(os.environ, {"FTC_API_KEY": "k"}), \
            patch("tcpa_server.SESSION.get", return_value=_resp({}, status=429)):
        with pytest.raises(ToolError, match="rate limit"):
            t.ftc_dnc_complaints()
