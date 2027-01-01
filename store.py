"""Sweep history in SQLite, so each report can say which leads are new and what changed.

One set of rows per report date (the report's "until" date); re-running a day replaces it.
"""
import json
import sqlite3
from contextlib import closing
from datetime import datetime

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (run_date TEXT PRIMARY KEY, since TEXT, signals INTEGER,
                                 errors TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS leads (run_date TEXT, company_key TEXT, company TEXT, score INTEGER,
                                  sources TEXT, sued INTEGER, PRIMARY KEY (run_date, company_key));
CREATE TABLE IF NOT EXISTS signals (run_date TEXT, company_key TEXT, source TEXT, kind TEXT,
                                    evidence TEXT, summary TEXT);
CREATE INDEX IF NOT EXISTS leads_by_company ON leads (company_key);
CREATE INDEX IF NOT EXISTS signals_by_company ON signals (company_key);
"""
IN_KEYS = "company_key IN (SELECT value FROM json_each(?))"  # one parameter for any number of keys


def _connect(path) -> sqlite3.Connection:
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    return db


def annotate(path, report: dict, key) -> dict:
    """Compare each lead with runs from earlier days: first_seen, is_new, previous_score (its
    score in the latest earlier run, None if absent there) and new_evidence. A same-day re-run
    is ignored, so re-running a day rebuilds the same report. key: the sweep's company_key."""
    keys, day = json.dumps([key(l["company"]) for l in report["leads"]]), report["until"]
    with closing(_connect(path)) as db:
        last = db.execute("SELECT MAX(run_date) FROM runs WHERE run_date < ?", (day,)).fetchone()[0]
        seen = {k: (first, prev) for k, first, prev in db.execute(
            "SELECT company_key, MIN(run_date), MAX(CASE WHEN run_date = ? THEN score END)"
            f" FROM leads WHERE run_date < ? AND {IN_KEYS} GROUP BY company_key", (last, day, keys))}
        old = set(db.execute(f"SELECT company_key, evidence FROM signals WHERE run_date < ? AND {IN_KEYS}",
                             (day, keys)))
    report["previous_run"] = last
    for lead in report["leads"]:
        k = key(lead["company"])
        first, prev = seen.get(k, (None, None))
        # shortcut: CFPB spike evidence names its date window, so it reads as new every day; key
        # spikes on company alone if that noise matters.
        lead.update(first_seen=first or report["until"], is_new=first is None, previous_score=prev,
                    new_evidence=list(dict.fromkeys(
                        s["evidence"] for s in lead["signals"]
                        if s["evidence"] is not None and (k, str(s["evidence"])) not in old)))
    return report


def save(path, report: dict, key) -> None:
    """Store this run in one transaction, replacing any run with the same report date."""
    day = report["until"]
    leads = [(key(l["company"]), l) for l in report["leads"]]
    with closing(_connect(path)) as db, db:
        for table in ("runs", "leads", "signals"):
            db.execute(f"DELETE FROM {table} WHERE run_date = ?", (day,))
        db.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?)",
                   (day, report["since"], report["signals"], json.dumps(report["errors"]),
                    datetime.now().isoformat(timespec="seconds")))
        db.executemany("INSERT INTO leads VALUES (?, ?, ?, ?, ?, ?)",
                       [(day, k, l["company"], l["score"], json.dumps(l["sources"]),
                         int(bool(l.get("court", {}).get("suits")))) for k, l in leads])
        db.executemany("INSERT INTO signals VALUES (?, ?, ?, ?, ?, ?)",
                       [(day, k, s["source"], s["kind"], s["evidence"], s["summary"])
                        for k, l in leads for s in l["signals"]])
