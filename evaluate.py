"""Back-test: does the sweep rank leads that later got sued above leads that didn't?

    python evaluate.py                                  # 1st of each month 2026-06..2026-10
    python evaluate.py --dates 2026-09-01,2026-10-01 --window 14 --n 5

For each as-of date T it replays sweep.run(days=window, today=T), takes the top and bottom
N company leads by score and looks each up in federal dockets (sued.check) for a suit
filed from T - window to T + 90 days. Writes reports/eval-YYYY-MM-DD.json and .md.
About 13 s per lookup: the CourtListener search allows 5 requests a minute.
"""
import argparse
import json
import os
import time
from datetime import date, timedelta

import requests

import sued
import sweep

HORIZON_DAYS = 90  # how long after T a suit still counts as "later sued"
MAX_LOOKUPS = 90  # ~20 minutes at sued.MIN_GAP_SECONDS; the token is shared
DEFAULT_DATES = [date(2026, m, 1) for m in range(6, 11)]

# How faithfully each source, queried today, reproduces what a sweep on T would have seen.
REPLAY = {
    "breaches": "filtered by notice date (Washington datesubmitted, California reported), so a late "
                "notice enters under its own date; Washington resident counts may have been amended since.",
    "restatements": "filtered by SEC filing date; filings do not change.",
    "recalls": "filtered by openFDA report date; a recall reclassified after its report may be in or out "
               "of today's Class I set differently than it was then.",
    "investigations": "filtered by NHTSA open date; these are vehicle leads, never court-checked.",
    "complaint_spikes": "filtered by CFPB date received, but complaints are published late (up to 15 days "
                        "for the company's response, sometimes longer), so today's counts include complaints "
                        "that were not public on T; spikes can be larger than a live sweep would have seen.",
}
LIMITS = [
    "A suit is a federal RECAP docket whose case name has the company on the defendant side; state-court "
    "suits, suits naming a parent or subsidiary, and dockets past the first 20 results are missed.",
    "Name matching can count a different company with a similar name as sued, and dockets with a blank "
    "nature of suit are kept, so an unrelated case (an employee-benefit suit, say) can count.",
    "Large companies are sued often whatever the signal, and the groups can differ by signal kind: "
    "compare the by-kind rates before crediting the score.",
    "Suits filed in the signal window itself count (filed from T - window): plaintiffs often file within "
    "days of a notice. A suit may also be about something other than the signal.",
    "Many leads tie on score, so which tied leads fall in the bottom N is arbitrary (source order).",
    "Both groups are leads the sweep flagged; this compares high against low scores, not against "
    "companies with no signal.",
    "Source caps (100 breach organizations, 50 restatements, 50 recalls per product, CFPB top 50) cut a "
    "30-day window the same way they cut a live sweep.",
]


def pick(leads: list[dict], n: int) -> tuple[list[dict], list[dict]]:
    """Top and bottom n company leads by score, never overlapping. Vehicle subjects are not companies."""
    companies = [l for l in leads if not l["company"].startswith("Vehicle:")]
    return companies[:n], companies[n:][-n:]


def rate(rows: list[dict]) -> dict:
    """Share sued among rows whose lookup succeeded; failed lookups are counted apart."""
    done = [r for r in rows if "error" not in r]
    hits = sum(r["sued"] for r in done)
    return {"sued": hits, "checked": len(done), "failed": len(rows) - len(done),
            "rate": round(hits / len(done), 3) if done else None}


def metrics(rows: list[dict]) -> dict:
    groups = lambda rs: {g: rate([r for r in rs if r["group"] == g]) for g in ("top", "bottom")}
    return {"overall": groups(rows),
            "by_date": {d: groups([r for r in rows if r["as_of"] == d]) for d in sorted({r["as_of"] for r in rows})},
            "by_kind": {k: rate([r for r in rows if r["kind"] == k]) for k in sorted({r["kind"] for r in rows})},
            "checked": sum("error" not in r for r in rows), "failed": sum("error" in r for r in rows)}


def evaluate(dates: list[date], window: int, n: int, session: requests.Session) -> dict:
    runs, rows = [], []
    for t in dates:
        report = sweep.run(days=window, today=t)
        print(f"sweep {t}: {report['signals']} signals, {len(report['leads'])} leads"
              + "".join(f"; {k} failed" for k in report["errors"]), flush=True)
        runs.append({"as_of": str(t), "since": report["since"], "signals": report["signals"],
                     "leads": len(report["leads"]), "errors": report["errors"]})
        after, before = t - timedelta(days=window), t + timedelta(days=HORIZON_DAYS)
        for group, leads in zip(("top", "bottom"), pick(report["leads"], n)):
            rows += [{"as_of": str(t), "group": group, "company": l["company"], "score": l["score"],
                      "key": sweep.company_key(l["company"]),
                      "kind": max(l["signals"], key=lambda s: s["severity"])["kind"],
                      "filed_after": str(after), "filed_before": str(before)} for l in leads]
    # shortcut: results are written only after the last lookup, so a killed run loses them all;
    # save each row as it lands if runs get longer or 429 waits keep stretching them.
    for i, r in enumerate(rows):
        if i:
            time.sleep(sued.MIN_GAP_SECONDS)
        try:
            r["suits"] = sued.check(session, r["key"], date.fromisoformat(r["filed_after"]),
                                    date.fromisoformat(r["filed_before"]))["suits"]
            r["sued"] = bool(r["suits"])
        except requests.RequestException as e:  # excluded from the rates, not fatal
            r["error"] = f"{type(e).__name__}: {e}"
        result = r.get("error") or (f"sued ({len(r['suits'])})" if r["sued"] else "no suit")
        print(f"[{i + 1}/{len(rows)}] {r['as_of']} {r['group']:<6} {r['company'][:45]}: {result}", flush=True)
    return {"run": str(date.today()), "dates": [str(t) for t in dates], "window_days": window, "n": n,
            "horizon_days": HORIZON_DAYS, "runs": runs, "metrics": metrics(rows), "leads": rows,
            "replay": REPLAY, "limits": LIMITS}


def fmt(r: dict) -> str:
    s = f"{r['sued']}/{r['checked']}" + (f" ({r['rate']:.0%})" if r["checked"] else "")
    return s + (f", {r['failed']} failed" if r["failed"] else "")


def markdown(ev: dict) -> str:
    m = ev["metrics"]
    lines = [f"# Lead scoring back-test (run {ev['run']})", "",
             f"As-of dates {', '.join(ev['dates'])}; {ev['window_days']}-day sweep window; top and bottom "
             f"{ev['n']} company leads per date. Sued = a federal suit against the company filed "
             f"{ev['window_days']} days before to {ev['horizon_days']} days after the as-of date.", "",
             f"**{m['checked']} leads checked, {m['failed']} lookups failed (excluded).** At most "
             f"{ev['n']} leads per cell: a difference of one or two suits is noise.", "",
             "## Top vs bottom", "", "| as of | top N sued | bottom N sued |", "|---|---|---|"]
    lines += [f"| {d} | {fmt(g['top'])} | {fmt(g['bottom'])} |" for d, g in m["by_date"].items()]
    lines += [f"| **all** | **{fmt(m['overall']['top'])}** | **{fmt(m['overall']['bottom'])}** |", "",
              "## By signal kind", "", "The lead's highest-severity signal; top and bottom together.", "",
              "| kind | sued |", "|---|---|"]
    lines += [f"| {k} | {fmt(r)} |" for k, r in m["by_kind"].items()]
    lines += ["", "## Sweep replays", "", "| as of | window | signals | leads | failed sources |", "|---|---|---|---|---|"]
    lines += [f"| {r['as_of']} | {r['since']}..{r['as_of']} | {r['signals']} | {r['leads']} | "
              f"{'; '.join(f'{k}: {v}' for k, v in r['errors'].items()) or '-'} |" for r in ev["runs"]]
    lines += ["", "## How honest the replay is", ""] + [f"- **{k}**: {v}" for k, v in ev["replay"].items()]
    lines += ["", "## Limits", ""] + [f"- {x}" for x in ev["limits"]]
    lines += ["", "## Leads checked", "", "| as of | group | score | company | kind | result |", "|---|---|---|---|---|---|"]
    for r in ev["leads"]:
        if "error" in r:
            result = f"lookup failed: {r['error']}"
        elif r["sued"]:
            c = r["suits"][0]
            result = f"[{c['case']}]({c['url']}) ({c['court']}, {c['filed']})" + \
                     (f" +{len(r['suits']) - 1} more" if len(r["suits"]) > 1 else "")
        else:
            result = "no suit"
        lines.append(f"| {r['as_of']} | {r['group']} | {r['score']} | {r['company']} | {r['kind']} | {result} |")
    return "\n".join(lines) + "\n"


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--dates", type=lambda s: [date.fromisoformat(x) for x in s.split(",")], default=DEFAULT_DATES,
                   help="comma-separated as-of dates, YYYY-MM-DD (default: 1st of each month 2026-06..2026-10)")
    p.add_argument("--window", type=int, default=30, help="sweep window in days (default 30)")
    p.add_argument("--n", type=int, default=8, help="top and bottom leads checked per date (default 8)")
    args = p.parse_args()
    if not 1 <= args.window <= 90 or args.n < 1:
        p.error("--window must be 1-90 and --n at least 1")
    if late := [str(t) for t in args.dates if t + timedelta(days=HORIZON_DAYS) > date.today()]:
        p.error(f"{', '.join(late)}: fewer than {HORIZON_DAYS} days ago, so later suits cannot be seen yet")
    if len(args.dates) * 2 * args.n > MAX_LOOKUPS:
        p.error(f"dates x 2 x n must be at most {MAX_LOOKUPS} CourtListener lookups")
    token = os.getenv("COURTLISTENER_API_TOKEN")  # sweep loads .env on import
    if not token:
        p.error("COURTLISTENER_API_TOKEN not set")
    session = requests.Session()
    session.headers["Authorization"] = f"Token {token}"  # "Bearer" returns 401
    ev = evaluate(args.dates, args.window, args.n, session)
    sweep.REPORTS.mkdir(exist_ok=True)
    stem = sweep.REPORTS / f"eval-{ev['run']}"
    stem.with_suffix(".json").write_text(json.dumps(ev, indent=1, default=str), encoding="utf-8")
    stem.with_suffix(".md").write_text(markdown(ev), encoding="utf-8")
    o = ev["metrics"]["overall"]
    print(f"top {fmt(o['top'])} vs bottom {fmt(o['bottom'])} sued -> {stem}.md")


if __name__ == "__main__":
    main()
