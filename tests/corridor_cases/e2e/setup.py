"""Assemble one synthetic source lock used by all C14 cases."""
import gzip
from pathlib import Path

import pytest

from tests.test_corridor_difficulty import difficulty_target
from tests.test_corridor_event_content import selected_rule_target
from tests.test_corridor_export import ACTIVE, CERT, CLIENT, CONTENT, LOCALES, MANIFEST, RULES, inputs as export_inputs
from tests.test_corridor_pool_rules import MOD_BYTES, target_fixture
from tests.test_corridor_shop_rules import target_for
from tests.test_corridor_source_map import _write_lock, config, rule_target
from tests.test_corridor_sr006 import draft as sr006_draft
from wf.studio import devrun_export
from wf.studio.corridor import jsonio, release
from wf.studio.corridor.export_bundle import BundleProjection, _pack, canonical_bytes
from wf.studio.corridor.runner.inputs import LockedBundle
from wf.studio.corridor.routes import CorridorService
from wf.studio.corridor.simulation import Simulation
from wf.studio.corridor.source_map import load_rule_target
from wf.studio.corridor.workflow_inputs import WorkflowInputs


def _overlay(files, meta, target):
    for key in jsonio.read_json(target.rules_lock):
        files[key] = target.resolve_input(key).read_bytes()
    other = jsonio.read_json(target.metadata)
    meta["data_files"].update(other["data_files"])
    for name, lane in meta["consumers"].items():
        reader = other["consumers"][name]
        for group in ("capabilities", "verified_fields"):
            lane[group] = sorted(set(lane[group] + reader[group]))
        lane["flags"].update(reader["flags"])


@pytest.fixture
def editor_inputs(config, selected_rule_target, difficulty_target, sr006_draft, tmp_path, monkeypatch):
    source = tmp_path / "export-source"
    source.mkdir()
    target, _, _, files = export_inputs.__wrapped__(source)
    meta = jsonio.read_json(target.metadata)
    original_roles = meta["data_files"].copy()
    themes = files[original_roles["themes"]]
    sources = files[original_roles["sr005"]]
    for dependency in (target_fixture(config, tmp_path / "pool"),
                       target_for(tmp_path / "shop", config), selected_rule_target):
        _overlay(files, meta, dependency)
    assert difficulty_target == selected_rule_target
    roles = meta["data_files"]
    roles.update({role: original_roles[role] for role in ("rules", "locales", "content_manifest")})
    files[RULES] = canonical_bytes(jsonio.read_json(config.proto_server / "src/rogue_corridor_v1.json"))
    locale = {"zh": {"rogue.relic.r001.name": "原始遗物"}, "en": {"rogue.relic.r001.name": "Original relic"}}
    files[LOCALES] = canonical_bytes(locale)
    files[roles["mod_weight"]] = MOD_BYTES
    for role, value in sr006_draft["data"]["effective_inputs"].items():
        if role != "locales":
            files[roles[role]] = canonical_bytes(value)
    files[roles["themes"]] = themes
    files[roles["sr005"]] = sources
    # Match the loaded content manifest to the actual byte lock.
    manifest = jsonio.parse(files[MANIFEST])
    members = {row["name"]: files[f"{CONTENT}/{row['name']}"] for row in manifest["files"]}
    version = release.content_version(members)
    manifest["content_version"] = version
    manifest["files"] = [{"name": name, "sha256": jsonio.sha256(raw), "size": len(raw)}
                         for name, raw in members.items()]
    files[MANIFEST] = canonical_bytes(manifest)
    files[ACTIVE] = canonical_bytes({"content_dir": "base", "content_version": version})
    meta["content_version"] = version
    for consumer in meta["consumers"].values():
        consumer["flags"]["events_v2"] = True
    for key, raw in files.items():
        path = target.resolve_input(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    _write_lock(target, files={key: jsonio.sha256(raw) for key, raw in files.items()}, metadata=meta)
    pin = load_rule_target(target).pin
    script = gzip.compress(Path(__file__).with_name("runtime.js").read_bytes(), mtime=0)
    bundles = {}
    for lane in ("solo", "room"):
        consumer = pin["consumers"][f"{lane}_vm"]
        flags = consumer["flags"]
        bundles[lane] = LockedBundle(lane, consumer["package_sha256"], pin["rules_id"],
                                    {"content_version": version, "profile": pin["profile"], "flags": flags},
                                    script, _pack(files))
    projection = BundleProjection(bundles, jsonio.read_json(target.rules_lock))

    def project(*, lane, revision, rule_target, inputs):
        return projection.project(lane, rule_target, inputs)

    def bundle(**kwargs):
        return project(**kwargs)[0]

    workflow = WorkflowInputs(target, bundles, None, Simulation(target, bundle, draft_projection=project),
                              {"client_path": CLIENT, "certificate_key": CERT})
    monkeypatch.setattr(devrun_export, "EXPORT_ROOT", tmp_path / "exports")
    monkeypatch.setattr("wf.studio.corridor.export_projection.local_output", lambda path: path)
    monkeypatch.setattr(devrun_export, "local_output", lambda path: path)
    return CorridorService(None, config, workflow_inputs=workflow), files
