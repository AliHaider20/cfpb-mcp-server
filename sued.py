"""Already-sued check: look up federal dockets naming a lead's company as defendant.

A lead that plaintiffs' firms have already filed on is late or crowded, so its score is
halved. Uses CourtListener's RECAP search (federal courts only) with COURTLISTENER_API_TOKEN.
"""
import re
import time
from datetime import date, timedelta

import requests

from breach_server import _norm

SEARCH = "https://www.courtlistener.com/api/rest/v4/search/"
MIN_GAP_SECONDS = 12.5  # search is limited to 5 requests a minute
LOOKBACK_DAYS = 30  # suits often land before the public notice (a breach is known earlier)
SUED_FACTOR = 0.5

# Natures of suit that are never consumer or investor class actions: civil rights and
# employment, labor, prisoner petitions, social security, tax, bankruptcy, IP, immigration.
IRRELEVANT_NOS = re.compile(r"^(44\d|46\d|5\d\d|7\d\d|86\d|87\d|42[23]|82\d|83\d|84\d)\b")


def _defendant_side(case_name: str) -> str:
    parts = re.split(r"\s+v\.?\s+", case_name, maxsplit=1, flags=re.I)
    return parts[1] if len(parts) == 2 else ""


def check(session: requests.Session, key: str, filed_after: date, filed_before: date | None = None) -> dict:
    """Dockets filed since `filed_after` (and up to `filed_before`, if given) with `key`
    (a company_key) on the defendant side."""
    params = {"type": "r", "q": f'caseName:("{key}")', "filed_after": str(filed_after), "order_by": "dateFiled desc"}
    if filed_before:
        params["filed_before"] = str(filed_before)
    for attempt in range(2):
        r = session.get(SEARCH, params=params, timeout=60)
        if r.status_code != 429:
            break
        time.sleep(int(r.headers.get("Retry-After") or 60))
    r.raise_for_status()
    suits = []
    # shortcut: only the first page (20 newest dockets) is read; enough to tell "sued or not".
    for d in r.json().get("results", []):
        name, nos = d.get("caseName") or "", d.get("suitNature") or ""
        if key not in _norm(_defendant_side(name)) or IRRELEVANT_NOS.match(nos):
            continue
        suits.append({"case": name, "court": d.get("court_id"), "filed": d.get("dateFiled"),
                      "nature_of_suit": nos or None,
                      "url": f"https://www.courtlistener.com{d.get('docket_absolute_url', '')}"})
    return {"checked_since": str(filed_after), "suits": suits}


def apply(report: dict, token: str, key, top: int = 10) -> dict:
    """Check the top `top` company leads, halve the score of those already sued, re-rank.
    key: the sweep's company_key, turning a lead's name into the phrase searched."""
    if not token:
        report["court_check"] = "skipped: COURTLISTENER_API_TOKEN not set"
        return report
    session = requests.Session()
    session.headers["Authorization"] = f"Token {token}"  # "Bearer" returns 401
    filed_after = date.fromisoformat(report["since"]) - timedelta(days=LOOKBACK_DAYS)
    # NHTSA leads are vehicle subjects, not company names, so there is nothing to search.
    leads = [l for l in report["leads"] if not l["company"].startswith("Vehicle:")][:top]
    for i, lead in enumerate(leads):
        if i:
            time.sleep(MIN_GAP_SECONDS)
        try:
            lead["court"] = check(session, key(lead["company"]), filed_after)
        except requests.RequestException as e:  # one failed lookup must not lose the report
            lead["court"] = {"error": f"{type(e).__name__}: {e}"}
            continue
        if lead["court"]["suits"]:
            lead["score"] = round(lead["score"] * SUED_FACTOR)
            lead["reasons"].append(f"{len(lead['court']['suits'])} federal suit(s) already filed -> x{SUED_FACTOR}")
    report["leads"].sort(key=lambda l: l["score"], reverse=True)
    report["court_check"] = f"top {len(leads)} company leads checked against federal dockets since {filed_after}"
    return report
