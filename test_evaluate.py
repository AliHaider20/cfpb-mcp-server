from datetime import date
from unittest.mock import MagicMock, patch

import evaluate
import sued
import sweep


def test_check_passes_filed_before_only_when_given():
    session = MagicMock()
    session.get.return_value = MagicMock(status_code=200, json=lambda: {"results": []})
    sued.check(session, "acme", date(2026, 5, 2), date(2026, 8, 30))
    assert session.get.call_args.kwargs["params"]["filed_before"] == "2026-08-30"
    sued.check(session, "acme", date(2026, 5, 2))
    assert "filed_before" not in session.get.call_args.kwargs["params"]


def test_pick_skips_vehicles_and_groups_never_overlap():
    leads = sweep.rank([sweep.signal("A", "SEC EDGAR", "restatement", "", ""),
                        sweep.signal("Vehicle: brakes", "NHTSA", "investigation", "", ""),
                        sweep.signal("B", "state AG", "breach", "", ""),
                        sweep.signal("C", "CFPB", "complaint_spike", "", "")])
    top, bottom = evaluate.pick(leads, 2)
    assert [l["company"] for l in top] == ["A", "B"]
    assert [l["company"] for l in bottom] == ["C"]


def test_metrics_exclude_failed_lookups():
    rows = [{"as_of": "2026-06-01", "group": "top", "kind": "breach", "sued": True},
            {"as_of": "2026-06-01", "group": "top", "kind": "breach", "error": "HTTPError: 503"},
            {"as_of": "2026-06-01", "group": "bottom", "kind": "breach", "sued": False},
            {"as_of": "2026-07-01", "group": "top", "kind": "restatement", "sued": False}]
    m = evaluate.metrics(rows)
    assert m["by_date"]["2026-06-01"]["top"] == {"sued": 1, "checked": 1, "failed": 1, "rate": 1.0}
    assert m["overall"]["top"] == {"sued": 1, "checked": 2, "failed": 1, "rate": 0.5}
    assert m["by_kind"]["breach"]["checked"] == 2 and m["by_kind"]["restatement"]["rate"] == 0.0
    assert (m["checked"], m["failed"]) == (3, 1)
    assert evaluate.fmt(m["overall"]["top"]) == "1/2 (50%), 1 failed"


def test_evaluate_replays_each_date_and_checks_suits_in_the_window():
    leads = sweep.rank([sweep.signal("Acme Inc.", "SEC EDGAR", "restatement", "", ""),
                        sweep.signal("Acme", "CFPB", "complaint_spike", "", ""),
                        sweep.signal("Quiet Co", "state AG", "breach", "", "")])
    report = {"since": "2026-05-03", "until": "2026-06-01", "signals": 3, "errors": {}, "leads": leads}
    found = {"suits": [{"case": "Doe v. Acme Inc.", "url": "u", "court": "nysd", "filed": "2026-07-01"}]}
    with patch.object(sweep, "run", return_value=report) as run, \
         patch.object(sued, "check", side_effect=[found, sued.requests.ConnectionError("down")]) as check, \
         patch.object(evaluate.time, "sleep") as sleep:
        ev = evaluate.evaluate([date(2026, 6, 1)], 30, 1, "session")
    run.assert_called_once_with(days=30, today=date(2026, 6, 1))
    assert check.call_args_list[0].args == ("session", "acme", date(2026, 5, 2), date(2026, 8, 30))
    sleep.assert_called_once_with(sued.MIN_GAP_SECONDS)
    top, bottom = ev["leads"]
    assert (top["group"], top["kind"], top["sued"]) == ("top", "restatement", True)  # highest-severity signal
    assert bottom["error"].startswith("ConnectionError")
    assert ev["metrics"]["overall"]["bottom"] == {"sued": 0, "checked": 0, "failed": 1, "rate": None}
    md = evaluate.markdown(ev)
    assert "| **all** | **1/1 (100%)** | **0/0, 1 failed** |" in md and "Doe v. Acme Inc." in md
