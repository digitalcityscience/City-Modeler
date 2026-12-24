"""shared/agent_prompt.render: the Markdown a local agent gets (no Blender)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from shared.agent_prompt import MAX_FACES, render  # noqa: E402


def _data(**over):
    d = {"check": "the last Check Geometry",
         "session": {"blender": "5.2.2", "os": "Windows 11", "python": "3.13", "file": "C:/x/city.blend", "dirty": True,
                     "scene": "Scene", "citygml_version": "3.0", "crs": "EPSG:25832", "origin": (565000.0, 5934000.0, 0.0),
                     "addon": "bl_ext.user_default.city_modeler", "code_id": "abc", "time": "t", "origin_of_prompt": "x"},
         "items": [{"building": "DEHH_1",
                    "objects": [{"name": "DEHH_1", "feature": "Building", "gml_id": "DEHH_1", "faces": 12,
                                 "parent": "", "source": "CityGML file a.gml"}],
                    "location": {"min": [0, 0, 0], "max": [10, 8, 6], "size": [10, 8, 6], "crs_min": [565000, 5934000, 0],
                                 "crs_max": [565010, 5934008, 6], "lat": 53.55, "lon": 10.0},
                    "findings": [{"code": "GE_P_NON_PLANAR_POLYGON_DISTANCE_PLANE", "label": "Not planar",
                                  "value": "12 mm", "rings_crs": [[(565000, 5934000, 0)] * 20],
                                  "blender_faces": {"Wall_1": list(range(40))}, "blender_kind": "face",
                                  "kb": {"match": "known", "kb_id": "CM-001", "title": "t", "means": "m",
                                         "repairs": [{"repair": "GE_P_NON_PLANAR", "class": "unverified",
                                                      "status": "investigating", "autonomous": True}],
                                         "next_step": "n"}}]}]}
    d.update(over)
    return d


def test_prompt_names_everything_an_agent_needs():
    t = render(_data())
    assert 'importlib.import_module("bl_ext.user_default.city_modeler.shared.agent_api")' in t
    assert "Blender 5.2.2" in t and "(unsaved changes)" in t and "EPSG:25832" in t and "565000.000" in t
    assert "Blender object `DEHH_1`" in t and "gml:id `DEHH_1`" in t and "source: CityGML file a.gml" in t
    assert "Centre lat/lon 53.550000, 10.000000" in t and "openstreetmap.org/?mlat=53.550000&mlon=10.000000" in t
    assert "**GE_P_NON_PLANAR_POLYGON_DISTANCE_PLANE**" in t and "Repair `GE_P_NON_PLANAR`: unverified" in t
    assert 'api.validate(["DEHH_1"], citydoctor=True)' in t and "Never: `api.repair`" in t


def test_long_lists_are_cut():
    t = render(_data())
    face_line = next(line for line in t.splitlines() if "Blender: object `Wall_1`" in line)
    assert face_line.count(",") == MAX_FACES - 1 and face_line.endswith("...]")
    assert "Ring 1 corners (CRS)" in next(line for line in t.splitlines() if "Ring 1" in line) and " ..." in t


def test_an_earlier_attempt_is_told_once():
    d = _data()
    f = d["items"][0]["findings"][0]
    f["tried"] = {"state": "NOT_ATTEMPTED", "attempt_id": "INC-1", "repair": None, "building": "DEHH_1",
                  "note": "n", "time": "2026-12-24 16:22:55"}
    line = next(x for x in render(d).splitlines() if "Already tried" in x)
    assert "NOT_ATTEMPTED (attempt INC-1, no repair ran)." in line  # the note repeats the next step: left out
    f["tried"].update(state="AUTO_REJECTED", repair="GE_P_NON_PLANAR", note="roof moved")
    line = next(x for x in render(d).splitlines() if "Already tried" in x)
    assert "repair `GE_P_NON_PLANAR`): roof moved. Do not repeat" in line


def test_not_georeferenced_scene():
    d = _data()
    d["session"]["crs"] = ""
    t = render(d)
    assert "not georeferenced" in t
