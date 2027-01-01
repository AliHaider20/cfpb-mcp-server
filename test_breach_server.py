from datetime import date
from unittest.mock import MagicMock, patch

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
# The portal's export: the name and business associate columns have junk headers.
HHS_HEADER = ('"javax.faces.component.UIPanel@51ff831f","State","Covered Entity Type","Individuals Affected",'
              '"Breach Submission Date","Type of Breach","Location of Breached Information",'
              '"javax.faces.component.UIPanel@56bb6cf2","Web Description"\n')
HHS_ROWS = ('"Vagaro, Inc. ","CA","Business Associate","120000","12/28/2026","Hacking/IT Incident",'
            '"Network Server","Yes","The BA reported a ransomware attack."\n'
            '"Valley Family Health Care, Inc. ","ID","Healthcare Provider","117810","11/18/2026",'
            '"Hacking/IT Incident","Email, Network Server","No",""\n')
HHS_OLD = '"Old Clinic","","Healthcare Provider","","10/21/2009","Loss, Theft","Laptop","No",""\n'
HHS_CSV = HHS_HEADER + HHS_ROWS + HHS_OLD


@pytest.fixture(autouse=True)
def lists():
    # With _ca_rows patched, only the HHS list still goes through the disk cache.
    with patch.object(s, "_ca_rows", return_value=CA), patch.object(s, "_cached", return_value=HHS_CSV):
        yield


def test_norm_drops_legal_suffixes_and_punctuation():
    assert s._norm("TD Bank, N.A.") == s._norm("td bank") == "td bank"
    assert s._norm("The Vagaro Inc.") == "vagaro"


def test_wa_where_escapes_quotes_and_combines_filters():
    w = s._wa_where("O'Reilly", date(2026, 1, 1), None, 1000)
    assert w == ("upper(name) like '%O''REILLY%' AND datesubmitted >= '2026-01-01T00:00:00' "
                 "AND washingtoniansaffected >= 1000")
    assert s._wa_where("", None, None) == "1=1"


def test_match_filters_dates_and_skips_undated_rows():
    assert [r["notice_url"] for r in s._match(CA, "reported", "vagaro", date(2026, 6, 1), None)] == ["u2"]
    assert len(s._match(CA, "reported", "", date(2000, 1, 1), None)) == 3  # undated row dropped


def test_hhs_rows_parse_the_export():
    vagaro, valley, old = s._hhs_rows()
    assert vagaro == {"organization": "Vagaro, Inc.", "state": "CA", "entity_type": "Business Associate",
                      "individuals_affected": 120000, "submitted": date(2026, 12, 28),
                      "breach_type": "Hacking/IT Incident", "location": "Network Server",
                      "business_associate_present": True, "description": "The BA reported a ransomware attack."}
    assert valley["description"] is None and valley["business_associate_present"] is False
    assert old["state"] is None and old["individuals_affected"] is None


def test_hhs_download_replays_the_portal_forms():
    link = "{{'ocrForm:{0}':'ocrForm:{0}'}},'');return false\">"
    vs = '<input type="hidden" name="javax.faces.ViewState" id="j_id1:javax.faces.ViewState:0" value="{}" />'
    export = link.format("j_idt384") + '<img id="ocrForm:j_idt385" src="csv.png" alt="CSV" title="Export as CSV" />'
    front = vs.format("1:1") + link.format("j_idt39") + "View HIPAA Breach Reports</a>"
    page = vs.format("2:2") + '<input id="ocrForm:j_idt31_activeIndex" type="hidden" />' + export
    tab = '<update id="j_id1:javax.faces.ViewState:0"><![CDATA[3:3]]></update>' + export.replace("384", "390")
    web = MagicMock()
    web.get.return_value.text = front
    web.post.side_effect = [MagicMock(text=t) for t in (page, HHS_HEADER + HHS_ROWS, tab, HHS_HEADER + HHS_OLD)]
    with patch.object(s.requests, "Session", return_value=web):
        assert s._hhs_download() == HHS_CSV  # one header row
    calls = web.post.call_args_list
    assert calls[0].kwargs["files"]["ocrForm:j_idt39"] == (None, "ocrForm:j_idt39")
    assert calls[1].kwargs["files"]["javax.faces.ViewState"] == (None, "2:2")
    assert calls[2].kwargs["data"]["ocrForm:j_idt31_newTab"] == "ocrForm:j_idt31:archiveTab"
    archive = calls[3].kwargs["files"]
    assert archive["ocrForm:j_idt390"] == (None, "ocrForm:j_idt390") and archive["javax.faces.ViewState"] == (None, "3:3")
    assert archive["ocrForm:j_idt31_activeIndex"] == (None, "1")


def test_hhs_download_rejects_an_error_page():
    web = MagicMock()
    web.get.return_value.text = "<html>Service Unavailable</html>"
    with patch.object(s.requests, "Session", return_value=web), pytest.raises(ToolError, match="portal changed"):
        s._hhs_download()


def test_search_groups_states_and_hhs_by_organization():
    with patch.object(s, "_wa", return_value=WA):
        out = s.search_breaches("Vagaro")
    assert out["organizations_found"] == 1  # "Vagaro", "Vagaro Inc." and "Vagaro, Inc. " everywhere
    g = out["results"][0]
    assert g["states"] == ["washington", "california", "hhs"] and g["latest"] == "2026-12-28"
    assert g["washington"][0]["washingtonians_affected"] == 71910
    assert len(g["california"]) == 2
    assert g["hhs"][0]["individuals_affected"] == 120000 and g["hhs"][0]["submitted"] == "2026-12-28"


def test_search_dates_apply_to_hhs_and_washington_minimum_drops_it():
    with patch.object(s, "_wa", return_value=[]):
        feed = s.search_breaches(since="2026-11-01", until="2026-11-30")
        assert [g["organization"] for g in feed["results"]] == ["Valley Family Health Care, Inc."]
        assert s.search_breaches(since="2026-01-01", min_washingtonians_affected=1)["results"] == []


def test_search_needs_a_filter_and_valid_dates():
    with pytest.raises(ToolError, match="organization"):
        s.search_breaches()
    with pytest.raises(ToolError, match="YYYY-MM-DD"):
        s.search_breaches(since="12/01/2026")


def test_stats_counts_california_and_hhs():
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
    hhs = out["hhs"]  # the 2009 notice is outside the period
    assert hhs["notices"] == 2 and hhs["individuals_affected"] == 237810
    assert hhs["by_breach_type"] == {"Hacking/IT Incident": {"notices": 2, "affected": 237810}}
    assert hhs["by_entity_type"] == {"Business Associate": {"notices": 1, "affected": 120000},
                                     "Healthcare Provider": {"notices": 1, "affected": 117810}}
    assert [x["organization"] for x in hhs["largest"]] == ["Vagaro, Inc.", "Valley Family Health Care, Inc."]
    assert hhs["largest"][0]["submitted"] == "2026-12-28"


def test_wa_retries_server_errors_then_gives_up():
    bad, good = MagicMock(status_code=500), MagicMock(status_code=200)
    bad.raise_for_status.side_effect = s.requests.HTTPError("500")
    good.json.return_value = WA
    with patch.object(s.SESSION, "get", side_effect=[bad, good]) as get, patch.object(s.time, "sleep"):
        assert s._wa({"$limit": 1}) == WA
    assert get.call_count == 2
    with patch.object(s.SESSION, "get", return_value=bad) as get, patch.object(s.time, "sleep"):
        with pytest.raises(s.requests.HTTPError):
            s._wa({"$limit": 1})
    assert get.call_count == 3
