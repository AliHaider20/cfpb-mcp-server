"""News momentum check: is worldwide coverage of a lead's company surging on GDELT?

A company whose news coverage jumped in the last week is a problem that is spreading, so it
gains points the way a complaint spike does.
"""
import re
import time

import gdelt_server

LOOKBACK_DAYS = 30
MIN_SPIKE_RATIO = 2
MIN_RECENT_ARTICLES = 10  # a jump from 1 to 3 articles a day is not a surge
MIN_GAP_SECONDS = 6  # GDELT allows one request every 5 seconds; keep a margin
SUFFIXES = {"inc", "llc", "llp", "lp", "ltd", "limited", "corp", "corporation", "co", "company",
            "na", "pbc", "plc", "pc", "pllc"}


def clean_name(name: str) -> str:
    """Readable search phrase: "JPMORGAN CHASE & CO." -> "JPMORGAN CHASE"."""
    name = re.sub(r"\s*\(.*$", "", name)  # SEC's "(TICKER) (CIK ...)" tail
    name = re.sub(r"(?i),?\s*national association$", "", name)
    words = name.replace(",", " ").split()
    while len(words) > 1 and (words[-1] == "&" or words[-1].replace(".", "").lower() in SUFFIXES):
        words.pop()
    if len(words) > 1 and words[0].lower() == "the":
        words.pop(0)
    return " ".join(words)


def apply(report: dict, top: int = 5) -> dict:
    """Check the top `top` company leads for a news spike, add points to those surging, re-rank."""
    # NHTSA leads are vehicle subjects, not company names, so there is nothing to search.
    leads = [l for l in report["leads"] if not l["company"].startswith("Vehicle:")][:top]
    report["news_check"] = f"top {len(leads)} company leads checked against GDELT news of the last {LOOKBACK_DAYS} days"
    for i, lead in enumerate(leads):
        if i:
            time.sleep(MIN_GAP_SECONDS)
        try:
            v = gdelt_server.news_volume(f'"{clean_name(lead["company"])}"', days=LOOKBACK_DAYS)
        except Exception as e:  # one failed lookup must not lose the report
            lead["news"] = {"error": f"{type(e).__name__}: {e}"}
            if "rate limiting" in str(e):
                report["news_check"] = f"stopped after {i} of {len(leads)} company leads: GDELT is rate limiting"
                break
            continue
        lead["news"] = {"total": v["total"], "spike_ratio": v["spike_ratio"], "peak_day": v["peak_day"]}
        recent = round(v["last_7_days_avg"] * 7)
        if (ratio := v["spike_ratio"]) and ratio >= MIN_SPIKE_RATIO and recent >= MIN_RECENT_ARTICLES:
            pts = round(3 * min(ratio, 6))
            lead["score"] += pts
            lead["reasons"].append(f"news spike {ratio}x -> {pts}")
    report["leads"].sort(key=lambda l: l["score"], reverse=True)
    return report
