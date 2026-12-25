"""Event authoring from an audited input lock through the candidate reducer."""
import json
import os
from pathlib import Path

import pytest

from tests.test_corridor_source_map import _service, _write_lock, config, rule_target
from wf.studio.corridor import jsonio
from wf.studio.corridor.oracle import compare_case
from wf.studio.corridor.runner.inputs import read_bundle
from wf.studio.corridor.runner.quickjs import QuickJs
from wf.studio.corridor.source_map import project_effective_inputs
from wf.studio.corridor.store import ConflictError, StoreError
from wf.studio.corridor.workspace import import_from_sources


def pair(zh, en):
    return {"zh": zh, "en": en}


def effect(kind, value):
    return {"type": kind, "value": value, "scope": "run", "runtime": "server", "trigger": "on_choose"}


def option(zh, en, kind, value, **extra):
    return {"label": pair(zh, en), "result": pair(f"结果 {zh}", f"Result {en}"),
            "effects": [effect(kind, value)], **extra}


@pytest.fixture
def selected_rule_target(config, rule_target):
    legacy = import_from_sources(config)[0]["data"]
    data = {
        "legacy_events": ("data/events.json", legacy["events"]),
        "pool_policy": ("rogue_pool_policy.json", {"schema_version": 1, "policy": {}}),
        "locales": ("data/locales_v3.json", legacy["locales"]),
        "event_catalog": ("content-v3h/rogue-content-v3h.json", {"events": [
            {"event_id": "e101", "story_key": "s101", "title": "Template", "weight": 1,
             "acts": [1, 2, 3], "rarity": "common", "feature_flag": "events_v2", "enabled": True,
             "conditions": {"all": []}, "options": [
                 {"option_id": "e101.leave", "label_key": "e101.leave", "effects": [effect("leave", True)]}]}
        ], "future": "9007199254740993"}),
        "stories": ("content-v3h/stories.zh-en.json",
                    {"s101": {"title": pair("模板", "Template"), "body": pair("正文", "Body"),
                              "options": [{"key": "e101.leave", "label": pair("离开", "Leave"), "result": pair("", "")}]}}),
        "event_extension": ("content-v3j/content-pack-v3m.json", {"events": [
            {"event_id": "e515", "story_key": "s515", "title": "Extension", "weight": 1,
             "acts": [1], "options": [{"option_id": "e515.leave", "label_key": "e515.leave",
                                       "effects": [effect("leave", True)]}]}
        ]}),
        "story_extension": ("content-v3j/stories-v3m.zh-en.json",
                            {"s515": {"title": pair("故事", "Story"), "body": pair("正文", "Body"),
                                      "options": [{"key": "e515.leave", "label": pair("离开", "Leave"),
                                                   "result": pair("", "")}]}}),
    }
    files = jsonio.read_json(rule_target.rules_lock)
    meta = jsonio.read_json(rule_target.metadata)
    for role, (key, value) in data.items():
        destination = rule_target.resolve_input(key)
        destination.parent.mkdir(parents=True, exist_ok=True)
        jsonio.write_json(destination, value)
        files[key] = jsonio.sha256(destination.read_bytes())
        meta["data_files"][role] = key
    _write_lock(rule_target, files=files, metadata=meta)
    return rule_target


@pytest.fixture
def service(config, selected_rule_target):
    return _service(config, selected_rule_target)


def commands(service, *edits):
    return service.commands({}, {"revision": service.workspace()["revision"], "commands": list(edits)})


@pytest.fixture
def created(service):
    opts = [
        option("领取", "Claim", "gain_gold", 12, requires={"min_gold": 5}, refs=["T01", "SP01"]),
        option("问询", "Ask", "gain_gold", 1),
        option("强化", "Upgrade", "enhance_weapon", {"selection": "one_run_unupgraded_nontemporary"}),
        option("离开", "Leave", "leave", True),
    ]
    output = commands(service, {"op": "event.story.create", "role": "event_catalog", "template": "e101",
                                "title": pair("回廊", "Corridor"), "body": pair("选择", "Choose"),
                                "min_missing_lives": 1, "options": opts})
    return output["results"][0]["event_id"]


def entry(service, eid):
    return next(row for row in service.events({})["stories"] if row["event"]["event_id"] == eid)


def edit(service, eid, **fields):
    return commands(service, {"op": "event.story.update", "role": "event_catalog", "event_id": eid, **fields})


def revise(service, eid):
    original = entry(service, eid)
    claim, ask, upgrade, leave = (row["option_id"] for row in original["event"]["options"])
    edit(service, eid, weight=7, options=[{"option_id": leave}, {"option_id": claim, "effects": [effect("gain_gold", 17)]},
                                          {"option_id": upgrade}])
    return original, [leave, claim, upgrade], ask


def test_create_reorder_delete_and_project(service, created, selected_rule_target):
    before, ordered, removed = revise(service, created)
    actual = entry(service, created)
    assert [option["option_id"] for option in actual["event"]["options"]] == ordered
    assert [option["label_key"] for option in actual["event"]["options"]] == [option["key"] for option in actual["story"]["options"]]
    assert [option["result"]["en"] for option in actual["story"]["options"]] == ["Result Leave", "Result Claim", "Result Upgrade"]
    assert service.events({})["option_refs"] == {ordered[1]: ["T01", "SP01"]}
    assert any(tombstone["id"] == removed for tombstone in service.workspace()["lifecycle"]["tombstones"])
    assert before["event"]["weight"] == 1 and actual["event"]["weight"] == 7
    draft = service.workspace()
    projection = project_effective_inputs(draft, selected_rule_target)
    assert projection == project_effective_inputs(draft, selected_rule_target)
    assert json.loads(projection["content-v3h/rogue-content-v3h.json"])["future"] == "9007199254740993"
    findings = service.events({})["story_findings"]
    assert any(f["entity_id"] == created and "条目数" in f["message"] for f in findings)
    assert any(f["pointer"].endswith(ordered[1]) and f["related_ids"] == ["T01", "SP01"] for f in findings)


def test_invalid_target_reference_stale_revision_and_atomic_batch(service, created):
    doc = service.workspace()
    oid = entry(service, created)["event"]["options"][0]["option_id"]
    update = {"op": "event.story.update", "role": "event_catalog", "event_id": created}
    with pytest.raises(StoreError):
        commands(service, {**update, "weight": 9}, {**update, "options": [{"option_id": oid, "refs": ["BAD"]}]})
    with pytest.raises(StoreError):
        commands(service, {**update, "options": [{"option_id": "foreign"}]})
    with pytest.raises(ConflictError):
        service.commands({}, {"revision": doc["revision"] - 1, "commands": [update]})
    assert service.workspace() == doc


def test_empty_eligible_set_and_locale_errors_are_diagnostic(service, created):
    leave = entry(service, created)["event"]["options"][-1]["option_id"]
    edit(service, created, title=pair("领取 {gold}", "Claim"), options=[{"option_id": leave}])
    findings = service.events({})["story_findings"]
    assert any("非离开" in f["message"] for f in findings)
    assert any("placeholders" in f["message"] for f in findings)


def test_extension_story_uses_its_own_effective_input(service):
    commands(service, {"op": "event.story.update", "role": "event_extension", "event_id": "e515",
                       "title": pair("扩展", "Extension")})
    inputs = service.workspace()["data"]["effective_inputs"]
    assert inputs["story_extension"]["s515"]["title"] == pair("扩展", "Extension")
    assert inputs["stories"]["s101"]["title"] == pair("模板", "Template")


def test_trial_story_override_is_the_edited_source(config, selected_rule_target):
    target = selected_rule_target
    metadata = jsonio.read_json(target.metadata)
    files = jsonio.read_json(target.rules_lock)
    base_key = metadata["data_files"]["stories"]
    patch_key = metadata["data_files"]["story_extension"]
    stories = jsonio.read_json(target.resolve_input(patch_key))
    stories["s101"] = jsonio.read_json(target.resolve_input(base_key))["s101"]
    stories["s101"]["title"] = pair("覆盖", "Override")
    jsonio.write_json(target.resolve_input(patch_key), stories)
    files[patch_key] = jsonio.sha256(target.resolve_input(patch_key).read_bytes())
    _write_lock(target, files=files, metadata=metadata)
    service = _service(config, target)
    assert entry(service, "e101")["story"]["title"] == pair("覆盖", "Override")
    edit(service, "e101", title=pair("新标题", "New title"))
    inputs = service.workspace()["data"]["effective_inputs"]
    assert inputs["stories"]["s101"]["title"] == pair("模板", "Template")
    assert inputs["story_extension"]["s101"]["title"] == pair("新标题", "New title")


def test_legacy_reorder_delete_weight_project_with_stable_indices(service):
    row = next(item for item in service.events({})["events"] if len(item["options"]) >= 2)
    eid = row["event"]["event_id"]
    left, right = row["options"][:2]
    commands(service, {"op": "event.option.move", "event_id": eid, "option_id": right["option_id"], "to": 0},
             {"op": "event.option.delete", "event_id": eid, "option_id": left["option_id"]},
             {"op": "event.update", "event_id": eid, "policy": {"weight_multiplier": 3}})
    ws = service.workspace()
    inputs = ws["data"]["effective_inputs"]
    assert inputs["legacy_events"] == ws["data"]["events"]
    ids = inputs["pool_policy"]["policy"]["event_option_ids"][eid]
    assert ids[0] == right["option_id"] and left["option_id"] not in ids
    assert inputs["pool_policy"]["policy"]["events"][eid]["weight_multiplier"] == 3
    for lang in ("zh", "en"):
        key = f"rogue.event.{eid}.option.0"
        assert inputs["locales"][lang].get(key) == right[lang]


@pytest.mark.parametrize("lane", ["solo", "room"])
def test_projected_draft_is_read_by_actual_reducer(service, created, selected_rule_target, lane):
    lock = os.getenv("WF_CORRIDOR_ORACLE_LOCK")
    if not lock:
        pytest.skip("WF_CORRIDOR_ORACLE_LOCK must pin the C02 candidate bundles and PC DLL")
    import gzip
    from dataclasses import replace

    witness = Path(__file__).parent / "corridor_cases/events/witness.cjs"
    config = json.loads(Path(lock).read_text(encoding="utf-8-sig"))
    bundle = read_bundle(lane=lane, **config[lane])
    quickjs = QuickJs(**config["quickjs"])
    hook = """
const c06Prior = globalThis.__wf_dispatch;
globalThis.__wf_dispatch = (op, raw) => {
  if (op !== 'c06_witness' && op !== 'room_c06_witness') return c06Prior(op, raw);
  const projected = JSON.parse(raw).draft;
  return JSON.stringify(eventWitness(globalThis.__wf_internal.makeRequire('/wf/out/lib'), projected));
};"""
    source = gzip.decompress(bundle.source_gzip) + b"\n" + witness.read_bytes() + hook.encode()
    bundle = replace(bundle, source_gzip=gzip.compress(source, mtime=0))
    _, order, _ = revise(service, created)
    target = entry(service, created)
    ws = service.workspace()
    projected = project_effective_inputs(ws, selected_rule_target)
    event = next(row for row in json.loads(projected["content-v3h/rogue-content-v3h.json"])["events"]
                 if row["event_id"] == created)
    stories = json.loads(projected["content-v3h/stories.zh-en.json"])
    draft = {"event": event, "story": stories[event["story_key"]]}
    case = {"id": "c06", "seed": 606, "now_ms": 1760000000000, "steps": [
        {"op": "c06_witness" if lane == "solo" else "room_c06_witness", "body": {"draft": draft}}]}
    # The C01 fixture has its own input identity. The C02 engine keeps the
    # reviewed candidate identity and receives the fixture as script input.
    result = compare_case(bundle, case, quickjs)
    assert result["matched"], result.get("difference") or result.get("issues")
    read = result["steps"][0]["value"]
    assert "23 unique IDs" in read["loaderError"]
    assert all("error" not in row for row in read["normalized"]), read["normalized"]
    assert [row["option_id"] for row in read["view"]["options"]] == order
    assert [row["label_en"] for row in read["view"]["options"]] == ["Leave", "Claim", "Upgrade"]
    assert read["view"]["title_en"] == target["story"]["title"]["en"]
    assert read["rejected"]["code"] == read["empty"]["code"] == "OPTION_DISABLED"
    assert read["invalid"]["code"] == "INVALID_TARGET"
    assert read["declined"] == "traveler_rest"
    assert read["eventCondition"] == "traveler_rest"
    assert read["left"]["option_id"] == order[0] and read["poorGold"] == 0
    assert read["claimed"]["story"]["result"]["en"] == "Result Claim"
    assert read["repeated"] == {"receipt": read["claimed"], "replay": True}
    assert read["gold"] == 22
    assert read["drawAfter"].count(created) > read["drawBefore"].count(created)
