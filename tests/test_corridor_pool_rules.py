"""C07 revision, VFS, and product-engine regression fixtures."""
from dataclasses import replace
import gzip
import json
import os
from pathlib import Path
import struct

import pytest

from tests import corridor_fixtures
from wf.studio.corridor import jsonio, pool_rules
from wf.studio.corridor.layout import CorridorConfig, RuleTarget
from wf.studio.corridor.oracle import compare_case
from wf.studio.corridor.routes import CorridorService
from wf.studio.corridor.runner.inputs import InputError, LockedBundle, read_bundle
from wf.studio.corridor.runner.quickjs import QuickJs
from wf.studio.corridor.source_fields import CONSUMERS
from wf.studio.corridor.source_map import field_matrix, project_effective_inputs
from wf.studio.corridor.store import ConflictError, StoreError

MOD = {"schema_version": 1, "enabled": True, "tier4_factor": 0.13,
       "natural_share_cap": 1.0, "max_mod_per_offer": 1, "note": "preserve"}
MOD_BYTES = jsonio.canonical(MOD).encode("utf-8")
REQUEST = {"seed": 2654435761, "element_mode": "fixed", "seats": 1}


def pack(files):
    data = bytearray(b"WFVFS1\0\0" + struct.pack("<I", len(files)))
    for key, raw in files.items():
        name = key.encode("utf-8")
        data.extend(struct.pack("<I", len(name)) + name + struct.pack("<I", len(raw)) + raw)
    return gzip.compress(data, mtime=0)


@pytest.fixture
def pool_config(tmp_path):
    paths = corridor_fixtures.build(tmp_path / "legacy")
    return CorridorConfig(paths["data"], paths["proto"], tmp_path / "drafts")


def target_fixture(config, tmp, *, missing=None, unverified=None):
    role_paths = {
        "tier_table": "data/tier_table.json", "soul_catalog": "data/rules_v3_metadata.json",
        "pool_policy": "assets/rogue_pool_policy.json", "pool_overlay": "assets/rogue_pool_v3f.json",
        "mod_weight": pool_rules.MOD_CONFIG,
    }
    data = {
        "tier_table": (config.data_dir / "tier_table.json").read_bytes(),
        "soul_catalog": (config.data_dir / "rules_v3_metadata.json").read_bytes(),
        "pool_policy": b'{"schema_version":1,"policy":{}}',
        "pool_overlay": b'{"tier_overrides":{"characters":{}}}',
        "mod_weight": MOD_BYTES,
    }
    readers = [field["consumers"]["node"]["reader"] for field in field_matrix() if field["domain"] == "pools"]
    modules = {reader.split("::")[0] for reader in readers if reader}
    if missing == "module":
        modules.remove(pool_rules.MOD_MODULE)
    if missing == "config":
        del data["mod_weight"], role_paths["mod_weight"]
    files = {role_paths[role]: raw for role, raw in data.items()}
    files.update({name: b"'use strict';\n" for name in modules})
    root = tmp / "reviewed"
    for key, raw in files.items():
        path = root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    source = RuleTarget(tmp / "lock.json", tmp / "target.json", lambda key: root / key)
    lock = {key: jsonio.sha256(raw) for key, raw in files.items()}
    raw = json.dumps(lock, sort_keys=True, separators=(",", ":")).encode()
    source.rules_lock.write_bytes(raw)
    rules_id = jsonio.sha256(raw)
    verified = [row["id"] for row in field_matrix()
                if row["domain"] == "pools" and row["id"] != unverified]
    metadata = {"schema_version": 1, "rules_id": rules_id, "content_version": "sha256:" + "a" * 64,
                "profile": "trial_preview", "compiler_version": "fixture", "data_files": role_paths,
                "consumers": {name: {"package_id": name, "package_sha256": "b" * 64,
                                     "rules_id": rules_id, "flags": {}, "capabilities": [],
                                     "verified_fields": verified} for name in CONSUMERS}}
    jsonio.write_json(source.metadata, metadata)
    return source


class FixtureEngine:
    def run(self, bundle, case):
        return {"identity": bundle.identity, "steps": [
            {"op": step["op"], "pool_trace": [
                {"entry": entry, "stage": "result", "seed": case["seed"],
                 "input": jsonio.sha256(bundle.vfs_gzip)}
                for entry in pool_rules.ENTRIES]}
            for step in case["steps"]]}


def engine_config(seen, modify=lambda inputs: inputs):
    def bundle_for_inputs(*, lane, revision, rule_target, inputs):
        seen.append((lane, revision, inputs))
        return LockedBundle(lane, "c" * 64, rule_target["rules_id"],
                            {"profile": rule_target["profile"], "flags": {}},
                            b"", pack(modify(inputs)))

    engine = FixtureEngine()
    return pool_rules.PreviewEngines(engine, bundle_for_inputs, node_runner=engine.run)


def service(config, source, engines=None):
    svc = CorridorService(None, config, rule_target=source, pool_engines=engines)
    svc.import_source({}, {"revision": None})
    return svc


def apply(svc, *commands):
    return svc.commands({}, {"revision": svc.workspace()["revision"], "commands": list(commands)})


def test_target_policy_tier_and_mod_share_one_locked_revision(pool_config, tmp_path):
    source = target_fixture(pool_config, tmp_path)
    svc = service(pool_config, source)
    base = svc.workspace()
    character = next(row for row in svc.characters({})["items"] if row["in_pool"])
    weapon = next(row for row in svc.weapons({})["items"] if row["in_pool"])
    soul = next(row for row in svc.souls({})["items"] if row["in_pool"])
    cid, wid, sid = (row["id"] for row in (character, weapon, soul))
    response = apply(
        svc, {"op": "pool.policy", "kind": "characters", "ids": [cid], "tier": 4, "starter_eligible": False},
        {"op": "pool.policy", "kind": "weapons", "ids": [wid], "tier_override": 3, "min_act": 2},
        {"op": "pool.policy", "kind": "souls", "ids": [sid], "enabled": False},
        {"op": "pool.mod_weight", "patch": {"tier4_factor": 0, "max_mod_per_offer": 0}},
    )
    draft = svc.workspace()
    assert response["revision"] == base["revision"] + 1
    assert draft["policy"] == base["policy"]
    assert draft["data"]["pool_overlay"] == base["data"]["pool_overlay"]
    assert svc.character({}, cid)["item"]["effective_tier"] == 4
    assert not svc.character({}, cid)["item"]["starter_eligible"]
    assert svc.weapons({"tier": ["3"], "q": [wid]})["items"][0]["min_act"] == 2
    assert not svc.souls({"q": [sid]})["items"][0]["in_pool"]
    assert svc.pool_context({})["mod_weight"]["tier4_factor"] == 0
    projected = jsonio.parse(project_effective_inputs(draft, source)[pool_rules.MOD_CONFIG])
    assert projected == {**MOD, "tier4_factor": 0, "max_mod_per_offer": 0}
    assert source.resolve_input(pool_rules.MOD_CONFIG).read_bytes() == MOD_BYTES
    assert response["validation"]["blockers"] == 0


def test_enable_clears_older_v3f_disabled_override(pool_config, tmp_path):
    svc = service(pool_config, target_fixture(pool_config, tmp_path))
    draft = svc.workspace()
    item = next(row for row in svc.characters({})["items"] if row["in_pool"])
    cid = item["id"]
    overrides = draft["data"]["effective_inputs"]["pool_overlay"]["tier_overrides"]["characters"]
    overrides[cid] = {"tier": None, "element": item["element"], "from_tier": item["source_tier"],
                      "name": item["name"], "reason": "fixture"}
    svc.import_workspace({}, {"revision": draft["revision"], "workspace": draft})
    assert not svc.character({}, cid)["item"]["in_pool"]
    apply(svc, {"op": "pool.policy", "kind": "characters", "ids": [cid], "enabled": True})
    assert svc.character({}, cid)["item"]["in_pool"]


@pytest.mark.parametrize("missing", ["module", "config"])
def test_reject_missing_mod_before_running(pool_config, tmp_path, missing):
    seen = []
    svc = service(pool_config, target_fixture(pool_config, tmp_path, missing=missing), engine_config(seen))
    assert svc.pool_context({})["issue"]["code"] == "MOD_WEIGHT_UNAVAILABLE"
    body = {**REQUEST, "revision": svc.workspace()["revision"]}
    assert svc.pool_preview({}, body)["issue"]["code"] == "MOD_WEIGHT_UNAVAILABLE"
    assert not seen


def test_config_hash_drift_same_revision(pool_config, tmp_path):
    source = target_fixture(pool_config, tmp_path)
    svc = service(pool_config, source, engine_config([]))
    revision = svc.workspace()["revision"]
    path = source.resolve_input(pool_rules.MOD_CONFIG)
    path.write_bytes(path.read_bytes() + b" ")
    assert svc.pool_preview({}, {**REQUEST, "revision": revision})["issue"]["code"] == "hash_mismatch"


@pytest.mark.parametrize("edit", [
    {"tier4_factor": -0.1}, {"natural_share_cap": "0.5"}, {"max_mod_per_offer": True},
    {"max_mod_per_offer": 4}, {"enabled": 1}, {"schema_version": 2}, {"arbitrary": 0},
])
def test_reject_invalid_mod_edits_atomically(pool_config, tmp_path, edit):
    svc = service(pool_config, target_fixture(pool_config, tmp_path))
    base = svc.workspace()
    with pytest.raises(StoreError, match="INVALID"):
        apply(svc, {"op": "pool.mod_weight", "patch": edit})
    assert svc.workspace() == base


def test_unverified_pool_field_cannot_write(pool_config, tmp_path):
    source = target_fixture(pool_config, tmp_path, unverified="pools.weapon_policy#/policy/weapons/*/min_act")
    svc = service(pool_config, source)
    wid = next(row["id"] for row in svc.weapons({})["items"] if row["in_pool"])
    rev = svc.workspace()["revision"]
    with pytest.raises(StoreError, match="POOL_FIELD_UNVERIFIED"):
        apply(svc, {"op": "pool.policy", "kind": "weapons", "ids": [wid], "min_act": 2})
    assert svc.workspace()["revision"] == rev


@pytest.mark.parametrize("key", [pool_rules.MOD_CONFIG, "assets/rogue_pool_policy.json"])
def test_bundle_must_consume_projected_bytes(pool_config, tmp_path, key):
    source = target_fixture(pool_config, tmp_path)
    engines = engine_config([], lambda inputs: {**inputs, key: inputs[key] + b" "})
    svc = service(pool_config, source, engines)
    result = svc.pool_preview({}, {**REQUEST, "revision": svc.workspace()["revision"]})
    assert result["issue"]["code"] == "SHA256_MISMATCH"
    assert result["issue"]["path"].endswith(key)


def test_same_case_and_revision_for_baseline_and_draft(pool_config, tmp_path):
    source = target_fixture(pool_config, tmp_path)
    seen = []
    svc = service(pool_config, source, engine_config(seen))
    request = {**REQUEST, "seats": 3, "revision": svc.workspace()["revision"]}
    audit = svc.store.audit_tail()
    result = svc.pool_preview({}, request)
    assert result["baseline"] == result["draft"] and result["first_difference"] is None
    assert len(seen) == 1
    assert svc.store.audit_tail() == audit
    assert svc.workspace()["revision"] == request["revision"]
    apply(svc, {"op": "pool.mod_weight", "patch": {"tier4_factor": 0}})
    with pytest.raises(ConflictError):
        svc.pool_preview({}, request)
    request["revision"] = svc.workspace()["revision"]
    result = svc.pool_preview({}, request)
    assert all(row[0:2] == ("room", request["revision"]) for row in seen[1:])
    assert result["first_difference"]["path"].startswith("/entries/start/")
    assert all({row["seed"] for row in rows} == {REQUEST["seed"]}
               for rows in result["draft"]["entries"].values())


@pytest.fixture(scope="module")
def product():
    path = os.environ.get("WF_CORRIDOR_ORACLE_LOCK")
    if not path:
        pytest.skip("WF_CORRIDOR_ORACLE_LOCK must pin the candidate rules and PC QuickJS DLL")
    lock = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    return {lane: read_bundle(lane=lane, **lock[lane]) for lane in ("solo", "room")}, QuickJs(**lock["quickjs"])


@pytest.mark.parametrize(("seats", "mode"), [(1, "fixed"), (1, "all"), (2, "fixed"), (2, "all"),
                                             (3, "fixed"), (3, "all")])
def test_product_same_seed_four_entries(product, seats, mode):
    bundles, quickjs = product
    bundle = bundles["solo" if seats == 1 else "room"]
    case = pool_rules.preview_case(seed=REQUEST["seed"], element_mode=mode, seats=seats)
    report = compare_case(bundle, case, quickjs)
    assert report["matched"], {k: v for k, v in report.items() if k != "steps"}
    row = report["steps"][0]
    traces = row["pool_trace"]
    assert {t["entry"] for t in traces if t["stage"] == "result"} == set(pool_rules.ENTRIES)
    assert any(t["stage"] == "mod_weight" for t in traces)
    assert any(t["stage"] == "archetype_weight" for t in traces)
    assert any(t["stage"] == "soul_filter" for t in traces)
    refreshes = [t for t in traces if t["entry"] == "reroll" and t["stage"] == "result"]
    assert len(refreshes) == seats and all(t["error"] is None and t["cards"] for t in refreshes)
    if seats > 1:
        assert len({t["run_id"] for t in refreshes}) == seats
        assert len(row["c1"]) == row["value"]["final"]["rev"] + 1


def test_product_128_seed_weight_fixture_agrees_in_both_engines(product):
    bundles, quickjs = product
    original = bundles["solo"]
    fixture = Path(__file__).with_name("corridor_cases") / "pools" / "weights-probe.js"
    bundle = replace(original, source_gzip=gzip.compress(gzip.decompress(original.source_gzip) + fixture.read_bytes()))
    case = {"id": "pool-weights-fixture", "seed": 85000, "now_ms": 1764650000000,
            "steps": [{"op": "c07_sample"}]}
    result = compare_case(bundle, case, quickjs)
    assert result["matched"], result
    value = result["steps"][0]["value"]
    assert value["count"] == 128
    for row in value["entries"]:
        assert row["picks"][0] == row["raw"]
        assert all(id_ in ("skill", "pf") for ids in row["picks"] for id_ in ids)
        neutral, skill, pf = row["weights"]
        assert skill[0] > neutral[0] > pf[0]


def test_invalid_or_missing_vfs_members():
    bundle = LockedBundle("solo", "", "", {}, b"", pack({"other": b"ok"}))
    with pytest.raises(InputError, match="MOD_WEIGHT_UNAVAILABLE"):
        pool_rules._vfs_pool_hashes(bundle, [pool_rules.MOD_CONFIG])
    malformed = replace(bundle, vfs_gzip=gzip.compress(gzip.decompress(bundle.vfs_gzip)[:-1]))
    with pytest.raises(InputError, match="INVALID_POOL_VFS"):
        pool_rules._vfs_pool_hashes(malformed, [pool_rules.MOD_CONFIG])
