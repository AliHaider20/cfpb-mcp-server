from unittest.mock import MagicMock, patch

import pytest
from fastmcp.exceptions import ToolError

import nhtsa_server as n

MODELS = ("F-150 REGULAR CAB", "F-150 SUPER CREW", "F-250", "RANGER")


def _c(odi, filed, components, crash=False, fire=False, injuries=0):
    return {"odiNumber": odi, "dateComplaintFiled": filed, "components": components,
            "crash": crash, "fire": fire, "numberOfInjuries": injuries, "numberOfDeaths": 0,
            "summary": "owner text"}


# Both trims return the same complaint (odi 1), as NHTSA does for one base model.
COMPLAINTS = {
    "F-150 REGULAR CAB": (_c(1, "01/15/2026", "ENGINE,POWER TRAIN", crash=True, injuries=2),
                          _c(2, "02/03/2026", "ENGINE")),
    "F-150 SUPER CREW": (_c(1, "01/15/2026", "ENGINE,POWER TRAIN", crash=True, injuries=2),
                         _c(3, "02/20/2026", "ELECTRICAL SYSTEM", fire=True)),
}


@pytest.fixture(autouse=True)
def vehicle_data():
    with patch("nhtsa_server._makes", return_value=("FORD", "HYUNDAI")), \
            patch("nhtsa_server._models", return_value=MODELS), \
            patch("nhtsa_server._complaints_for", side_effect=lambda mk, m, y: COMPLAINTS.get(m, ())):
        yield


def test_base_name_widens_to_its_trims_only():
    make, models = n._resolve("ford", "f-150", 2021)
    assert make == "FORD"
    assert models == ["F-150 REGULAR CAB", "F-150 SUPER CREW"], "F-250 must not match 'F-150'"


def test_exact_model_is_not_widened():
    assert n._resolve("Ford", "Ranger", 2021)[1] == ["RANGER"]


@pytest.mark.parametrize("make,model", [("frod", "ranger"), ("ford", "rangr")])
def test_misspelling_is_rejected_with_suggestions(make, model):
    with pytest.raises(ToolError, match="Did you mean"):
        n._resolve(make, model, 2021)


def test_stats_counts_each_complaint_once_across_trims():
    s = n.vehicle_complaint_stats("ford", "F-150", 2021)
    assert s["total_complaints"] == 3, "odi 1 is returned by both trims"
    assert (s["crashes"], s["fires"], s["injuries"]) == (1, 1, 2)
    assert {"component": "ENGINE", "complaints": 2} in s["by_component"], "multi-component split"
    assert s["by_month_filed"] == {"2026-01": 1, "2026-02": 2}


def test_component_and_date_filters():
    s = n.vehicle_complaint_stats("ford", "F-150", 2021, component="engine",
                                  date_filed_min="2026-02-01", date_filed_max="2026-02-28")
    assert s["total_complaints"] == 1


def test_unknown_component_lists_the_real_ones():
    with pytest.raises(ToolError, match="POWER TRAIN"):
        n.vehicle_complaint_stats("ford", "F-150", 2021, component="brakes")


def test_fetch_newest_first_and_crash_or_fire_filter():
    f = n.fetch_vehicle_complaints("ford", "F-150", 2021, crash_or_fire_only=True)
    assert [c["odi_number"] for c in f["complaints"]] == [3, 1]


def test_unknown_vehicle_400_is_empty_not_a_crash():
    with patch("nhtsa_server.SESSION.get", return_value=MagicMock(status_code=400)):
        assert n._get("/complaints/complaintsByVehicle", {}) == {"results": []}


INVESTIGATIONS = (
    {"nhtsaId": "EA26008", "status": "O", "openDate": "2026-12-28T00:00:00Z",
     "investigationType": "EA", "subject": "Electronic door handles become inoperative",
     "description": "MY 2021 Tesla Model Y vehicles"},
    {"nhtsaId": "DP77006", "status": "C", "investigationType": "DP",  # old: no openDate
     "subject": "FAILURE OF REAR AIR BRAKE SYSTEM", "description": ""},
)


def test_investigation_search_needs_every_word_and_filters():
    with patch("nhtsa_server._investigations", return_value=INVESTIGATIONS):
        hit = n.search_investigations("tesla door")
        assert [i["nhtsa_id"] for i in hit["investigations"]] == ["EA26008"]
        assert hit["investigations"][0]["type"] == "Engineering Analysis"
        assert n.search_investigations("tesla door", status="closed")["total_matches"] == 0
        assert n.search_investigations("brake")["investigations"][0]["opened"] is None
        assert n.search_investigations("brake", opened_after="2020-01-01")["total_matches"] == 0


def test_clean_strips_html_and_repairs_double_encoding():
    assert n._clean("<p>vehicle\u00e2\u20ac\u2122s&nbsp;battery</p>") == "vehicle\u2019s battery"


def test_short_investigation_page_is_an_error_not_missing_data():
    def fake_get(path, params):
        rows = [{"nhtsaId": str(i)} for i in range(100 if params["offset"] == 0 else 10)]
        return {"results": rows, "meta": {"pagination": {"total": 250}}}

    n._investigations.cache_clear()
    with patch("nhtsa_server._get", side_effect=fake_get), \
            patch.object(n, "_INV_CACHE", n.Path("does/not/exist.json")):
        with pytest.raises(ToolError, match="120 of 250"):
            n._investigations()
    n._investigations.cache_clear()
