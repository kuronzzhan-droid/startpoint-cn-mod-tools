"""C09 source projection, typed draft writes and exact string round trips."""
import copy
import json

import pytest

from tests.test_corridor_source_map import _service, _write_lock, config, rule_target
from wf.studio.corridor import jsonio
from wf.studio.corridor.source_fields import ENDLESS
from wf.studio.corridor.source_map import load_rule_target, project_effective_inputs
from wf.studio.corridor.store import ConflictError, StoreError


R9 = "out/lib/rogue-r9-config-v1.json"
WIDE = "90071992547409931234567"
WIDE_PATH = "/data/effective_inputs/r9/laws/regeneration_base_triggers"
HP_PATH = "/data/effective_inputs/r9/pressure/ascensions/10/acts/2/hp_mult"


@pytest.fixture
def difficulty_target(rule_target):
    data = {
        "pressure": {
            "ascensions": [
                {"ascension": a, "acts": [{"act": act, "hp_mult": 1.2, "atk_mult": 1.1}
                                         for act in (1, 2, 3)], "gold_bps": {"battle": 8000}}
                for a in range(11)
            ],
            "elite_affix_pool": [{"id": "guard", "weight_bps": 10000}],
        },
        "endless": {"x": "17.2248", "hp_per_map": "2.5", "attack_per_map": "1.15"},
        "theme_pool": "all",
        "laws": {"regeneration_base_triggers": WIDE},
        "future": {"unchanged": True},
    }
    locked = jsonio.read_json(rule_target.rules_lock)
    metadata = jsonio.read_json(rule_target.metadata)
    files = {
        R9: jsonio.canonical(data).encode("utf-8"),
        "out/lib/content-v3j/uncapped-scaling-v1.json": b"{}",
        "out/lib/rogue-r9-rules-v1.js": b"'use strict';\n",
        "out/lib/rogue-r9-endless-v1.js": b"'use strict';\n",
    }
    for key, raw in files.items():
        rule_target.resolve_input(key).write_bytes(raw)
        locked[key] = jsonio.sha256(raw)
    metadata["data_files"].update(r9=R9, scaling="out/lib/content-v3j/uncapped-scaling-v1.json")
    for row in metadata["consumers"].values():
        row["flags"]["ROGUE_ENDLESS_V1"] = "on"
        row["capabilities"] = list(dict.fromkeys([*row["capabilities"], *ENDLESS]))
        row["verified_fields"] += ["difficulty.r9_pressure#/pressure", "difficulty.endless#/laws"]
    _write_lock(rule_target, files=locked, metadata=metadata)
    return rule_target


def test_projection_is_revisioned_and_c01_retains_untouched_bytes(config, difficulty_target):
    service = _service(config, difficulty_target)
    draft = service.workspace()
    view = service.rules({})["difficulty"]
    assert view["revision"] == draft["revision"]
    assert view["target_identity"] == draft["source"]["rule_target"]["identity"]
    fields = {field["pointer"]: field for field in view["fields"]}
    assert fields[WIDE_PATH]["value"] == WIDE
    assert fields[WIDE_PATH]["kind"] == "wide_integer"
    assert fields[WIDE_PATH]["status"] == "verified"
    assert fields[HP_PATH]["status"] == "verified"
    assert view["endless"]["theme_pool"] == {"solo": [], "coop": []}
    assert view["endless"]["maps_per_cycle"] == 3 and view["endless"]["floors_per_map"] == 20
    assert len([row for row in fields.values() if "HP 压力系数" in row["label"]]) == 33
    assert project_effective_inputs(draft, difficulty_target)[R9] == difficulty_target.resolve_input(R9).read_bytes()


def edit(service, pointer, value, revision=None):
    return service.commands({}, {
        "revision": service.workspace()["revision"] if revision is None else revision,
        "commands": [{"op": "difficulty.set", "pointer": pointer, "value": value}],
    })


def test_edit_projects_only_changed_leaf_and_uses_existing_revision_guard(config, difficulty_target):
    service = _service(config, difficulty_target)
    initial = service.workspace()
    source = load_rule_target(difficulty_target)
    after = edit(service, WIDE_PATH, WIDE + "1")
    assert after["revision"] == initial["revision"] + 1
    with pytest.raises(ConflictError):
        edit(service, HP_PATH, 1.5, revision=initial["revision"])
    expected = copy.deepcopy(source.data["r9"])
    expected["laws"]["regeneration_base_triggers"] = WIDE + "1"
    draft = service.workspace()
    projection = project_effective_inputs(draft, difficulty_target)
    assert json.loads(projection[R9]) == expected
    assert all(projection[source.pin["data_files"][role]] == raw
               for role, raw in source.raw_data.items() if role != "r9")
    assert not any(row["code"] == "B-014" and row["pointer"] == WIDE_PATH
                   for row in service.validation(draft)["findings"])
    assert difficulty_target.resolve_input(R9).read_bytes() == source.raw_data["r9"]


@pytest.mark.parametrize("pointer,value", [
    (WIDE_PATH, 9007199254740993), (WIDE_PATH, "1.5"), (WIDE_PATH, "1e18"), (WIDE_PATH, "0001"),
    (HP_PATH, True), (HP_PATH, -1),
    ("/data/effective_inputs/r9/theme_pool", "other"),
    ("/data/effective_inputs/r9/endless/hp_per_map", "3"),
])
def test_rejects_unsafe_or_unverified_edits(config, difficulty_target, pointer, value):
    service = _service(config, difficulty_target)
    before = service.workspace()
    with pytest.raises(StoreError):
        edit(service, pointer, value)
    assert service.workspace() == before


def test_legacy_workspace_keeps_old_rules_api(config):
    service = _service(config)
    assert "difficulty" not in service.rules({})
    with pytest.raises(StoreError, match="规则输入锁"):
        edit(service, WIDE_PATH, WIDE)


def test_mixed_difficulty_batch_is_atomic(config, difficulty_target):
    service = _service(config, difficulty_target)
    before = service.workspace()
    with pytest.raises(StoreError, match="第 2 条"):
        service.commands({}, {"revision": before["revision"], "commands": [
            {"op": "difficulty.set", "pointer": HP_PATH, "value": 1.5},
            {"op": "difficulty.set", "pointer": WIDE_PATH, "value": "1e18"},
        ]})
    assert service.workspace() == before
    edit(service, HP_PATH, 2)
    edit(service, HP_PATH, 1.5)
    fields = service.rules({})["difficulty"]["fields"]
    assert next(row["value"] for row in fields if row["pointer"] == HP_PATH) == 1.5
