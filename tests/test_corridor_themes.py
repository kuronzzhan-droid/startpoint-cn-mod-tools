from copy import deepcopy
import json
import os
from pathlib import Path

import pytest

from wf.studio.corridor import encounters
from wf.studio.corridor.routes import CorridorService


ROLES = ("battle", "elite", "mini_boss", "act_boss", "final_boss")


@pytest.fixture
def sr005():
    sources = {
        str(element): {
            "native_quest_id": 100 + element,
            "element": element,
            "name": f"Enemy {element}",
            "source_ref": f"fixture:{element}",
            "native_background": "fixture",
            "native_manifest_hash": f"sha256:{element:064x}",
        }
        for element in range(1, 8)
    }
    sources["7"]["element"] = 0
    hosts = [
        {"quest_id": source["native_quest_id"], "source_quest_id": int(key), "element": source["element"]}
        for key, source in sources.items()
    ]
    theme_ids = [f"theme_{i}" for i in range(12)]
    themes = [
        {
            "theme_id": key, "name": key, "name_key": f"theme.{key}", "enabled": i < 11,
            "act_slots": [i % 3 + 1], "coop_certified": True, "map_bg": ["map.png"],
            "landmark_atlas": "atlas", "hosts": {role: deepcopy(hosts[:6]) for role in ROLES},
        }
        for i, key in enumerate(theme_ids)
    ]
    themes[0]["hosts"]["battle"] = [hosts[6], *themes[0]["hosts"]["battle"]]
    return {
        "themes": {"themes": themes},
        "catalog": {"sources": sources},
        "evidence": {
            "map_assets": ["map.png", "atlas"],
            "installed_hosts": {str(s["native_quest_id"]): s["native_manifest_hash"] for s in sources.values()},
            "certified_hosts": {str(s["native_quest_id"]): int(key) for key, s in sources.items()},
        },
    }


@pytest.fixture
def run():
    return {
        "theme_ids": ["theme_0", "theme_1", "theme_2"],
        "element": 2,
        "mode": "coop",
        "floors": [
            [{"node_id": 1, "act": 1, "kind": "battle", "next": [2]}],
            [{"node_id": 2, "act": 2, "kind": "boss", "next": [3]}],
            [{"node_id": 3, "act": 3, "kind": "boss", "next": [4], "r9_boss_index": 1,
              "difficulty_v6": {"actual_source_quest_id": 1, "native_quest_id": 101,
                                "native_manifest_hash": f"sha256:{1:064x}"}}],
            [{"node_id": 4, "act": 3, "kind": "boss", "next": [], "r9_boss_index": 2,
              "difficulty_v6": {"actual_source_quest_id": 2, "native_quest_id": 102,
                                "native_manifest_hash": f"sha256:{2:064x}"}}],
        ],
        "ascension": "10",
    }


def test_new_theme_encounter_and_route_have_static_binding(sr005, run):
    before = deepcopy(sr005)
    view = encounters.theme_encounters(sr005, run=run)
    assert not view["issues"]
    assert len(view["endless_pool"]["solo"]) == 12
    assert "theme_11" not in view["mainline_pools"]["solo"][3]
    assert view["endless_pool"]["coop"] == []
    assert view["mainline_pools"]["coop"][1] == ["theme_0", "theme_3", "theme_6", "theme_9"]
    theme = view["themes"][0]
    assert (theme["name_key"], theme["act_slots"], theme["map_bg"]) == ("theme.theme_0", [1], ["map.png"])
    host = theme["hosts"]["battle"][0]
    assert (host["quest_id"], host["source_quest_id"], host["element"]) == (107, 7, 0)
    assert host["source_ref"] == "fixture:7" and host["resources_verified"] is True
    assert view["route"] == [1, 2, 3, 4]
    assert any(entry["quest_id"] == 107 for entry in view["bindings"]["1"])
    assert view["bindings"]["1"][0]["binding_source"] == "static_candidate"
    assert [entry["quest_id"] for entry in view["bindings"]["3"]] == [101]
    assert [entry["quest_id"] for entry in view["bindings"]["4"]] == [102]
    assert view["bindings"]["4"][0]["binding_source"] == "provided_plan"
    assert sr005 == before


@pytest.mark.parametrize(("damage", "code"), [
    ("empty", "EMPTY_POOL"), ("route", "NO_ROUTE"), ("role", "MISSING_ROLE"),
    ("certificate", "UNCERTIFIED_HOST"), ("gauntlet", "MISSING_FINAL_BOSS_BINDING"),
    ("repeat", "ENDLESS_THEME_REPEAT"), ("resource", "HOST_RESOURCE_MISSING"),
    ("boss_edge", "MISSING_FINAL_BOSS_BINDING"), ("boss_plan", "MISSING_FINAL_BOSS_BINDING"),
])
def test_diagnostics(sr005, run, damage, code):
    if damage == "empty":
        sr005["themes"]["themes"][0]["hosts"]["battle"] = []
    elif damage == "route":
        run["floors"][0][0]["next"] = []
    elif damage == "role":
        del sr005["themes"]["themes"][0]["hosts"]["elite"]
    elif damage == "certificate":
        sr005["evidence"]["certified_hosts"]["107"] = 1
    elif damage == "gauntlet":
        run["floors"].pop()
    elif damage == "repeat":
        run.update(mode="solo", endless=True, previous_themes=["theme_1", "theme_0"])
    elif damage == "resource":
        sr005["evidence"]["installed_hosts"]["107"] = "sha256:wrong"
    elif damage == "boss_edge":
        run["floors"][-2][0]["next"] = []
    else:
        run["floors"][-1][0]["difficulty_v6"]["native_manifest_hash"] = "sha256:wrong"
    view = encounters.theme_encounters(sr005, run=run)
    assert not view["route"]
    issues = view["issues"]
    assert any(issue["code"] == code and issue["pointer"].startswith("/") for issue in issues)


def test_missing_evidence_does_not_imply_coop_or_installed_assets(sr005):
    del sr005["evidence"]
    view = encounters.theme_encounters(sr005)
    host = view["themes"][0]["hosts"]["battle"][0]
    assert host["resources_verified"] is None
    assert host["coop_certified"] is None
    assert view["themes"][0]["resources_verified"] is None
    assert view["endless_pool"]["coop"] == []
    assert len(view["endless_pool"]["solo"]) == 12


def test_engine_plan_can_bind_an_installed_certified_variant(sr005, run):
    digest = f"sha256:{108:064x}"
    sr005["catalog"]["sources"]["2"]["variants"] = [{"native_quest_id": 108, "native_manifest_hash": digest}]
    sr005["evidence"]["installed_hosts"]["108"] = digest
    sr005["evidence"]["certified_hosts"]["108"] = 2
    run["floors"][-1][0]["difficulty_v6"].update(native_quest_id=108, native_manifest_hash=digest)
    view = encounters.theme_encounters(sr005, run=run)
    assert view["route"] == [1, 2, 3, 4]
    assert [entry["quest_id"] for entry in view["bindings"]["4"]] == [108]


def test_endless_can_use_a_staged_theme_seen_before_the_previous_map(sr005):
    run = {"mode": "solo", "endless": True, "theme_ids": ["theme_11"],
           "previous_themes": ["theme_11", "theme_0"]}
    view = encounters.theme_encounters(sr005, run=run)
    assert view["issues"] == []
    assert "theme_11" in view["endless_pool"]["solo"]
    assert "theme_11" not in view["mainline_pools"]["solo"][3]


def test_encounter_endpoint_keeps_legacy_payload_and_projects_supplied_input(sr005, monkeypatch):
    workspace = {"revision": 5, "data": {"rules": {}, "encounter_pool": {}},
                 "policy": {"encounters": {}, "acts": {}}}
    service = object.__new__(CorridorService)
    monkeypatch.setattr(service, "workspace", lambda: workspace)
    assert "theme_matrix" not in service.encounters({})
    workspace["data"]["sr005"] = sr005
    response = service.encounters({})
    assert response["revision"] == 5
    assert response["acts"] == []
    assert len(response["theme_matrix"]["endless_pool"]["solo"]) == 12
    workspace["data"]["sr005"] = {}
    response = service.encounters({})
    assert response["revision"] == 5 and response["acts"] == []
    assert response["theme_matrix"]["issues"][0]["code"] == "INVALID_SR005_INPUT"


def test_integrated_catalog_when_explicitly_supplied():
    root = os.environ.get("WF_CORRIDOR_C04_CONTENT")
    if not root:
        pytest.skip("explicit read-only SR-005 content directory unavailable")
    inputs = {
        key: json.loads((Path(root) / filename).read_text(encoding="utf-8"))
        for key, filename in (("themes", "themes-sr005-v1.json"), ("catalog", "official-sr005.json"))
    }
    view = encounters.theme_encounters(inputs)
    assert len(view["themes"]) == len(view["endless_pool"]["solo"]) == 12
    assert all(view["mainline_pools"]["solo"].values())
    assert view["issues"] == []
