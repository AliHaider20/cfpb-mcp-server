from unittest.mock import patch, MagicMock
import cfpb_server

AGG_RESPONSE = {
    "aggregations": {
        "company": {
            "company": {
                "buckets": [
                    {"key": "BANK OF AMERICA, NATIONAL ASSOCIATION"},
                    {"key": "TRANSUNION INTERMEDIATE HOLDINGS, INC."},
                ]
            }
        }
    }
}

SOURCE = {
    "product": "Mortgage", "sub_product": "FHA mortgage", "issue": "Loan servicing",
    "sub_issue": None, "company": "BANK OF AMERICA, NATIONAL ASSOCIATION",
    "company_response": "Closed", "state": "CA", "date_received": "2024-01-01",
    "complaint_id": "123", "timely": "Yes", "tags": None,
    # fields that should be stripped:
    "submitted_via": "Web", "zip_code": "90210",
}

HIT = {"_index": "complaint-public-v1", "_id": "123", "_score": None,
       "_source": SOURCE, "sort": [1.0, "123"]}


def _mock_get(url, params=None, timeout=30):
    m = MagicMock()
    m.raise_for_status = MagicMock()
    if params and params.get("size") == 0:
        m.json.return_value = AGG_RESPONSE
    else:
        m.json.return_value = {"hits": {"hits": [HIT], "total": {"value": 1}}}
    return m


def test_match_company_fuzzy():
    with patch("cfpb_server.requests.get", side_effect=_mock_get):
        result = cfpb_server.match_company_from_db("bank of america")
    assert result[0][0] == "BANK OF AMERICA, NATIONAL ASSOCIATION"


def test_match_company_no_match():
    with patch("cfpb_server.requests.get", side_effect=_mock_get):
        result = cfpb_server.match_company_from_db("zzzunknownzzzz")
    assert result == []


def test_fetch_complaints_strips_fields():
    with patch("cfpb_server.requests.get", side_effect=_mock_get):
        results = cfpb_server.fetch_complaints(company="bank of america")
    assert len(results) == 1
    row = results[0]
    # kept fields present
    assert row["complaint_id"] == "123"
    assert row["product"] == "Mortgage"
    # stripped fields absent
    assert "submitted_via" not in row
    assert "zip_code" not in row


def test_fetch_all_complaints_paginates():
    call_count = 0

    def _paging_get(url, params=None, timeout=30):
        nonlocal call_count
        m = MagicMock()
        m.raise_for_status = MagicMock()
        if params and params.get("size") == 0:
            m.json.return_value = AGG_RESPONSE
            return m
        call_count += 1
        # first call returns PAGE hits to trigger another page; second returns 1
        hits = [HIT] * (10000 if call_count == 1 else 1)
        # give each hit a unique sort so cursor advances
        hits = [{**HIT, "sort": [1.0, str(i)], "_source": {**SOURCE}} for i, _ in enumerate(hits)]
        m.json.return_value = {"hits": {"hits": hits, "total": {"value": 10001}}}
        return m

    with patch("cfpb_server.requests.get", side_effect=_paging_get):
        results = cfpb_server.fetch_all_complaints(company="bank of america")

    assert len(results) == 10001
    assert call_count == 2


def test_fetch_complaint_by_id():
    detail = {"complaint_id": "999", "product": "Credit card"}
    m = MagicMock()
    m.raise_for_status = MagicMock()
    m.json.return_value = detail
    with patch("cfpb_server.requests.get", return_value=m):
        result = cfpb_server.fetch_complaint_by_id("999")
    assert result["complaint_id"] == "999"
