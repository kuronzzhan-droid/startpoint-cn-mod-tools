"""C01 source-lock, capability and draft fixtures. No game or server starts."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
import json
import os
import shutil
import subprocess
from pathlib import Path
from threading import Barrier

import pytest

from tests import corridor_fixtures
from wf.studio.corridor import jsonio, release
from wf.studio.corridor.layout import RUNTIME_FILES, CorridorConfig, RuleTarget
from wf.studio.corridor.routes import CorridorService
from wf.studio.corridor.source_fields import CONSUMERS, THEMES
from wf.studio.corridor.source_map import RuleSourceError, field_matrix, load_rule_target, project_effective_inputs
from wf.studio.corridor.store import ConflictError, StoreError
from wf.studio.corridor.validate import schema_errors, validate
from wf.studio.corridor.workspace import bind_rule_target, dump, import_from_sources, option_key


RELICS = "out/lib/rogue-relic-config-v6.json"
EFFECTS = "out/lib/rogue-effect-table-v6.json"
MOD_JS = "out/lib/rogue-mod-weight-v1.js"
MODULES = (
    "rogue-relic-rules-v6", "rogue-effect-table-v6", "rogue-supply-catalog-v6",
    "rogue-theme-rules-v1", "rogue-sr005-v1", "rogue-mod-weight-v1",
)
VERIFIED_GROUPS = [
    "relics.definitions", "relics.effect_rows", "supplies.effect_rows", "encounters.source_and_pool",
    "encounters.theme", "pools.mod_weight", "locales.native_keys",
]


def _write_lock(source, *, files=None, metadata=None):
    if files is None:
        files = jsonio.read_json(source.rules_lock)
    if metadata is None:
        metadata = jsonio.read_json(source.metadata)
    raw = json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
    identity = jsonio.sha256(raw)
    metadata["rules_id"] = identity
    for consumer in metadata["consumers"].values():
        consumer["rules_id"] = identity
    source.rules_lock.write_bytes(raw)
    jsonio.write_json(source.metadata, metadata)


@pytest.fixture
def rule_target(tmp_path):
    root = tmp_path / "reviewed-inputs"
    fixture_data = {
        "relics_v6": (RELICS, b'\xef\xbb\xbf{\r\n "relics": [{"relic_id": "T01", "enabled": true, "future": {"z": 0, "a": 1}}]\r\n}\r\n'),
        "effects_v6": (EFFECTS, b'{"entries":[{"id":"T01","kind":"relic","effects":[{"base":"1"}]},'
                        b'{"id":"SP01","kind":"supply","effects":[{"base":"9007199254740993"}]}]}'),
        "sr005": ("out/lib/content-v3j/official-sr005.json", b'{"sources":{},"pools":{}}'),
        "themes": ("out/lib/content-v3j/themes-sr005-v1.json", b'{"themes":[{"theme_id":"demo","enabled":true}]}'),
        "mod_weight": ("out/lib/content-v3j/mod-weight-v1.json", b'{"weights":{"demo":1}}'),
        "locales": ("content/data/locales_v3.json", '{"zh":{"k":"例"},"en":{"k":"Demo"}}'.encode()),
    }
    fixture_bytes = {key: raw for key, raw in fixture_data.values()}
    fixture_bytes.update({f"out/lib/{module}.js": b"'use strict';\n" for module in MODULES})
    for key, raw in fixture_bytes.items():
        path = root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    source = RuleTarget(tmp_path / "rules-lock.json", tmp_path / "target.json", lambda key: root / key)
    _write_lock(source, files={key: jsonio.sha256(raw) for key, raw in fixture_bytes.items()}, metadata={
        "schema_version": 1, "content_version": "sha256:" + "1" * 64, "profile": "trial_preview",
        "compiler_version": "fixture-v1", "data_files": {role: key for role, (key, _) in fixture_data.items()},
        "consumers": {name: {"package_id": f"fixture-{name}", "package_sha256": "2" * 64,
                             "flags": {"ROGUE_SR005_POOLS": "on"}, "capabilities": [*THEMES, "corridor_supplies_v1"],
                             "verified_fields": [row["id"] for row in field_matrix() if row["group"] in VERIFIED_GROUPS]}
                      for name in CONSUMERS},
    })
    return source


@pytest.fixture
def config(tmp_path):
    paths = corridor_fixtures.build(tmp_path / "legacy")
    return CorridorConfig(paths["data"], paths["proto"], tmp_path / "drafts")


def _service(config, rule_target=None):
    service = CorridorService(app=None, config=config, rule_target=rule_target)
    service.import_source({}, {"revision": None})
    return service


def _findings(result, code):
    return [item for item in result["findings"] if item["code"] == code]


def test_static_matrix_covers_eight_domains_without_auto_promoting_a_reader():
    fields = field_matrix()
    assert {row["domain"] for row in fields} == {
        "relics", "supplies", "events", "encounters", "pools", "shop", "difficulty", "locales",
    }
    assert len(fields) == len({row["id"] for row in fields})
    assert all(row["status"] == "candidate" and row["file"] is None and row["precedence"] for row in fields)
    assert all(tuple(row["consumers"]) == CONSUMERS for row in fields)
    endless = next(row for row in fields if row["id"] == "difficulty.endless#/endless")
    assert endless["flags"] == {"ROGUE_ENDLESS_V1": "on"}
    assert endless["modes"] == ["solo"]
    assert endless["consumers"]["room_vm"]["status"] == "unavailable"


def test_rule_lock_round_trip_checks_raw_bytes_and_preserves_wide_numbers(config, rule_target):
    service = _service(config, rule_target)
    draft = service.workspace()
    before = load_rule_target(rule_target)
    assert draft["source"]["rule_target"] == before.pin
    assert before.pin["compiler_version"] == "fixture-v1"
    assert before.pin["source_js_sha256"][MOD_JS] == jsonio.sha256(rule_target.resolve_input(MOD_JS).read_bytes())
    assert before.pin["effective_data_sha256"]["relics_v6"] == jsonio.sha256(before.raw_data["relics_v6"])
    assert not schema_errors(draft)
    assert jsonio.parse(dump(draft)) == draft
    assert draft["data"]["effective_inputs"]["effects_v6"]["entries"][1]["effects"][0]["base"] == "9007199254740993"
    files = project_effective_inputs(draft, rule_target)
    assert files == {before.pin["data_files"][role]: raw for role, raw in before.raw_data.items()}
    assert service.validation(draft)["blockers"] == 0
    assert service.store.snapshots() == []
    with pytest.raises(StoreError, match="Unity 回廊投影"):
        service.build({}, {"revision": draft["revision"]})


def test_v1_unknown_fields_tombstones_and_bilingual_options_survive(config, rule_target):
    events = config.data_dir / "events.json"
    source_events = jsonio.read_json(events)
    event = next(row for row in source_events if row["event_id"] == "e002")
    event["future"] = {"enabled": False}
    event["options"][-1]["next_version"] = {"number": "9007199254740993"}
    jsonio.write_json(events, source_events)
    service = _service(config)
    before = service.workspace()
    legacy_bytes = release.compile_runtime(before, service.store.base_raw())
    assert all(legacy_bytes[spec.release] == config.source_path(spec).read_bytes() for spec in RUNTIME_FILES)
    initial_ids = before["policy"]["event_option_ids"]["e002"]
    last = len(initial_ids) - 1
    retained_text = {lang: before["data"]["locales"][lang][option_key("e002", last)] for lang in ("zh", "en")}
    result = service.commands({}, {"revision": before["revision"], "commands": [
        {"op": "event.option.move", "event_id": "e002", "option_id": initial_ids[last], "to": 0},
        {"op": "event.option.delete", "event_id": "e002", "option_id": initial_ids[0]},
    ]})
    exported = jsonio.parse(service.export({"format": ["workspace"]}).body)
    service.import_workspace({}, {"revision": result["revision"], "workspace": exported})
    stored = service.workspace()
    assert stored["schema_version"] == 1 and "rule_target" not in stored["source"]
    assert stored["policy"]["event_option_ids"]["e002"] == [initial_ids[-1], *initial_ids[1:last]]
    assert {lang: stored["data"]["locales"][lang][option_key("e002", 0)] for lang in retained_text} == retained_text
    saved_event = next(row for row in stored["data"]["events"] if row["event_id"] == "e002")
    assert saved_event["future"] == {"enabled": False}
    assert saved_event["options"][0]["next_version"] == {"number": "9007199254740993"}
    assert any(row["id"] == initial_ids[0] for row in stored["lifecycle"]["tombstones"])
    bound = bind_rule_target(stored, rule_target)
    assert bound["policy"] == stored["policy"] and bound["lifecycle"] == stored["lifecycle"]
    assert bound["data"]["locales"] == stored["data"]["locales"]
    assert not schema_errors(bound)


@pytest.mark.parametrize("first", ["edit", "import"])
def test_revision_conflict_precedes_import_side_effects(config, first):
    service = _service(config)
    expected = service.workspace()["revision"]
    edit = lambda: service.commands({}, {"revision": expected, "commands": [
        {"op": "rules.set", "path": "/shop/heal_price", "value": 85},
    ]})
    reimport = lambda: service.import_source({}, {"revision": expected})
    operations = {"edit": edit, "import": reimport}
    operations[first]()
    committed = service.workspace()
    base = service.store.base_raw()
    snapshots = service.store.snapshots()
    audit = service.store.audit_tail()
    stale = "import" if first == "edit" else "edit"
    with pytest.raises(ConflictError, match="revision"):
        operations[stale]()
    assert service.workspace() == committed
    assert service.store.base_raw() == base
    assert service.store.snapshots() == snapshots
    assert service.store.audit_tail() == audit


def test_first_import_checks_revision_before_writing(config):
    service = CorridorService(app=None, config=config)
    with pytest.raises(ConflictError, match="revision"):
        service.import_source({}, {"revision": 1})
    assert not config.store.exists()


def test_same_service_serializes_two_imports_at_one_revision(config, rule_target):
    service = _service(config, rule_target)
    start = Barrier(2)

    def import_next():
        start.wait(timeout=5)
        try:
            return service.import_source({}, {"revision": 1})["revision"]
        except ConflictError:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as threads:
        results = list(threads.map(lambda _: import_next(), range(2)))
    assert set(results) == {2, "conflict"}
    assert service.workspace()["revision"] == 2
    assert service.store.snapshots() == []


def test_imported_draft_from_an_old_base_is_rejected_before_mutation(config):
    service = _service(config)
    old = service.workspace()
    rules_file = config.proto_server / "src" / "rogue_corridor_v1.json"
    rules = jsonio.read_json(rules_file)
    rules["shop"]["heal_price"] = 78
    jsonio.write_json(rules_file, rules)
    service.import_source({}, {"revision": old["revision"]})
    current = service.workspace()
    snapshots = service.store.snapshots()
    with pytest.raises(ConflictError, match="源基底"):
        service.import_workspace({}, {"revision": current["revision"], "workspace": old})
    assert service.workspace() == current
    assert service.store.snapshots() == snapshots


@pytest.mark.parametrize("drift", ["data", "js", "profile", "flag", "package", "compiler"])
def test_reapproved_identity_does_not_silently_repin_old_draft(config, rule_target, drift):
    service = _service(config, rule_target)
    draft = service.workspace()
    files = jsonio.read_json(rule_target.rules_lock)
    metadata = jsonio.read_json(rule_target.metadata)
    if drift in ("data", "js"):
        key = RELICS if drift == "data" else MOD_JS
        path = rule_target.resolve_input(key)
        path.write_bytes(path.read_bytes() + b"\n")
        files[key] = jsonio.sha256(path.read_bytes())
    elif drift == "profile":
        metadata["profile"] = "formal"
    elif drift == "flag":
        metadata["consumers"]["solo_vm"]["flags"]["ROGUE_SR005_POOLS"] = "off"
    elif drift == "package":
        metadata["consumers"]["client"]["package_sha256"] = "3" * 64
    else:
        metadata["compiler_version"] = "fixture-v2"
    _write_lock(rule_target, files=files, metadata=metadata)
    with pytest.raises(RuleSourceError) as caught:
        project_effective_inputs(draft, rule_target)
    assert caught.value.code == "stale_base"
    with pytest.raises(RuleSourceError, match="草稿规则基底"):
        bind_rule_target(draft, rule_target)
    assert _findings(service.validation(draft), "B-013")[0]["related_ids"] == ["stale_base"]
    assert service.workspace() == draft


@pytest.mark.parametrize(("key", "change", "code"), [
    (MOD_JS, "missing", "missing_module"), (EFFECTS, "missing", "missing_input"),
    (MOD_JS, "tamper", "hash_mismatch"), (EFFECTS, "tamper", "hash_mismatch"),
])
def test_same_revision_rereads_bytes_and_rejects_missing_or_tampered_inputs(config, rule_target, key, change, code):
    service = _service(config, rule_target)
    draft = service.workspace()
    assert service.validation(draft)["blockers"] == 0
    path = rule_target.resolve_input(key)
    if change == "missing":
        path.unlink()
    else:
        stamp = path.stat()
        raw = path.read_bytes()
        path.write_bytes(b"?" + raw[1:])
        os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert _findings(service.validation(draft), "B-013")[0]["related_ids"] == [code]
    with pytest.raises(RuleSourceError) as caught:
        service.import_source({}, {"revision": draft["revision"]})
    assert caught.value.code == code
    assert service.workspace() == draft
    assert service.store.audit_tail()[0]["revision_after"] == draft["revision"]


def test_package_rules_id_mismatch_is_rejected(rule_target):
    metadata = jsonio.read_json(rule_target.metadata)
    metadata["consumers"]["room_vm"]["rules_id"] = "0" * 64
    jsonio.write_json(rule_target.metadata, metadata)
    with pytest.raises(RuleSourceError, match="room_vm") as caught:
        load_rule_target(rule_target)
    assert caught.value.code == "rules_id_mismatch"


def test_paths_and_duplicate_json_are_rejected_before_resolving(rule_target):
    def unexpected_resolver(_):
        pytest.fail("invalid lock reached input resolver")

    source = RuleTarget(rule_target.rules_lock, rule_target.metadata, unexpected_resolver)
    rule_target.rules_lock.write_text(json.dumps({"../module.js": "0" * 64}), encoding="utf-8")
    with pytest.raises(RuleSourceError) as caught:
        load_rule_target(source)
    assert caught.value.code == "invalid_lock"
    rule_target.rules_lock.write_text('{"a":0,"a":1}', encoding="utf-8")
    with pytest.raises(RuleSourceError, match="JSON 键重复"):
        load_rule_target(source)


def test_missing_capability_module_and_evidence_keep_changes_as_candidates(config, rule_target):
    files = jsonio.read_json(rule_target.rules_lock)
    del files[MOD_JS]  # incomplete target rather than a missing file in an accepted lock
    metadata = jsonio.read_json(rule_target.metadata)
    metadata["consumers"]["room_vm"]["capabilities"].remove("corridor_pools_sr005_v1")
    metadata["consumers"]["solo_vm"]["verified_fields"].remove("relics.definitions#/relics/*/enabled")
    _write_lock(rule_target, files=files, metadata=metadata)
    target = load_rule_target(rule_target)
    matrix = {row["id"]: row for row in field_matrix(target)}
    assert matrix["pools.mod_weight#/"]["status"] == "candidate"
    assert MOD_JS in matrix["pools.mod_weight#/"]["consumers"]["node"]["reason"]
    assert matrix["encounters.theme#/themes/*/enabled"]["consumers"]["room_vm"]["status"] == "candidate"
    assert matrix["encounters.theme#/themes/*/enabled"]["consumers"]["node"]["status"] == "verified"
    assert matrix["relics.definitions#/relics/*/enabled"]["status"] == "candidate"
    assert matrix["relics.definitions#/relics/*/rarity"]["status"] == "verified"
    assert matrix["difficulty.endless#/endless"]["status"] == "unavailable"
    assert matrix["locales.native_keys#/zh"]["status"] == "verified"

    service = _service(config, rule_target)
    draft = service.workspace()
    effective = draft["data"]["effective_inputs"]
    effective["themes"]["themes"][0]["enabled"] = False
    effective["mod_weight"]["weights"]["demo"] = 2
    effective["relics_v6"]["relics"][0]["enabled"] = False
    weapon_id = str(service.master().weapons()[0]["id"])
    draft["policy"]["weapons"][weapon_id] = {"enabled": False}
    findings = {item["pointer"]: item for item in _findings(service.validation(draft), "B-014")}
    assert "room_vm" in findings["/data/effective_inputs/themes/themes/0/enabled"]["message"]
    assert "/data/effective_inputs/mod_weight/weights/demo" in findings
    assert "solo_vm" in findings["/data/effective_inputs/relics_v6/relics/0/enabled"]["message"]
    assert f"/policy/weapons/{weapon_id}" in findings
    assert not _findings(service.validation(draft), "B-013")


def test_verified_field_changes_and_unknown_data_are_distinguished(config, rule_target):
    service = _service(config, rule_target)
    edited = service.workspace()
    effective = edited["data"]["effective_inputs"]
    effective["effects_v6"]["entries"][1]["effects"][0]["base"] = "9007199254740995"
    assert not _findings(service.validation(edited), "B-014")
    projected = project_effective_inputs(edited, rule_target)
    assert jsonio.parse(projected[EFFECTS]) == effective["effects_v6"]
    assert projected[RELICS] == rule_target.resolve_input(RELICS).read_bytes()
    effective["relics_v6"]["relics"][0]["x/y~z"] = {"foo": "bar"}
    finding, = _findings(service.validation(edited), "B-014")
    assert finding["pointer"] == "/data/effective_inputs/relics_v6/relics/0/x~1y~0z/foo"
    assert jsonio.parse(project_effective_inputs(edited, rule_target)[RELICS]) == effective["relics_v6"]


def test_pins_cannot_be_imported_without_a_matching_rule_target(config, rule_target):
    legacy, _ = import_from_sources(config)
    draft = bind_rule_target(legacy, rule_target)
    assert "effective_inputs" not in legacy["data"]
    service = _service(config)
    assert _findings(validate(draft, service.master()), "B-013")[0]["related_ids"] == ["missing_target"]
    forged = copy.deepcopy(draft)
    forged["source"]["rule_target"]["profile"] = "different-profile"
    assert _findings(validate(forged, service.master(), rule_target=rule_target), "B-013")[0]["related_ids"] == ["stale_base"]


def test_node_reads_projected_bom_and_canonical_decimal_strings(config, rule_target, tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("readback fixture needs Node")
    draft = _service(config, rule_target).workspace()
    projected = project_effective_inputs(draft, rule_target)
    paths = []
    for key in (RELICS, EFFECTS):
        path = tmp_path / Path(key).name
        path.write_bytes(projected[key])
        paths.append(str(path))
    subprocess.run([node, "-e", """
        const assert = require('node:assert/strict');
        const fs = require('node:fs');
        const crypto = require('node:crypto');
        const [relics, effects, expected] = process.argv.slice(1);
        const raw = fs.readFileSync(relics);
        assert.equal(crypto.createHash('sha256').update(raw).digest('hex'), expected);
        assert.deepEqual(JSON.parse(raw.toString('utf8').replace(/^\uFEFF/, '')).relics[0].future, {z: 0, a: 1});
        const wide = JSON.parse(fs.readFileSync(effects, 'utf8')).entries[1].effects[0].base;
        assert.equal(typeof wide, 'string');
        assert.equal(BigInt(wide), 9007199254740993n);
    """, *paths, draft["source"]["rule_target"]["effective_data_sha256"]["relics_v6"]], check=True, timeout=10,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
