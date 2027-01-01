"""Daily sweep: pull new class action signals from every source, group them by company,
score each company and write a ranked report.

    python sweep.py              # last 7 days
    python sweep.py --days 30

Writes reports/sweep-YYYY-MM-DD.json and .md. Run it once a day from Task Scheduler
or cron; reports/history.sqlite remembers earlier runs so each report marks what is new.
"""
import argparse
import json
import math
import os
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

from dotenv import load_dotenv

import breach_server
import cfpb_server
import cpsc_server
import news
import nhtsa_server
import openfda_server
import sec_server
import store
import sued

load_dotenv(Path(__file__).parent / ".env")

REPORTS = Path(__file__).parent / "reports"

# 3 = the company's own admission of a problem, 2 = a regulator or mandatory notice, 1 = complaints.
SEVERITY = {"restatement": 3, "class_i_recall": 3, "breach": 2, "investigation": 2, "complaint_spike": 1,
            "product_recall": 3}
SENSITIVE_INDUSTRIES = {"Health", "Finance"}
MIN_SPIKE_COMPLAINTS = 100  # ignore ratios on tiny counts
MIN_SPIKE_RATIO = 1.5
# Sources publish late: CFPB holds complaints up to 15 days for the company's response, and
# openFDA posts recalls weekly or slower. Shift or widen their windows so recent gaps
# don't read as drops or silence.
LAG_DAYS = {"complaint_spikes": 15}
MIN_DAYS = {"recalls": 30,
            "cpsc_recalls": 14,  # CPSC posts weekly (Thursdays) and skips holiday weeks
            "health_breaches": 60}  # HHS posts reports about five weeks after submission


def company_key(name: str) -> str:
    """Join one company's records across sources: drop SEC's "(TICKER) (CIK ...)" tail and legal suffixes."""
    name = re.sub(r"\s*\(.*$", "", name or "")
    name = re.sub(r"(?i)\bnational association\b", "", name)
    return breach_server._norm(name) or name.lower()


def signal(company, source, kind, summary, evidence, size=None, momentum=None, severity=None):
    return {"company": company.strip(), "source": source, "kind": kind,
            "severity": severity or SEVERITY[kind], "size": size, "momentum": momentum,
            "summary": summary, "evidence": evidence}


# ---------- sources ----------
def breaches(since: date, until: date) -> list[dict]:
    """State AG notices (Washington, California). HHS has its own source: it posts weeks late."""
    out = []
    for g in breach_server.search_breaches(since=str(since), until=str(until), size=100)["results"]:
        if not (g["washington"] or g["california"]):
            continue  # HHS-only: counted by health_breaches over its own lagged window
        wa = g["washington"][0] if g["washington"] else {}
        people = wa.get("washingtonians_affected")
        sensitive = wa.get("industry") in SENSITIVE_INDUSTRIES
        states = [s for s in g["states"] if s != "hhs"]
        out.append(signal(
            g["organization"], "state AG", "breach", severity=3 if sensitive else 2, size=people,
            summary=f"Breach notice in {', '.join(states)}"
                    + (f"; {people:,} Washington residents" if people else "")
                    + (f"; {wa['industry'].lower()} data" if sensitive else ""),
            evidence=g["latest"]))
    return out


def health_breaches(since: date, until: date) -> list[dict]:
    """HHS OCR reports of health data breaches affecting 500+ people, with national counts."""
    return [signal(r["organization"], "HHS", "breach", severity=3, size=r["individuals_affected"],
                   summary=f"HHS health breach report submitted {r['submitted']}"
                           + (f": {r['individuals_affected']:,} individuals affected nationally"
                              if r["individuals_affected"] else "")
                           + f" ({r['breach_type'] or 'type not given'}, {r['entity_type'] or 'entity type not given'})",
                   evidence=f"HHS OCR breach portal, {r['organization']}, submitted {r['submitted']}")
            for r in breach_server._match(breach_server._hhs_rows(), "submitted", "", since, until)]


def restatements(since: date, until: date) -> list[dict]:
    r = sec_server.search_filings(query='"Item 4.02"', forms="8-K,8-K/A",
                                  start_date=str(since), end_date=str(until), size=50)
    return [signal(f["company"], "SEC EDGAR", "restatement",
                   summary=f"8-K Item 4.02: earlier financial statements can no longer be relied on ({f['filing_date']})",
                   evidence=f["url"])
            for f in r["filings"] if "4.02" in f["items"]]  # full-text hits can merely mention the item


def recalls(since: date, until: date) -> list[dict]:
    out = []
    for product in ("drug", "device", "food"):
        r = openfda_server.search_recalls(product, classification="Class I",
                                          start_date=str(since), end_date=str(until), size=50)
        for x in r["recalls"]:
            units = int(m.group().replace(",", "")) if (m := re.search(r"[\d,]+", x["quantity"] or "")) else None
            out.append(signal(x["firm"], "openFDA", "class_i_recall", size=units,
                              summary=f"Class I {product} recall {x['recall_number']}: {(x['reason'] or '')[:160]}",
                              evidence=x["recall_number"]))
    return out


def cpsc_recalls(since: date, until: date) -> list[dict]:
    # Every recall in the window: the CPSC API returns all matches, so nothing is capped here.
    return [signal(x["firm"] or x["title"], "CPSC", "product_recall", size=x["units"],
                   summary=f"CPSC recall {x['recall_number']} ({x['date']}): {x['hazard'][:160]} "
                           f"Injuries: {x['injuries'][:120]}",
                   evidence=x["url"] or x["recall_number"])
            for x in map(cpsc_server._row, cpsc_server._recalls(start_date=str(since), end_date=str(until)))]


def investigations(since: date, until: date) -> list[dict]:
    # NHTSA records name the vehicle only in free text, so they stand alone rather than join a company.
    return [signal(f"Vehicle: {r.get('subject')}", "NHTSA", "investigation",
                   summary=f"{nhtsa_server.INVESTIGATION_TYPES.get(r.get('investigationType'), 'Investigation')} "
                           f"{r.get('nhtsaId')} opened {r['openDate'][:10]}",
                   evidence=r.get("nhtsaId"))
            for r in nhtsa_server._investigations()
            if str(since) <= (r.get("openDate") or "")[:10] <= str(until)]


def complaint_spikes(since: date, until: date) -> list[dict]:
    """Companies whose CFPB complaints rose against the same-length window just before."""
    span = until - since
    top = lambda lo, hi: {b["value"]: b["complaints"] for b in cfpb_server.complaint_stats(
        date_received_min=str(lo), date_received_max=str(hi), top_n=50)["breakdowns"].get("company", [])}
    now, before = top(since, until), top(since - span - timedelta(days=1), since - timedelta(days=1))
    # A company missing from the earlier top 50 had at most the 50th count; using it understates the spike.
    floor = min(before.values(), default=0)
    out = []
    for company, n in now.items():
        prior = before.get(company, floor)
        ratio = round(n / prior, 1) if prior else None
        if n >= MIN_SPIKE_COMPLAINTS and ratio and ratio >= MIN_SPIKE_RATIO:
            out.append(signal(company, "CFPB", "complaint_spike", size=n, momentum=ratio,
                              summary=f"{n:,} CFPB complaints, {ratio}x the previous {span.days + 1} days",
                              evidence=f"complaint_stats company={company!r} {since}..{until}"))
    return out


SOURCES = {"breaches": breaches, "restatements": restatements, "recalls": recalls,
           "investigations": investigations, "complaint_spikes": complaint_spikes,
           "cpsc_recalls": cpsc_recalls, "health_breaches": health_breaches}


# ---------- scoring ----------
def score(signals: list[dict]) -> tuple[int, list[str]]:
    """Severity + size + momentum + breadth, each with the reason it added points."""
    reasons = []
    sev = max(s["severity"] for s in signals)
    reasons.append(f"severity {sev}/3 x10 = {sev * 10}")
    total = sev * 10
    if sizes := [s["size"] for s in signals if s["size"]]:
        pts = round(5 * math.log10(max(sizes) + 1))
        total += pts
        reasons.append(f"size {max(sizes):,} -> {pts}")
    if moms := [s["momentum"] for s in signals if s["momentum"]]:
        pts = round(3 * min(max(moms), 6))
        total += pts
        reasons.append(f"momentum {max(moms)}x -> {pts}")
    sources = {s["source"] for s in signals}
    if len(sources) > 1:
        pts = 10 * (len(sources) - 1)
        total += pts
        reasons.append(f"{len(sources)} sources -> {pts}")
    return total, reasons


def rank(signals: list[dict]) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for s in signals:
        groups.setdefault(company_key(s["company"]), []).append(s)
    leads = []
    for sigs in groups.values():
        total, reasons = score(sigs)
        leads.append({"company": sigs[0]["company"], "score": total, "reasons": reasons,
                      "sources": sorted({s["source"] for s in sigs}), "signals": sigs})
    return sorted(leads, key=lambda l: l["score"], reverse=True)


# ---------- run ----------
def window(source: str, days: int, until: date) -> tuple[date, date]:
    end = until - timedelta(days=LAG_DAYS.get(source, 0))
    return end - timedelta(days=max(days, MIN_DAYS.get(source, 0)) - 1), end


def run(days: int = 7, today: date | None = None) -> dict:
    until = today or date.today()
    since = until - timedelta(days=days - 1)
    signals, errors = [], {}
    with ThreadPoolExecutor(max_workers=len(SOURCES)) as pool:
        futures = {name: pool.submit(fn, *window(name, days, until)) for name, fn in SOURCES.items()}
        for name, f in futures.items():
            try:
                signals += f.result()
            except Exception as e:  # one source down must not lose the others
                errors[name] = f"{type(e).__name__}: {e}"
    return {"since": str(since), "until": str(until), "signals": len(signals),
            "errors": errors, "leads": rank(signals)}


def markdown(report: dict, top: int = 25) -> str:
    lines = [f"# Class action sweep {report['since']} to {report['until']}", "",
             f"{report['signals']} signals, {len(report['leads'])} companies."]
    if report["errors"]:
        lines += ["", "**Sources that failed:** " + "; ".join(f"{k} ({v})" for k, v in report["errors"].items())]
    lines += ["", f"News check: {report.get('news_check', 'not run')}.",
              "", f"Court check: {report.get('court_check', 'not run')}. No suit found means none in "
                  "federal RECAP dockets, not that none exists in state court.",
              "", "Signals are allegations, notices and filings, not findings of wrongdoing.", ""]
    if "previous_run" in report:
        new = [l for l in report["leads"] if l["is_new"]]
        more = [l for l in report["leads"] if not l["is_new"] and l["new_evidence"]]
        lines += [f"## New since last run ({report['previous_run'] or 'none, this is the first'}): "
                  f"{len(new)} new companies, {len(more)} with new evidence", ""]
        lines += [f"- NEW: {l['company']} (score {l['score']})" for l in new[:top]]
        lines += [f"- {l['company']}: new evidence {', '.join(map(str, l['new_evidence']))}" for l in more[:top]]
        lines.append("")
    for i, lead in enumerate(report["leads"][:top], 1):
        prev = lead.get("previous_score")
        change = "" if prev is None else f", {lead['score'] - prev:+d} vs last run"
        lines.append(f"## {i}. {'NEW: ' if lead.get('is_new') else ''}{lead['company']} (score {lead['score']}{change})")
        lines.append(f"_{'; '.join(lead['reasons'])}_")
        lines += [f"- {s['source']}: {s['summary']} [{s['evidence']}]" for s in lead["signals"]]
        court = lead.get("court")
        if court and court.get("error"):
            lines.append(f"- court check failed: {court['error']}")
        elif court:
            lines += [f"- **already sued:** {c['case']} ({c['court']}, filed {c['filed']}) {c['url']}"
                      for c in court["suits"][:5]] or [f"- no federal suit found since {court['checked_since']}"]
        if n := lead.get("news"):
            lines.append(f"- news check failed: {n['error']}" if "error" in n else
                         f"- news, last {news.LOOKBACK_DAYS} days: {n['total']:,} articles, "
                         f"spike ratio {n['spike_ratio'] or 'n/a'}, peak day {n['peak_day'] or 'n/a'}")
        lines.append("")
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--court-top", type=int, default=10,
                   help="company leads to check against federal dockets (about 13s each; 0 skips)")
    p.add_argument("--news-top", type=int, default=5,
                   help="company leads to check for a GDELT news spike (about 6s each; 0 skips)")
    args = p.parse_args()
    if not 1 <= args.days <= 90:
        p.error("--days must be 1-90")
    report = run(args.days)
    if args.court_top:
        report = sued.apply(report, os.getenv("COURTLISTENER_API_TOKEN", ""), company_key, args.court_top)
    if args.news_top:
        report = news.apply(report, args.news_top)
    REPORTS.mkdir(exist_ok=True)
    history = REPORTS / "history.sqlite"
    store.annotate(history, report, company_key)
    stem = REPORTS / f"sweep-{report['until']}"
    stem.with_suffix(".json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    stem.with_suffix(".md").write_text(markdown(report), encoding="utf-8")
    store.save(history, report, company_key)  # after the files, so a failed write is not remembered
    print(f"{report['signals']} signals, {len(report['leads'])} companies -> {stem}.md")
    for name, err in report["errors"].items():
        print(f"  {name} failed: {err}")


if __name__ == "__main__":
    main()
