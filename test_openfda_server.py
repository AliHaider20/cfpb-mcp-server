from unittest.mock import MagicMock, patch

import pytest
from fastmcp.exceptions import ToolError

import openfda_server as s


def test_term_strips_query_breaking_characters():
    assert s._term(' oz"empic\\ + ', "name") == "oz empic"
    with pytest.raises(ToolError):
        s._term('""', "name")


def test_search_covers_every_name_field_and_dates():
    _, q = s._search("device", "Impella", "2025-01-01", "2025-12-31")
    assert q == ('(device.brand_name:"Impella" OR device.generic_name:"Impella" OR '
                 'device.manufacturer_d_name:"Impella") AND date_received:[20250101 TO 20251231]')
    with pytest.raises(ToolError, match="product"):
        s._search("cosmetic", "x", "", "")
    with pytest.raises(ToolError, match="YYYY-MM-DD"):
        s._search("drug", "x", "2025/01/01", "")


def _resp(status, body):
    r = MagicMock(status_code=status)
    r.json.return_value = body
    return r


def test_get_maps_404_to_empty_and_429_to_error():
    with patch.object(s.SESSION, "get", return_value=_resp(404, {"error": {}})):
        assert s._get("/drug/event.json")["meta"]["results"]["total"] == 0
    with patch.object(s.SESSION, "get", return_value=_resp(429, {})):
        with pytest.raises(ToolError, match="rate limit"):
            s._get("/drug/event.json")


def fake_get(path, search, limit=None, count=None, **_):
    if count == "receivedate":
        return {"results": [{"time": "20240101", "count": 2}, {"time": "20240601", "count": 3},
                            {"time": "20250101", "count": 5}]}
    if count:
        return {"results": [{"term": "NAUSEA", "count": 4}, {"term": "", "count": 1}]}
    total = 1 if "seriousnessdeath" in search else 6 if "serious:1" in search else 10
    return {"meta": {"results": {"total": total}}, "results": []}


def test_drug_stats_assembles_server_counts():
    with patch.object(s, "_get", side_effect=fake_get):
        out = s.adverse_event_stats("drug", "Ozempic")
    assert (out["total"], out["serious"], out["deaths"]) == (10, 6, 1)
    assert out["top_reactions"] == {"NAUSEA": 4}  # blank term dropped
    assert out["by_year"] == {"2024": 5, "2025": 5}
    assert "did_you_mean" not in out


def test_zero_hits_suggests_names_with_the_same_prefix():
    def get(path, search, limit=None, count=None, **_):
        if search == "patient.drug.openfda.brand_name:ozem*":
            return {"results": [{"term": "OZEMPIC", "count": 9}, {"term": "METFORMIN", "count": 5}]}
        return {"results": []} if count else s._EMPTY
    with patch.object(s, "_get", side_effect=get):
        assert s.adverse_event_stats("drug", "Ozempik")["did_you_mean"] == ["OZEMPIC"]


def test_recalls_validates_classification_and_builds_query():
    with pytest.raises(ToolError, match="classification"):
        s.search_recalls("food", classification="Class 1")
    with patch.object(s, "_get", return_value={"meta": {"results": {"total": 0}}, "results": []}) as get:
        s.search_recalls("food", query="listeria", classification="class i", start_date="2026-01-01")
    search = get.call_args_list[0].kwargs["search"]
    assert search.startswith('(recalling_firm:"listeria" OR')
    assert 'classification.exact:"Class I"' in search and "report_date:[20260101 TO" in search
