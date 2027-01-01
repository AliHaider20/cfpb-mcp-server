from unittest.mock import MagicMock, patch

import pytest
from fastmcp.exceptions import ToolError

import gdelt_server as s


@pytest.fixture(autouse=True)
def no_wait():
    with patch.object(s, "_wait_turn"), patch.object(s.time, "sleep"):
        yield


def _resp(status, text):
    r = MagicMock(status_code=status, text=text)
    r.raise_for_status.side_effect = None
    return r


def test_query_adds_language_and_country_and_validates():
    assert s._query(' "Vagaro" breach ', True, "us") == '"Vagaro" breach sourcelang:english sourcecountry:US'
    with pytest.raises(ToolError, match="FIPS"):
        s._query("x", False, "USA")
    with pytest.raises(ToolError, match="days"):
        s._days(91)


def test_plain_text_error_and_retried_429():
    with patch.object(s.SESSION, "get", return_value=_resp(200, "Your query was too short or too long.")):
        with pytest.raises(ToolError, match="too short"):
            s._get({"query": "a"})
    with patch.object(s.SESSION, "get", side_effect=[_resp(429, "slow down"), _resp(200, '{"articles": []}')]) as get:
        assert s._get({"query": "abc"}) == {"articles": []}
    assert get.call_count == 2
    with patch.object(s.SESSION, "get", return_value=_resp(429, "slow down")):
        with pytest.raises(ToolError, match="rate limiting"):
            s._get({"query": "abc"})


def test_empty_body_means_no_articles():
    with patch.object(s.SESSION, "get", return_value=_resp(200, "  ")):
        assert s.search_news("nothing matches this")["returned"] == 0


def test_volume_folds_intervals_into_days_and_computes_spike():
    data = [{"date": "20261201T000000Z", "value": 1}, {"date": "20261201T001500Z", "value": 1}]
    data += [{"date": f"202612{d:02d}T000000Z", "value": 2} for d in range(2, 11)]
    data += [{"date": f"202612{d:02d}T000000Z", "value": 10} for d in range(11, 18)]
    with patch.object(s, "_get", return_value={"timeline": [{"data": data}]}):
        out = s.news_volume("abc", days=30)
    assert out["by_day"]["20261201"] == 2
    assert out["total"] == 2 + 9 * 2 + 7 * 10
    assert (out["last_7_days_avg"], out["earlier_avg"], out["spike_ratio"]) == (10, 2, 5.0)
    assert out["peak_day"] == "20261211"


def test_volume_with_no_coverage():
    with patch.object(s, "_get", return_value={}):
        out = s.news_volume("abc")
    assert out["total"] == 0 and out["spike_ratio"] is None and out["peak_day"] is None
