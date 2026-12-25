from copy import deepcopy
from dataclasses import replace
import gzip
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess

import pytest

from tests.test_corridor_source_map import _write_lock
from wf.studio.corridor import jsonio, release
from wf.studio.corridor.export_bundle import BundleProjection, _pack, canonical_bytes, vfs_entries
from wf.studio.corridor.export_projection import project
from wf.studio.corridor.layout import RuleTarget
from wf.studio.corridor.oracle import compare_case
from wf.studio.corridor.runner.inputs import LockedBundle, read_bundle
from wf.studio.corridor.runner.quickjs import QuickJs
from wf.studio.corridor.source_map import load_rule_target
from wf.studio.corridor.store import ConflictError

ACTIVE = "assets/rogue-content/active.json"
CONTENT = "assets/rogue-content/base"
MANIFEST = f"{CONTENT}/content_manifest.json"
RULES = f"{CONTENT}/rogue_corridor_v1.json"
LOCALES = f"{CONTENT}/data/locales_v3.json"
CLIENT = "corridor/AbyssI18nContentV3.json"
CERT = "config/rogue-coop/certificate.json"
THEMES = "out/lib/content-v3j/themes-sr005-v1.json"
SR005 = "out/lib/content-v3j/official-sr005.json"
WIDE = "90071992547409931234567"
REQUIRED = ("rogue_corridor_v1.json", "rogue_pool_v3f.json", "rogue_pool_policy.json",
            "data/relics.json", "data/events.json", "data/tier_table.json", "data/rules_v3_metadata.json",
            "data/new-mode/encounter_pool.json")


def validation(workspace, findings=()):
    return {"revision": workspace["revision"], "input_digest": jsonio.digest(workspace),
            "findings": list(findings), "blockers": len(findings)}


@pytest.fixture
def inputs(tmp_path):
    release_files = {name: b"{}\n" for name in REQUIRED}
    release_files.update({"rogue_corridor_v1.json": b'{"shop":{"refresh_price":"30"}}\n',
                          "data/locales_v3.json": b'{"zh":{},"en":{}}\n'})
    version = release.content_version(release_files)
    manifest = {"manifest_version": 1, "content_version": version, "counts": {"events": 0},
                "files": [{"name": name, "sha256": jsonio.sha256(raw), "size": len(raw)}
                          for name, raw in release_files.items()]}
    known = {f"{CONTENT}/{name}": raw for name, raw in release_files.items()}
    known.update({
        MANIFEST: canonical_bytes(manifest),
        ACTIVE: canonical_bytes({"content_dir": "base", "content_version": version}),
        THEMES: canonical_bytes({"themes": [{"theme_id": "demo", "enabled": True,
                                            "hosts": {"battle": [{"quest_id": 7, "source_quest_id": 8, "element": 1}]}}]}),
        SR005: canonical_bytes({"sources": {"8": {"native_quest_id": 7, "element": 1,
                                                  "native_manifest_hash": "sha256:" + "3" * 64}}}),
        CERT: b'{"hosts":{"7":{"source_quest_id":8}}}\n',
        "out/lib/rogue-corridor.js": b"'use strict';\n",
    })
    flags = {"ROGUE_CORRIDOR_CONTENT_ACTIVE": f"/wf/{ACTIVE}"}
    target = RuleTarget(tmp_path / "lock.json", tmp_path / "target.json", lambda key: tmp_path / "source" / key)
    for key, raw in known.items():
        path = target.resolve_input(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    _write_lock(target, files={name: jsonio.sha256(raw) for name, raw in known.items()}, metadata={
        "schema_version": 1, "content_version": version, "profile": "trial_preview", "compiler_version": "fixture",
        "data_files": {"content_manifest": MANIFEST, "rules": RULES, "locales": LOCALES, "themes": THEMES, "sr005": SR005},
        "consumers": {name: {"package_id": name, "package_sha256": "a" * 64, "flags": flags,
                              "capabilities": [], "verified_fields": []}
                      for name in ("node", "solo_vm", "room_vm", "client")},
    })
    base = load_rule_target(target)
    workspace = {"content_id": "abyss_corridor", "revision": 7,
                 "source": {"rule_target": base.pin}, "data": {"effective_inputs": deepcopy(base.data)}}
    archives = {lane: LockedBundle(lane, "a" * 64, base.pin["rules_id"],
                                   {"content_version": version, "profile": "trial_preview", "flags": flags},
                                   gzip.compress(b"'use strict';", mtime=0), _pack(known))
                for lane in ("solo", "room")}
    return target, workspace, archives, known


def edit(workspace):
    data = workspace["data"]["effective_inputs"]
    data["rules"]["shop"]["refresh_price"] = WIDE
    data["locales"] = {"zh": {"rogue.relic.demo.name": "\u4f8b"}, "en": {"rogue.relic.demo.name": "Demo"}}


def _project(inputs, **options):
    target, workspace, bundles, _ = inputs
    return project(workspace, target, revision=7, validation=validation(workspace), bundles=bundles, **options)


def test_same_revision_exports_identical_manifest_and_bytes(inputs, monkeypatch, tmp_path):
    target, workspace, bundles, known = inputs
    edit(workspace)
    monkeypatch.setattr("wf.studio.corridor.export_projection.local_output", lambda root: root)
    exports = [release.export_unity(workspace, target, revision=7, validation=validation(workspace),
                                   bundles=bundles, client_path=CLIENT, output_root=tmp_path / "artifacts") for _ in range(2)]
    assert exports[0]["status"] == exports[1]["status"] == "ready"
    assert exports[0]["manifestSha256"] == exports[1]["manifestSha256"]
    output = [Path(row["output"]) for row in exports]
    normalized = []
    for root in output:
        normalized.append({path.relative_to(root).as_posix(): path.read_bytes()
                           for path in root.rglob("*") if path.is_file() and path.name != "export.json"})
    assert normalized[0] == normalized[1]
    manifest = jsonio.parse(normalized[0]["corridor-manifest.json"])
    assert set(manifest["embedded"]) == {"room", "solo"}
    assert manifest["rulesId"] != manifest["candidateRulesId"]
    candidate_lock = normalized[0][manifest["candidateLock"]]
    assert jsonio.sha256(candidate_lock) == manifest["candidateRulesId"]
    assert jsonio.parse(candidate_lock)[RULES] == jsonio.sha256(normalized[0][f"server/{RULES}"])
    assert manifest["baseContentVersion"] != manifest["contentVersion"]
    assert manifest["certificate"]["status"] == "unaffected"
    assert manifest["basePackages"]["solo_vm"] == bundles["solo"].manifest_sha256
    server = next(row for row in manifest["files"] if row["source"] == f"server/{RULES}")
    assert server["change"] == "replace" and server["beforeSha256"] == jsonio.sha256(known[RULES])
    assert server["sha256"] == jsonio.sha256(normalized[0][server["source"]])
    client = next(row for row in manifest["files"] if row["logicalPath"] == CLIENT)
    assert client["change"] == "add" and client["destination"] == "full"
    assert jsonio.parse(normalized[0][client["source"]]) == {"relic.demo.name": ["\u4f8b", "Demo"]}
    changes = next(row["changes"] for row in manifest["changes"] if row["role"] == "rules")
    assert changes == [{"path": "/shop/refresh_price", "op": "replace", "before": "30", "after": WIDE}]
    assert not list(tmp_path.rglob("*.bak")) and not list(tmp_path.rglob("*.zip"))


@pytest.mark.parametrize("failure", ["source", "validation", "certificate", "bundle", "bundle_preimage", "unmodified_member", "locale"])
def test_blocked_exports_keep_diagnostics(inputs, failure):
    target, workspace, bundles, known = inputs
    edit(workspace)
    report = validation(workspace)
    if failure == "source":
        target.resolve_input(RULES).write_bytes(b"{}")
    elif failure == "validation":
        report = validation(workspace, [{"code": "B-014", "pointer": "/data/effective_inputs/rules", "severity": "block"}])
    elif failure == "certificate":
        workspace["data"]["effective_inputs"]["themes"]["themes"][0]["map_bg"] = ["map/demo.png"]
        report = validation(workspace)
    elif failure == "bundle":
        bundles["room"] = replace(bundles["room"], rules_id="f" * 64)
    elif failure == "bundle_preimage":
        bundles["room"] = replace(bundles["room"], vfs_gzip=_pack(known | {RULES: b"{}"}))
    elif failure == "unmodified_member":
        key = f"{CONTENT}/data/events.json"
        bundles["room"] = replace(bundles["room"], vfs_gzip=_pack(known | {key: b"[]"}))
    elif failure == "locale":
        workspace["data"]["effective_inputs"]["locales"]["en"]["rogue.relic.demo.name"] = "Demo {0}"
        report = validation(workspace)
    result = project(workspace, target, revision=7, validation=report, bundles=bundles,
                     client_path=CLIENT, certificate_key=CERT)
    assert result.manifest["status"] == "blocked"
    assert all(path.startswith("diagnostics/") for path in result.files)
    expected = {"source": "hash_mismatch", "validation": "B-014", "certificate": "CERTIFICATE_READBACK_REQUIRED",
                "bundle": "BUNDLE_IDENTITY_MISMATCH", "bundle_preimage": "VFS_PREIMAGE_MISMATCH",
                "unmodified_member": "VFS_PREIMAGE_MISMATCH", "locale": "LOCALE_PLACEHOLDERS"}
    assert expected[failure] in {row["code"] for row in result.manifest["blockers"]}
    if failure == "certificate":
        certificate = result.manifest["certificate"]
        assert certificate["hosts"] == [{"quest_id": 7, "source_quest_id": 8, "native_manifest_hash": "sha256:" + "3" * 64}]
        assert certificate["base"]["sha256"] == jsonio.sha256(known[CERT])
        assert any(row["flags"] == ["certificate"] for row in result.manifest["files"])


def test_temporary_c04_changes_have_a_diagnostic_until_projected(inputs):
    _, workspace, _, _ = inputs
    workspace["data"]["sr005"] = {"catalog": {"sources": {}}, "themes": {"themes": []}}
    result = _project(inputs)
    assert result.manifest["status"] == "blocked"
    assert result.manifest["blockers"] == [{"code": "LEGACY_ENCOUNTER_NOT_PROJECTED", "pointer": "/data/sr005"}]


def test_c03_legacy_locale_preimage_mismatch_keeps_candidate_in_diagnostics(inputs):
    _, workspace, _, _ = inputs
    key = "rogue.relic.demo.name"
    base = deepcopy(workspace)
    base["data"]["locales"] = {"zh": {key: "Old zh"}, "en": {key: "Old en"}}
    workspace["data"]["locales"] = {"zh": {key: "New zh"}, "en": {key: "New en"}}
    result = _project(inputs, client_path=CLIENT, base_workspace=base)
    assert result.manifest["status"] == "blocked"
    assert "LOCALE_PREIMAGE_MISMATCH" in {item["code"] for item in result.manifest["blockers"]}
    assert jsonio.parse(result.files[f"diagnostics/full/client/{CLIENT}"]) == {"relic.demo.name": ["New zh", "New en"]}
    assert workspace["data"]["effective_inputs"]["locales"] == {"zh": {}, "en": {}}


def test_unchecked_story_placeholder_mismatch_is_blocked(inputs):
    target, workspace, bundles, known = inputs
    role = "story_extension"
    key = "out/lib/content-v3j/stories-v3m.zh-en.json"
    raw = b"{}"
    target.resolve_input(key).parent.mkdir(parents=True, exist_ok=True)
    target.resolve_input(key).write_bytes(raw)
    metadata = jsonio.read_json(target.metadata)
    metadata["data_files"][role] = key
    _write_lock(target, files=jsonio.read_json(target.rules_lock) | {key: jsonio.sha256(raw)}, metadata=metadata)
    loaded = load_rule_target(target)
    workspace["source"]["rule_target"] = loaded.pin
    data = workspace["data"]["effective_inputs"]
    data[role] = {"demo": {"title": {"zh": "Test {0}", "en": "Test"}, "body": {"zh": "Body", "en": "Body"}}}
    for lane, bundle in bundles.items():
        bundles[lane] = replace(bundle, rules_id=loaded.pin["rules_id"], vfs_gzip=_pack(known | {key: raw}))
    outcome = _project(inputs)
    assert outcome.manifest["status"] == "blocked"
    assert any(row["code"] == "LOCALE_PLACEHOLDERS" and row["key"] == "demo.title"
               for row in outcome.manifest["blockers"])
    assert jsonio.parse(outcome.files[f"diagnostics/server/{key}"]) == data[role]


def test_revision_and_validation_binding(inputs):
    target, workspace, bundles, _ = inputs
    report = validation(workspace)
    edit(workspace)
    with pytest.raises(ConflictError):
        project(workspace, target, revision=6, validation=report)
    blocked = project(workspace, target, revision=7, validation=report, bundles=bundles, client_path=CLIENT)
    assert any(row["code"] == "STALE_VALIDATION" for row in blocked.manifest["blockers"])


def test_alias_overlay_keeps_unchanged_member_bytes(inputs):
    target, workspace, bundles, known = inputs
    edit(workspace)
    archive = dict(known)
    name = "out/lib/unchanged-alias.json"
    archive["__wf_aliases.json"] = canonical_bytes({name: RULES})
    original = replace(bundles["solo"], vfs_gzip=_pack(archive))
    loaded = load_rule_target(target)
    candidate = BundleProjection({"solo": original}, loaded.files).bundle_for_inputs(
        lane="solo", revision=7, rule_target=loaded.pin,
        inputs={loaded.pin["data_files"][role]: raw for role, raw in loaded.raw_data.items()} |
               {RULES: canonical_bytes({"shop": {"refresh_price": WIDE}})})
    output = vfs_entries(candidate)
    assert output[name] == known[RULES]
    assert jsonio.parse(output[RULES])["shop"]["refresh_price"] == WIDE
    assert candidate.source_gzip == original.source_gzip


def _node(*args):
    if not shutil.which("node"):
        pytest.skip("Node is required for the runtime readback")
    return json.loads(subprocess.check_output(
        ["node", *map(str, args)], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=45,
    ))


def test_node_server_loader_consumes_exported_delta(inputs, tmp_path):
    module = os.getenv("WF_CORRIDOR_EXPORT_NODE_LOADER")
    if not module:
        pytest.skip("Specify the real integrated rogue-content-v3g.js loader")
    _, workspace, _, known = inputs
    edit(workspace)
    result = _project(inputs, client_path=CLIENT)
    root = tmp_path / "loader"
    for member, old in known.items():
        if member.startswith(f"{CONTENT}/"):
            destination = root / member.removeprefix(f"{CONTENT}/")
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(result.files.get(f"server/{member}", old))
    value = _node("-e", """
        const {loadRelease} = require(process.argv[1]);
        const loaded = loadRelease('', {contentDir: process.argv[2], env: {}});
        console.log(JSON.stringify({version: loaded.content_version, price: loaded.config.shop.refresh_price,
          title: loaded.read('data/locales_v3.json').en['rogue.relic.demo.name']}));
    """, module, root)
    assert value == {"version": result.manifest["contentVersion"], "price": WIDE, "title": "Demo"}


@pytest.mark.parametrize("lane", ["solo", "room"])
def test_real_quickjs_reads_rehashed_release(lane):
    path = os.getenv("WF_CORRIDOR_ORACLE_LOCK")
    if not path:
        pytest.skip("Specify the C02 candidate and QuickJS DLL lock")
    config = jsonio.read_json(Path(path))
    bundle = read_bundle(lane=lane, **config[lane])
    known = vfs_entries(bundle)
    active = bundle.identity["flags"]["ROGUE_CORRIDOR_CONTENT_ACTIVE"].removeprefix("/wf/")
    content = PurePosixPath(active).parent / jsonio.parse(known[active])["content_dir"]
    manifest, rules = [(content / filename).as_posix() for filename in ("content_manifest.json", "rogue_corridor_v1.json")]
    paths = {"content_manifest": manifest, "rules": rules}
    lock = {key: jsonio.sha256(raw) for key, raw in known.items()}
    pin = {"rules_id": bundle.rules_id, "content_version": bundle.identity["content_version"],
           "profile": bundle.identity["profile"], "consumers": {f"{lane}_vm": {
               "package_sha256": bundle.manifest_sha256, "flags": bundle.identity["flags"]}},
           "data_files": paths, "effective_data_sha256": {role: lock[key] for role, key in paths.items()},
           "source_js_sha256": {}}
    # Use a document field the real content loader preserves without changing gameplay.
    edited = jsonio.parse(known[rules])
    edited["c12_probe"] = WIDE
    bundle, changed = BundleProjection({lane: bundle}, lock).project(
        lane, pin, {manifest: known[manifest], rules: canonical_bytes(edited)})
    assert set(changed) == {active, manifest, rules}
    assert bundle.identity["content_version"] != pin["content_version"]
    base = gzip.decompress(bundle.source_gzip)
    op = "room_c12_probe" if lane == "room" else "c12_probe"
    witness = b"""
        const c12Original = globalThis.__wf_dispatch;
        globalThis.__wf_dispatch = (op, raw) => {
          if (op !== 'c12_probe' && op !== 'room_c12_probe') return c12Original(op, raw);
          const {makeRequire, processShim} = globalThis.__wf_internal;
          const loader = makeRequire('/wf/out/lib')('./rogue-content-v3g');
          const release = loader.loadRelease('/wf/assets', {env: processShim.env});
          return JSON.stringify({version: release.content_version, value: release.config.c12_probe});
        };
    """
    witnessed = replace(bundle, source_gzip=gzip.compress(base + b"\n" + witness, mtime=0))
    quickjs = QuickJs(**config["quickjs"])
    result = compare_case(witnessed, {"id": "export-actual-readback", "seed": 7, "now_ms": 1764650000000,
                                      "steps": [{"op": op}]}, quickjs)
    assert result["matched"], result
    assert result["steps"][0]["value"] == {"version": bundle.identity["content_version"], "value": WIDE}
