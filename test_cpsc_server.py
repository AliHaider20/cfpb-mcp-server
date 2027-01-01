from unittest.mock import MagicMock, patch

import pytest
from fastmcp.exceptions import ToolError

import cpsc_server as s


def rec(rid, date, title, units="About 1,000", hazard="", options=("Refund",), **extra):
    return {"RecallID": rid, "RecallNumber": f"27{rid:03d}", "RecallDate": f"{date}T00:00:00",
            "Title": title, "URL": f"https://www.cpsc.gov/Recalls/{rid}",
            "Products": [{"Name": "Widget", "Type": "Toys", "NumberOfUnits": units}],
            "Hazards": [{"Name": hazard, "HazardType": ""}], "Injuries": [{"Name": "None reported"}],
            "Remedies": [{"Name": "Stop using it."}], "RemedyOptions": [{"Option": o} for o in options],
            **extra}


def test_units_take_the_us_count_and_understand_millions():
    assert s._units("About 9,236 (In addition, about 1,278 were sold in Canada)") == 9236
    assert s._units("About 31.5 million (In addition, about 782,914 were sold in Canada)") == 31_500_000
    assert s._units("1,132,410") == 1132410
    assert s._units("About three") is None and s._units(None) is None


def test_firm_from_title_then_company_fields():
    assert s._firm({"Title": "Aria Child Recalls Strollers Due to Fall Hazards"}) == "Aria Child"
    assert s._firm({"Title": "Woolite Detergent Recalled by Reckitt Due to Risk of Exposure to Bacteria"}) == "Reckitt"
    assert s._firm({"Title": "Bed Rails Recalled Due to Entrapment; Sold on Amazon by Fuzhou Shiahaha"}) == "Fuzhou Shiahaha"
    assert s._firm({"Title": "Helmets Recalled Due to Head Injury; Imported by Yangxi and Sold Exclusively on Amazon.com"}) == "Yangxi"
    assert s._firm({"Title": "Clogs Recalled Due to Choking Hazard", "Manufacturers": [],
                    "Importers": [{"Name": "Amazon.com Services LLC, of Seattle, Washington"}]}) == "Amazon.com Services LLC"
    assert s._firm({"Title": "Heaters Recalled Due to Fire Hazard",
                    "Retailers": [{"Name": "Sold Online At:\nAmazon.com"}, {"Name": "Shanxi Yuhe, dba VQQQ, of China"}]}) == "Shanxi Yuhe, dba VQQQ"
    assert s._firm({"Title": "Recalled Due to Fire"}) == ""


def test_recalls_validates_and_maps_filters():
    for kwargs, msg in [({}, "query or a date"), ({"start_date": "12/01/2026"}, "YYYY-MM-DD"),
                        ({"start_date": "2026-12-31", "end_date": "2026-12-01"}, "after"),
                        ({"query": "%_"}, "searchable")]:
        with pytest.raises(ToolError, match=msg):
            s._recalls(**kwargs)
    with patch.object(s, "_get", return_value=[]) as get:
        s._recalls("100% cotton_[x]", "2026-01-01", "2026-12-31")
    # LIKE wildcards stripped; the title is the one text filter (the API's Hazard filter matches nothing).
    get.assert_called_once_with(RecallTitle="100 cotton x", RecallDateStart="2026-01-01", RecallDateEnd="2026-12-31")


def test_get_turns_the_fake_error_record_into_an_error():
    r = MagicMock(status_code=200)
    r.json.return_value = [{"RecallID": 0, "Title": "Error retrieving Recalls: bad date"}]
    with patch.object(s.SESSION, "get", return_value=r):
        with pytest.raises(ToolError, match="bad date"):
            s._get(RecallDateStart="x")


def test_search_counts_every_match_and_returns_newest_examples():
    rows = [rec(1, "2026-11-05", "Acme Recalls Heaters Due to Fire and Burn Hazards", options=("Refund", "Repair")),
            rec(2, "2026-12-17", "Acme Recalls Dressers Due to Tip-Over and Entrapment Hazards", units="About 2 million"),
            rec(3, "2026-12-10", "Lounge Chairs Recalled by Giantex Due to Amputation Hazard", units="",
                hazard="Fingers can be caught.", options=())]
    with patch.object(s, "_get", return_value=rows):
        out = s.search_product_recalls(start_date="2026-11-01", size=2)
    assert out["total"] == 3
    assert out["top_firms"] == {"Acme": 2, "Giantex": 1}
    assert out["by_remedy"] == {"Refund": 2, "Repair": 1}
    assert out["by_hazard"] == {"fire": 1, "burn": 1, "tip-over": 1, "entrapment": 1, "amputation or crush": 1}
    assert [r["recall_number"] for r in out["recalls"]] == ["27002", "27003"]
    assert out["recalls"][0]["units"] == 2_000_000 and out["recalls"][1]["units"] is None
