from unittest.mock import patch

import pytest
from fastmcp.exceptions import ToolError

import sec_server as s

COMPANIES = [
    {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
    {"cik_str": 1418121, "ticker": "APLE", "title": "Apple Hospitality REIT, Inc."},
    {"cik_str": 1726978, "ticker": "GSHD", "title": "Goosehead Insurance, Inc."},
    {"cik_str": 1375365, "ticker": "SMCI", "title": "Super Micro Computer, Inc."},
    {"cik_str": 1375365, "ticker": "SMCI2", "title": "Super Micro Computer, Inc."},
]


@pytest.fixture(autouse=True)
def companies():
    with patch.object(s, "_companies", return_value=COMPANIES):
        yield


def test_resolve_ticker_and_unique_prefix():
    assert s._resolve("gshd")["title"] == "Goosehead Insurance, Inc."
    assert s._resolve("goosehead")["ticker"] == "GSHD"
    assert s._resolve("super micro")["cik_str"] == 1375365  # two tickers, one company


def test_resolve_ambiguous_prefix_lists_candidates():
    with pytest.raises(ToolError, match="AAPL.*APLE"):
        s._resolve("apple")


SUBMISSIONS = {
    "name": "Goosehead Insurance, Inc.",
    "filings": {"files": [{"name": "old.json"}], "recent": {
        "form": ["10-Q/A", "8-K", "8-K", "NT 10-Q", "10-Q"],
        "items": ["", "2.02,4.02,9.01", "2.02,9.01", "", ""],
        "filingDate": ["2026-12-23", "2026-11-09", "2026-08-01", "2026-05-15", "2025-01-01"],
        "accessionNumber": ["a-1", "a-2", "a-3", "a-4", "a-5"],
        "primaryDocument": ["q.htm", "k.htm", "k2.htm", "nt.htm", "q0.htm"],
    }},
}


def test_red_flags_counts_items_and_forms():
    with patch.object(s, "_get", return_value=SUBMISSIONS):
        out = s.company_red_flags("GSHD")
    assert out["total_red_flag_filings"] == 3  # the plain 2.02 8-K and 10-Q are not flags
    assert out["counts"] == {"10-Q/A": 1, "Item 4.02": 1, "NT 10-Q": 1}
    assert out["covers_from"] == "2025-01-01"
    assert out["filings"][1]["url"].endswith("/1726978/a2/k.htm")


def test_red_flags_since_filters_and_notes_gap():
    with patch.object(s, "_get", return_value=SUBMISSIONS):
        assert s.company_red_flags("GSHD", since="2026-11-01")["total_red_flag_filings"] == 2
        assert "note" in s.company_red_flags("GSHD", since="2020-01-01")


SEARCH = {
    "hits": {"total": {"value": 10000, "relation": "gte"}, "hits": [
        {"_id": "0001-26-1:k.htm", "_source": {"adsh": "0001-26-1", "ciks": ["0001726978"],
         "display_names": ["Goosehead"], "form": "8-K", "file_date": "2026-11-09", "items": ["4.02"]}},
        {"_id": "0001-26-1:ex99.htm", "_source": {"adsh": "0001-26-1", "ciks": ["0001726978"],
         "display_names": ["Goosehead"], "form": "8-K", "file_date": "2026-11-09", "items": ["4.02"]}},
    ]},
    "aggregations": {"form_filter": {"buckets": [{"key": "8-K", "doc_count": 2}]}},
}


def test_search_dedupes_filings_and_flags_capped_total():
    with patch.object(s, "_get", return_value=SEARCH) as get:
        out = s.search_filings(query='"Item 4.02"', forms="8-k", start_date="2026-10-01", end_date="2026-12-31")
    params = get.call_args.args[1]
    assert params["forms"] == "8-K" and params["startdt"] == "2026-10-01"
    assert out["total"] == "10000+"
    assert len(out["filings"]) == 1  # exhibit of the same filing dropped
    assert out["filings"][0]["url"].endswith("/1726978/0001261/k.htm")
    assert out["by_form"] == {"8-K": 2}


def test_search_rejects_half_date_range_and_empty_query():
    with pytest.raises(ToolError, match="both"):
        s.search_filings(query="x", start_date="2026-01-01")
    with pytest.raises(ToolError, match="query, forms"):
        s.search_filings()
