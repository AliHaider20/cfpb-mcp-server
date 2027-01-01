from unittest.mock import patch

import pytest
from fastmcp.exceptions import ToolError

import news
import sweep


@pytest.mark.parametrize("raw, clean", [
    ("Avant, LLC", "Avant"),
    ("TD Bank, N.A.", "TD Bank"),
    ("WELLS FARGO BANK, NATIONAL ASSOCIATION", "WELLS FARGO BANK"),
    ("JPMORGAN CHASE & CO.", "JPMORGAN CHASE"),
    ("Anthropic, PBC", "Anthropic"),
    ("Goosehead Insurance, Inc.  (GSHD)  (CIK 0001726978)", "Goosehead Insurance"),
    ("The Kroger Co.", "Kroger"),
    ("Bath & Body Works, Inc.", "Bath & Body Works"),
    ("Experian Information Solutions Inc.", "Experian Information Solutions"),
])
def test_clean_name_drops_legal_suffixes_and_sec_tail(raw, clean):
    assert news.clean_name(raw) == clean


def vol(ratio, total=100, last_7_days_avg=5):
    return {"total": total, "spike_ratio": ratio, "peak_day": "20261228", "last_7_days_avg": last_7_days_avg}


def report():
    leads = sweep.rank([sweep.signal("Avant, LLC", "state AG", "breach", "", "", size=596_917),  # 49
                        sweep.signal("Quiet Co", "state AG", "breach", "", "", size=100_000),  # 45
                        sweep.signal("Vehicle: Door handles", "NHTSA", "investigation", "", "")])
    return {"since": "2026-12-02", "until": "2026-12-31", "signals": 3, "errors": {}, "leads": leads}


@pytest.fixture(autouse=True)
def no_sleep():
    with patch.object(news.time, "sleep"):
        yield


def test_spike_adds_points_below_threshold_does_not_skips_vehicles_and_reranks():
    with patch.object(news.gdelt_server, "news_volume", side_effect=[vol(1.9), vol(4.2)]) as nv:
        r = news.apply(report())
    assert [c.args[0] for c in nv.call_args_list] == ['"Avant"', '"Quiet"']  # vehicle lead not searched
    assert nv.call_args.kwargs["days"] == 30
    quiet, avant = r["leads"][:2]
    assert (quiet["company"], quiet["score"], quiet["reasons"][-1]) == ("Quiet Co", 58, "news spike 4.2x -> 13")
    assert (avant["company"], avant["score"]) == ("Avant, LLC", 49)
    assert avant["news"] == {"total": 100, "spike_ratio": 1.9, "peak_day": "20261228"}
    assert r["news_check"].startswith("top 2 company leads")


def test_ratio_capped_and_no_earlier_coverage_scores_nothing():
    with patch.object(news.gdelt_server, "news_volume", side_effect=[vol(None, 0), vol(20.0)]):
        r = news.apply(report())
    assert r["leads"][0]["reasons"][-1] == "news spike 20.0x -> 18"
    assert r["leads"][1]["score"] == 49 and "news spike" not in r["leads"][1]["reasons"][-1]


def test_failed_lookup_is_recorded_and_the_next_lead_still_checked():
    with patch.object(news.gdelt_server, "news_volume",
                      side_effect=[news.gdelt_server.requests.ConnectionError("down"), vol(1.0)]):
        r = news.apply(report())
    by = {l["company"]: l for l in r["leads"]}
    assert by["Avant, LLC"]["news"]["error"].startswith("ConnectionError")
    assert by["Quiet Co"]["news"]["total"] == 100
    assert r["news_check"].startswith("top 2")


def test_rate_limit_stops_further_checks():
    err = ToolError("GDELT is rate limiting this connection; wait a minute and retry.")
    with patch.object(news.gdelt_server, "news_volume", side_effect=err) as nv:
        r = news.apply(report())
    assert nv.call_count == 1
    by = {l["company"]: l for l in r["leads"]}
    assert "rate limiting" in by["Avant, LLC"]["news"]["error"] and "news" not in by["Quiet Co"]
    assert r["news_check"] == "stopped after 0 of 2 company leads: GDELT is rate limiting"


def test_spike_on_a_handful_of_articles_scores_nothing():
    with patch.object(news.gdelt_server, "news_volume", side_effect=[vol(30.0, 12, last_7_days_avg=1.3), vol(None)]):
        r = news.apply(report())
    avant = next(l for l in r["leads"] if l["company"] == "Avant, LLC")
    assert avant["score"] == 49 and avant["news"]["spike_ratio"] == 30.0  # 9 articles in a week: recorded, not scored
