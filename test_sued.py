from datetime import date
from unittest.mock import MagicMock, patch

import sued
import sweep


def _resp(status, body, headers=None):
    r = MagicMock(status_code=status, headers=headers or {})
    r.json.return_value = body
    return r


DOCKETS = {"results": [
    {"caseName": "Latonya Yvette Avant", "suitNature": "", "court_id": "ganb", "dateFiled": "2026-12-31",
     "docket_absolute_url": "/docket/1/"},
    {"caseName": "Abramczyk v. Avant, LLC", "suitNature": "", "court_id": "ilnd", "dateFiled": "2026-12-23",
     "docket_absolute_url": "/docket/2/"},
    {"caseName": "Avant, LLC v. Smith", "suitNature": "190 Contract: Other", "court_id": "ilnd",
     "dateFiled": "2026-12-20", "docket_absolute_url": "/docket/3/"},
    {"caseName": "Hunley v. Avant, LLC", "suitNature": "442 Civil Rights: Jobs", "court_id": "tnwd",
     "dateFiled": "2026-12-03", "docket_absolute_url": "/docket/4/"},
]}


def test_check_keeps_only_relevant_suits_against_the_company():
    session = MagicMock()
    session.get.return_value = _resp(200, DOCKETS)
    out = sued.check(session, "avant", date(2026, 11, 1))
    # dropped: a bankruptcy with no "v.", Avant as plaintiff, and an employment suit
    assert [s["case"] for s in out["suits"]] == ["Abramczyk v. Avant, LLC"]
    assert out["suits"][0]["url"] == "https://www.courtlistener.com/docket/2/"
    assert session.get.call_args.kwargs["params"]["q"] == 'caseName:("avant")'


def test_check_waits_out_a_429_once():
    session = MagicMock()
    session.get.side_effect = [_resp(429, {}, {"Retry-After": "3"}), _resp(200, {"results": []})]
    with patch.object(sued.time, "sleep") as sleep:
        assert sued.check(session, "acme", date(2026, 11, 1))["suits"] == []
    sleep.assert_called_once_with(3)


def report():
    leads = sweep.rank([sweep.signal("Avant, LLC", "state AG", "breach", "", "", size=596_917),
                        sweep.signal("Quiet Co", "state AG", "breach", "", "", size=100_000),
                        sweep.signal("Vehicle: Door handles", "NHTSA", "investigation", "", "")])
    return {"since": "2026-12-02", "until": "2026-12-31", "signals": 3, "errors": {}, "leads": leads}


def test_apply_halves_sued_leads_skips_vehicles_and_reranks():
    found = {"checked_since": "2026-11-02", "suits": [{"case": "Abramczyk v. Avant, LLC"}]}
    none = {"checked_since": "2026-11-02", "suits": []}
    with patch.object(sued, "check", side_effect=[found, none]) as check, patch.object(sued.time, "sleep"):
        r = sued.apply(report(), "tok", sweep.company_key)
    assert [c.args[1] for c in check.call_args_list] == ["avant", "quiet"]  # vehicle lead not searched
    assert check.call_args_list[0].args[2] == date(2026, 11, 2)  # 30 days before the sweep window
    assert [l["company"] for l in r["leads"]][:2] == ["Quiet Co", "Avant, LLC"]
    assert r["leads"][1]["reasons"][-1].endswith("x0.5")


def test_apply_without_token_leaves_report_unchanged():
    r = sued.apply(report(), "", sweep.company_key)
    assert r["court_check"].startswith("skipped") and "court" not in r["leads"][0]


def test_failed_lookup_is_recorded_not_raised():
    with patch.object(sued, "check", side_effect=sued.requests.ConnectionError("down")), \
         patch.object(sued.time, "sleep"):
        r = sued.apply(report(), "tok", sweep.company_key, top=1)
    assert r["leads"][0]["court"]["error"].startswith("ConnectionError")
