from datetime import date
from unittest.mock import patch

import sweep


def test_company_key_joins_names_across_sources():
    assert sweep.company_key("Goosehead Insurance, Inc.  (GSHD)  (CIK 0001726978)") == "goosehead insurance"
    assert sweep.company_key("BANK OF AMERICA, NATIONAL ASSOCIATION") == sweep.company_key("Bank of America")
    assert sweep.company_key("TD Bank, N.A.") == sweep.company_key("TD Bank")


def test_score_explains_every_point():
    sigs = [sweep.signal("Acme", "state AG", "breach", "", "", size=999_999),
            sweep.signal("Acme Inc.", "CFPB", "complaint_spike", "", "", size=500, momentum=10)]
    total, reasons = sweep.score(sigs)
    # severity 2x10 + size 5*log10(1,000,000)=30 + momentum capped at 6x3=18 + 2 sources 10
    assert total == 20 + 30 + 18 + 10
    assert len(reasons) == 4


def test_rank_groups_one_company_and_sorts_by_score():
    leads = sweep.rank([
        sweep.signal("Acme Inc.", "state AG", "breach", "", ""),
        sweep.signal("ACME", "openFDA", "class_i_recall", "", ""),
        sweep.signal("Other", "NHTSA", "investigation", "", ""),
    ])
    assert [l["company"] for l in leads] == ["Acme Inc.", "Other"]
    assert leads[0]["sources"] == ["openFDA", "state AG"] and leads[0]["score"] == 30 + 10


def test_windows_shift_for_late_publishers():
    today = date(2026, 12, 31)
    assert sweep.window("breaches", 7, today) == (date(2026, 12, 25), today)
    assert sweep.window("complaint_spikes", 7, today) == (date(2026, 12, 10), date(2026, 12, 16))
    assert sweep.window("recalls", 7, today) == (date(2026, 12, 2), today)


def test_one_failing_source_does_not_lose_the_others():
    def boom(since, until):
        raise RuntimeError("down")
    ok = lambda since, until: [sweep.signal("Acme", "state AG", "breach", "", "")]
    with patch.dict(sweep.SOURCES, {"breaches": ok, "restatements": boom}, clear=True):
        r = sweep.run(7, today=date(2026, 12, 31))
    assert r["errors"] == {"restatements": "RuntimeError: down"}
    assert r["leads"][0]["company"] == "Acme"


def test_complaint_spike_uses_the_earlier_top_50_floor():
    now = {"breakdowns": {"company": [{"value": "Big", "complaints": 1000},
                                      {"value": "New", "complaints": 300},
                                      {"value": "Tiny", "complaints": 90}]}}
    before = {"breakdowns": {"company": [{"value": "Big", "complaints": 900},
                                         {"value": "Other", "complaints": 100}]}}
    with patch.object(sweep.cfpb_server, "complaint_stats", side_effect=[now, before]):
        out = sweep.complaint_spikes(date(2026, 12, 10), date(2026, 12, 16))
    # Big rose only 1.1x; New was outside the earlier top 50 so at most 100 -> 3x; Tiny is under 100.
    assert [(s["company"], s["momentum"]) for s in out] == [("New", 3.0)]


def test_restatements_keep_only_filings_tagged_item_402():
    filings = {"filings": [{"company": "A", "items": ["4.02"], "filing_date": "2026-12-01", "url": "u"},
                           {"company": "B", "items": ["3.02"], "filing_date": "2026-12-01", "url": "v"}]}
    with patch.object(sweep.sec_server, "search_filings", return_value=filings):
        assert [s["company"] for s in sweep.restatements(date(2026, 12, 1), date(2026, 12, 31))] == ["A"]


def test_recall_units_parsed_from_quantity_text():
    recalls = {"recalls": [{"firm": "F", "quantity": "11,031 units", "recall_number": "Z-1", "reason": "r"},
                           {"firm": "G", "quantity": None, "recall_number": "Z-2", "reason": None}]}
    with patch.object(sweep.openfda_server, "search_recalls", return_value=recalls):
        out = sweep.recalls(date(2026, 12, 1), date(2026, 12, 31))
    assert [s["size"] for s in out[:2]] == [11031, None]


def test_cpsc_recalls_one_signal_per_recall_with_firm_and_units():
    raw = [{"RecallID": 1, "RecallNumber": "27162", "RecallDate": "2026-12-31T00:00:00", "URL": "https://cpsc/1",
            "Title": "Amazon Recalls Kids' Clogs Due to Choking Hazard",
            "Products": [{"Name": "Clogs", "NumberOfUnits": "About 5,633 (In addition, about 14 were sold in Canada)"}],
            "Hazards": [{"Name": "Rivets can detach."}], "Injuries": [{"Name": "None reported"}]},
           {"RecallID": 2, "RecallNumber": "27163", "RecallDate": "2026-12-31T00:00:00", "URL": None,
            "Title": "Heaters Recalled Due to Fire Hazard", "Products": [{"NumberOfUnits": ""}]}]
    with patch.object(sweep.cpsc_server, "_get", return_value=raw) as get:
        out = sweep.cpsc_recalls(date(2026, 12, 18), date(2026, 12, 31))
    get.assert_called_once_with(RecallDateStart="2026-12-18", RecallDateEnd="2026-12-31")
    assert [(s["company"], s["size"], s["severity"], s["evidence"]) for s in out] == [
        ("Amazon", 5633, 3, "https://cpsc/1"), ("Heaters Recalled Due to Fire Hazard", None, 3, "27163")]
    assert "Rivets can detach. Injuries: None reported" in out[0]["summary"]
    # weekly publisher: a 7-day sweep still looks back 14 days
    assert sweep.window("cpsc_recalls", 7, date(2026, 12, 31)) == (date(2026, 12, 18), date(2026, 12, 31))


def test_breaches_keep_state_notices_and_leave_hhs_only_groups_out():
    groups = {"results": [
        {"organization": "Clinic", "latest": "2026-12-20", "states": ["washington", "hhs"],
         "washington": [{"washingtonians_affected": 900, "industry": "Health"}], "california": [],
         "hhs": [{"individuals_affected": 50_000}]},
        {"organization": "HHS Only", "latest": "2026-11-20", "states": ["hhs"],
         "washington": [], "california": [], "hhs": [{"individuals_affected": 7_000}]},
    ]}
    with patch.object(sweep.breach_server, "search_breaches", return_value=groups):
        out = sweep.breaches(date(2026, 12, 1), date(2026, 12, 31))
    assert [(s["company"], s["size"], s["severity"], s["summary"]) for s in out] == [
        ("Clinic", 900, 3, "Breach notice in washington; 900 Washington residents; health data")]


def test_health_breaches_one_signal_per_hhs_report_in_a_lagged_window():
    rows = [{"organization": "Kern Medical", "individuals_affected": 286_645, "submitted": date(2026, 11, 20),
             "breach_type": "Hacking/IT Incident", "entity_type": "Healthcare Provider"},
            {"organization": "Old Clinic", "individuals_affected": 900, "submitted": date(2026, 9, 1),
             "breach_type": None, "entity_type": None}]
    with patch.object(sweep.breach_server, "_hhs_rows", return_value=rows):
        out = sweep.health_breaches(*sweep.window("health_breaches", 7, date(2026, 12, 31)))
    assert [(s["company"], s["source"], s["size"], s["severity"]) for s in out] == [
        ("Kern Medical", "HHS", 286_645, 3)]  # Sept is outside the 60-day window
    assert "286,645 individuals affected nationally (Hacking/IT Incident" in out[0]["summary"]
    # a breach in a state list and at HHS is two sources for the same company
    leads = sweep.rank(out + [sweep.signal("Kern Medical", "state AG", "breach", "", "")])
    assert leads[0]["sources"] == ["HHS", "state AG"]
