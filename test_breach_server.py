from datetime import date
from unittest.mock import patch

import pytest
from fastmcp.exceptions import ToolError

import breach_server as s

CA = [
    {"organization": "TD Bank, N.A.", "breach_dates": "03/30/2012", "reported": date(2012, 10, 8), "notice_url": "u1"},
    {"organization": "Vagaro", "breach_dates": "10/23/2026", "reported": date(2026, 12, 21), "notice_url": "u2"},
    {"organization": "Vagaro Inc.", "breach_dates": None, "reported": date(2026, 3, 1), "notice_url": "u3"},
    {"organization": "Undated Co", "breach_dates": None, "reported": None, "notice_url": "u4"},
]
WA = [{"name": "Vagaro", "washingtoniansaffected": "71910", "databreachcause": "Unauthorized Access",
       "industrytype": "Business", "datestart": "2026-10-23T00:00:00.000",
       "datesubmitted": "2026-12-21T00:00:00.000", "dayselapsedbeforenotification": "59"}]


@pytest.fixture(autouse=True)
def ca():
    with patch.object(s, "_ca_rows", return_value=CA):
        yield


def test_norm_drops_legal_suffixes_and_punctuation():
    assert s._norm("TD Bank, N.A.") == s._norm("td bank") == "td bank"
    assert s._norm("The Vagaro Inc.") == "vagaro"


def test_wa_where_escapes_quotes_and_combines_filters():
    w = s._wa_where("O'Reilly", date(2026, 1, 1), None, 1000)
    assert w == ("upper(name) like '%O''REILLY%' AND datesubmitted >= '2026-01-01T00:00:00' "
                 "AND washingtoniansaffected >= 1000")
    assert s._wa_where("", None, None) == "1=1"


def test_ca_match_filters_dates_and_skips_undated_rows():
    assert [r["notice_url"] for r in s._ca_match("vagaro", date(2026, 6, 1), None)] == ["u2"]
    assert len(s._ca_match("", date(2000, 1, 1), None)) == 3  # undated row dropped


def test_search_groups_states_by_organization():
    with patch.object(s, "_wa", return_value=WA):
        out = s.search_breaches("Vagaro")
    assert out["organizations_found"] == 1  # "Vagaro" and "Vagaro Inc." in both states
    g = out["results"][0]
    assert g["states"] == ["washington", "california"] and g["latest"] == "2026-12-21"
    assert g["washington"][0]["washingtonians_affected"] == 71910
    assert len(g["california"]) == 2


def test_search_needs_a_filter_and_valid_dates():
    with pytest.raises(ToolError, match="organization"):
        s.search_breaches()
    with pytest.raises(ToolError, match="YYYY-MM-DD"):
        s.search_breaches(since="12/01/2026")


def test_stats_counts_california_repeat_filers():
    def wa(params):
        if "$group" in params:
            return [{params["$group"]: "X", "notices": "2", "affected": "10"}]
        if "$select" in params:
            return [{"notices": "2", "affected": "10.0"}]
        return WA
    with patch.object(s, "_wa", side_effect=wa):
        out = s.breach_stats(since="2026-01-01")
    assert out["washington"]["notices"] == 2 and out["washington"]["residents_affected"] == 10
    assert out["washington"]["by_cause"] == {"X": {"notices": 2, "affected": 10}}
    assert out["california"]["notices"] == 2
    assert out["california"]["by_month"] == {"2026-03": 1, "2026-12": 1}
    assert list(out["california"]["repeat_filers"].values()) == [2]
