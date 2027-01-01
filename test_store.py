import sqlite3
from contextlib import closing

import store
import sweep


def _lead(company, score, *evidence, suits=()):
    return {"company": company, "score": score, "reasons": [], "sources": ["state AG"],
            "signals": [sweep.signal(company, "state AG", "breach", "s", e) for e in evidence],
            "court": {"checked_since": "2026-11-01", "suits": list(suits)}}


def _report(until, *leads):
    return {"since": "2026-12-01", "until": until, "signals": 1, "errors": {}, "leads": list(leads)}


def _run(db, report):
    store.annotate(db, report, sweep.company_key)
    store.save(db, report, sweep.company_key)
    return report


def test_empty_db_marks_every_lead_new(tmp_path):
    r = store.annotate(tmp_path / "h.sqlite", _report("2026-12-31", _lead("Acme Inc.", 30, "e1")), sweep.company_key)
    assert r["previous_run"] is None
    lead = r["leads"][0]
    assert (lead["is_new"], lead["first_seen"], lead["previous_score"], lead["new_evidence"]) == (
        True, "2026-12-31", None, ["e1"])
    assert "## New since last run (none, this is the first): 1 new companies" in sweep.markdown(r)


def test_seen_lead_shows_score_change_and_only_new_evidence(tmp_path):
    db = tmp_path / "h.sqlite"
    _run(db, _report("2026-12-30", _lead("Acme Inc.", 30, "e1"), _lead("Beta", 20, "b1")))
    r = _run(db, _report("2026-12-31", _lead("ACME", 40, "e1", "e2", "e2"), _lead("Gamma", 10, "g1")))
    acme, gamma = r["leads"]
    assert r["previous_run"] == "2026-12-30"
    assert (acme["is_new"], acme["first_seen"], acme["previous_score"], acme["new_evidence"]) == (
        False, "2026-12-30", 30, ["e2"])
    assert (gamma["is_new"], gamma["first_seen"], gamma["previous_score"]) == (True, "2026-12-31", None)
    md = sweep.markdown(r)
    assert "1 new companies, 1 with new evidence" in md and "- NEW: Gamma (score 10)" in md
    assert "## 1. ACME (score 40, +10 vs last run)" in md and "## 2. NEW: Gamma (score 10)" in md


def test_previous_score_comes_from_the_latest_run_only(tmp_path):
    db = tmp_path / "h.sqlite"
    _run(db, _report("2026-12-29", _lead("Acme", 30, "e1")))
    _run(db, _report("2026-12-30", _lead("Beta", 20, "b1")))
    acme = _run(db, _report("2026-12-31", _lead("Acme", 35, "e1")))["leads"][0]
    # seen before, so not new, but absent from the last run: no score change to show
    assert (acme["is_new"], acme["first_seen"], acme["previous_score"], acme["new_evidence"]) == (
        False, "2026-12-29", None, [])


def test_same_day_rerun_replaces_that_day(tmp_path):
    db = tmp_path / "h.sqlite"
    _run(db, _report("2026-12-30", _lead("Old", 5, "o1")))
    first = _run(db, _report("2026-12-31", _lead("Acme", 30, "e1")))
    again = _run(db, _report("2026-12-31", _lead("Acme", 30, "e1"), _lead("Beta", 20, "b1", suits=[{}])))
    # compared with earlier days only, so the re-run rebuilds the same report
    assert first["leads"][0]["is_new"] and again["leads"][0]["is_new"]
    assert again["previous_run"] == "2026-12-30"
    with closing(sqlite3.connect(db)) as c:
        assert c.execute("SELECT run_date FROM runs ORDER BY 1").fetchall() == [("2026-12-30",), ("2026-12-31",)]
        assert c.execute("SELECT company_key, score, sued FROM leads WHERE run_date = '2026-12-31' ORDER BY 1"
                         ).fetchall() == [("acme", 30, 0), ("beta", 20, 1)]
        assert c.execute("SELECT COUNT(*) FROM signals WHERE run_date = '2026-12-31'").fetchone() == (2,)
