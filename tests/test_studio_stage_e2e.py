"""Offline S11 acceptance against a pinned local Unity base and a prebuilt P3 tool."""
from functools import partial
from importlib.util import module_from_spec, spec_from_file_location
import json
import math
import os
from pathlib import Path
import subprocess
import struct
from types import SimpleNamespace

import pytest
import wf_quest_lib as codec

from test_studio_boss_checks import fixture_editor
from test_studio_stage_activity import MIRROR as ADVENT_MIRROR, QUEST as ADVENT_QUEST, SPEC as ADVENT_SPEC
from test_studio_stage_draft import CREATE, app, files, send
from test_studio_stage_devrun import NATIVE_DSL, post, rig
from test_studio_stage_encounter import INITIAL, base
from wf.boss import schema
from wf.studio.boss_dispatch import replay_stage
from wf.deliver.changeset import sha256
from wf.studio import devrun_export
from wf.studio.devrun import DevRunConfig, compile_dev_draft, materialize_dev_data
from wf.studio.devrun_base import open_unity_base
from wf.studio.devrun_candidate import manifest_hash
from wf.studio.drafts import DraftStore, new_change_id, now
from wf.studio.server import StudioApp

SAMPLES = json.loads((Path(__file__).parent / "fixtures/stage-editor/s11.json").read_text(encoding="utf-8"))


@pytest.fixture
def offline(tmp_path, monkeypatch):
    env = ("WF_STAGE_E2E_WFCHECK", "WF_STAGE_E2E_REPO", "WF_STAGE_E2E_STORE", "WF_STAGE_E2E_SERVER")
    if missing := [key for key in env if not os.environ.get(key)]:
        pytest.skip("configure read-only S11 inputs: " + ", ".join(missing))
    tool, repo, store, server = (Path(os.environ[key]).resolve(strict=True) for key in env)
    cfg = DevRunConfig(wfcheck=tool, repo=repo, unity_tree=repo / "UnityProject-ws0",
                       store_dir=store, dev_root=tmp_path / "runtime", dev_data_root=tmp_path / "data")
    spec = spec_from_file_location("s11_wfcheck", tool)
    driver = module_from_spec(spec)
    spec.loader.exec_module(driver)
    dll = driver.OBJ_DIR / "runner/WfCheck.dll"
    runtime = dll.with_suffix(".runtimeconfig.json")
    assert dll.is_file() and runtime.is_file(), "S11 requires the existing P3 runner"
    # The driver normally rewrites its shared cache even on a hit. Use its real
    # validate/simulate CLI and asset arguments with the already built runner.
    driver.ensure_built = lambda *_args, **_kwargs: (dll, runtime, [], 0)
    driver.subprocess = SimpleNamespace(run=partial(subprocess.run, creationflags=(
        getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))))
    monkeypatch.setattr(devrun_export, "EXPORT_ROOT", tmp_path / "exports")
    monkeypatch.setattr(devrun_export, "local_output", lambda path: path)
    return cfg, server, driver


def _create_compatible_advent(app, base, quest_id):
    # The existing-activity prefix and the formal allocator can conflict (S08).
    # Seed the already-supported legacy draft format for this offline sample.
    store = app.boss.store
    key = f"stage:{quest_id}"
    requests = [{**CREATE, "questId": quest_id}]
    state, _, _, _ = replay_stage(base, key, requests, server_dir=app.server_dir,
                                   reserved=store.stage_reservations(key))
    store.put_change(key, "boss_stage_" + quest_id, state.version, {
        "id": new_change_id(), "kind": "boss", "title": "S11 Advent", "createdAt": now(),
        "target": {"quest": key}, "params": {"requests": requests, "inputs": state.snapshot()},
        "files": [], "pending": [], "checks": [],
    })
    return key


def _save_and_reopen(source, base, drafts, server, kind, sample):
    app = StudioApp(source, drafts=DraftStore(drafts), server_dir=server)
    if kind == "practice":
        subject = send(app, "POST", "/drafts", CREATE)["questId"]
    else:
        subject = _create_compatible_advent(app, base, sample["questId"])
    url = "/drafts/" + subject
    for revision, operation, spec in (
        (1, "encounter", sample["encounter"]),
        (2, "practice" if kind == "practice" else "activity", sample["entry"]),
    ):
        send(app, "POST", url, {"operation": f"stage_{operation}", "expectedRevision": revision, "spec": spec})
    saved = send(app, "POST", url + "/save", {"expectedRevision": 3})
    assert saved["status"]["state"] == "saved"
    reopened = StudioApp(source, drafts=DraftStore(drafts), server_dir=server)
    readback = send(reopened, "GET", "/" + subject)
    assert readback["changeset"]["savedRevision"] == readback["changeset"]["revision"] == 3
    assert not [check for check in readback["checks"] if check["blocking"]]
    return reopened, subject


def _run(cfg, driver, root, name, operation, *args):
    output = root / f"{name}.json"
    status = driver.main(["--repo", str(cfg.repo), "--unity-tree", str(cfg.unity_tree),
                          "--store-dir", str(cfg.store_dir), operation, *map(str, args), "--out", str(output)])
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert status == 0 and payload["ok"], payload
    return payload


def _spec(root, name, category, quest_id):
    path = root / f"{name}.spec.json"
    path.write_text(json.dumps({"quest_category": category, "quest_id": quest_id,
                               "party": SAMPLES["party"], "time_limit_sec": 120, "auto": True}),
                    encoding="utf-8")
    return path


def _phase_evidence(base, sample, root):
    # GeneralBossOrFunnel clamps HP at floor(max HP * threshold) until the
    # subroutine advances. Trace HP is stored in Decimal100 units.
    level = sample["encounter"]["level"]
    bands = base.tables.read(schema.GENERAL_BOSS).rows[sample["phaseBoss"]]
    band = min(int(key) for key in bands if int(key) >= level)
    boss = schema.parse_rows(bands[str(band)])[0]
    assert schema.present(boss[45]) and boss[48] in {"1", "2"}
    threshold = float(boss[47])
    evidence = {}
    for seed in SAMPLES["seeds"]:
        trace = root / "traces" / f"{seed}.wf-battle-logic-v1.jsonl"
        rows = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
        transitions = [line["frame"] for line in rows if "ZoneFinish" in line["events"]]
        assert len(transitions) == 1
        wave = [(line["frame"], struct.unpack(">d", bytes.fromhex(line["enemyHp"]))[0])
                for line in rows if line["zone"] == 1 and line["enemyCount"] == 1]
        assert wave and max(line["enemyCount"] for line in rows if line["zone"] == 1) == 1
        maximum = max(hp for _, hp in wave)
        lower_limit = math.floor(maximum / 100 * threshold) * 100
        clamped = next((frame for frame, hp in wave if hp == lower_limit), None)
        if clamped is not None:
            advanced = next((frame for frame, hp in wave if frame > clamped and 0 < hp < lower_limit), None)
            if advanced is not None:
                evidence[seed] = {"zoneFinish": transitions[0], "phaseClamp": clamped,
                                  "belowClamp": advanced, "lowerLimit": lower_limit}
    assert evidence, "no seed showed both the GeneralBoss clamp and continued damage in wave 1"
    (root / "phase-evidence.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


@pytest.mark.parametrize("kind", ["practice", "advent"])
def test_saved_stage_real_wfcheck_and_export(offline, tmp_path, kind):
    cfg, server, driver = offline
    sample = SAMPLES[kind]
    source = fixture_editor(tmp_path).source
    with open_unity_base(cfg, version=source.version) as base:
        source.stage_base = base
        app, subject = _save_and_reopen(source, base, tmp_path / "drafts", server, kind, sample)
        draft = compile_dev_draft(app, "boss", subject, config=cfg)
        materialized = materialize_dev_data(app, "boss", subject, config=cfg, dev_data_root=cfg.dev_data_root,
                                            revision=draft.revision, draft_hash=draft.draft_hash)
        assert draft.entry["category"] == sample["category"]
        quest_id = draft.entry["questId"]
        assert schema.get_leaf(base.tables.read(draft.entry["logical"]).rows, draft.entry["path"]) is None
        assert materialized.draft_hash == draft.draft_hash
        assert draft.server_inputs
        server_inputs = {name: sha256((server / name).read_bytes())
                         if (server / name).is_file() else None for name in draft.server_inputs}
        assert server_inputs == draft.server_inputs
        validated = _run(cfg, driver, tmp_path, "validate", "validate", "--dev-data-dir",
                         materialized.dev_data_dir)
        assert validated["issues"] == []
        sim = _run(cfg, driver, tmp_path, "simulate", "simulate", "--spec",
                   _spec(tmp_path, kind, sample["category"], quest_id),
                   "--dev-data-dir", materialized.dev_data_dir, "--trace-out", tmp_path / "traces",
                   "--seed-list", ",".join(SAMPLES["seeds"]), "--seeds", 3)
        assert (sim["questCategory"], sim["questId"]) == (sample["category"], quest_id)
        assert [run["seed"] for run in sim["runs"]] == SAMPLES["seeds"]
        app.devrun.service.config = lambda: cfg
        exported = post(SimpleNamespace(app=app), "export", {
            "kind": "boss", "id": subject, "revision": draft.revision, "draftHash": draft.draft_hash,
        })
        assert manifest_hash(exported["candidate"]) == draft.draft_hash


        root = Path(exported["output"])
        files = {member["logicalPath"]: member for member in exported["files"]}
        for item in files.values():
            assert sha256((root / item["source"]).read_bytes()) == item["sha256"]
        logical = draft.entry["logical"]
        entry_file = files[logical]
        assert entry_file["destination"] == "overlay" and "battle" in entry_file["flags"]
        before = codec.parse_node(base.read(logical))
        after = codec.parse_node((root / entry_file["source"]).read_bytes())
        assert schema.get_leaf(after, draft.entry["path"]) is not None
        assert all(schema.get_leaf(after, path) == value for path, value in schema.iter_leaves(before))

        tsv = {row.split("\t")[2] for row in
               (root / "entries/entries.tsv").read_text(encoding="utf-8").splitlines() if not row.startswith("#")}
        assert logical in tsv
        new_paths = [path for path, item in files.items() if item["destination"] == "full" and not item["base"]]
        assert any(path.endswith(".amf3.deflate") for path in new_paths)
        assert not (set(new_paths) & tsv)
        mirror = "assets/" + logical.rsplit("/", 1)[-1].replace(".orderedmap", ".json")
        assert files[mirror]["destination"] == "server" and "battle" in files[mirror]["flags"]
        diff = json.loads((root / "server-diff.json").read_text(encoding="utf-8"))
        change = next(item for item in diff["files"] if item["target"] == mirror)
        assert change["before_sha256"] == server_inputs[mirror]
        assert f"/{quest_id}" in change["added"] and not change["removed"] and not change["replaced"]
        original_doc = json.loads((server / mirror).read_text(encoding="utf-8-sig"))
        edited_doc = json.loads((root / files[mirror]["source"]).read_text(encoding="utf-8"))
        assert {key: value for key, value in edited_doc.items() if key != str(quest_id)} == original_doc
        assert "rankPointReward" in edited_doc[str(quest_id)]
        assert all((sha256((server / name).read_bytes()) if (server / name).is_file() else None) == digest
                   for name, digest in server_inputs.items())
        assert not cfg.dev_root.exists()

        if kind == "practice":
            _phase_evidence(base, sample, tmp_path)
            old = _run(cfg, driver, tmp_path, "old-practice", "simulate", "--spec",
                       _spec(tmp_path, "old", 15, 1),
                       "--dev-data-dir", materialized.dev_data_dir, "--baseline-dir", "default",
                       "--seed-list", ",".join(SAMPLES["seeds"]), "--seeds", 3)
            assert [run["seed"] for run in old["baseline_runs"]] == SAMPLES["seeds"]
            assert [run["seed"] for run in old["runs"]] == SAMPLES["seeds"]
            metrics = ("outcome", "frames", "clearTime", "totalDamage", "damageTaken")
            assert [tuple(run[key] for key in metrics) for run in old["runs"]] == [
                tuple(run[key] for key in metrics) for run in old["baseline_runs"]]

@pytest.mark.parametrize("failure", ["position", "dsl", "mirror"])
def test_stage_rejection_locates_failure_and_keeps_draft(rig, failure):
    studio = rig.app
    if failure == "mirror":
        (studio.server_dir / ADVENT_MIRROR).unlink()
        subject = _create_compatible_advent(studio, studio.source.stage_base, ADVENT_QUEST)
    else:
        request = send(studio, "POST", "/drafts", CREATE)
        subject = request["questId"]
    url = "/drafts/" + subject
    send(studio, "POST", url, {"operation": "stage_encounter", "expectedRevision": 1,
                              "spec": {**INITIAL, "cooperative": False}})
    save = send(studio, "POST", url + "/save", {"expectedRevision": 2})
    assert save["status"]["state"] == "saved"
    before = files(studio.boss.store.root)
    if failure == "position":
        op = "encounter"
        spec = {"slots": [{"wave": "0", "mode": "single", "slot": 1, "position": "s11-missing"}]}
        expected = request["allocation"]["terrain"], "missing CUSTOM_POSITION", "s11-missing"
    elif failure == "dsl":
        studio.source.stage_base.files.pop(NATIVE_DSL)
        op = "phases"
        spec = {"kind": "standard", "sourceEnemyCode": "standard", "level": 20}
        expected = schema.STANDARD_BOSS, "missing EnemyDsl", NATIVE_DSL
    else:
        op, spec = "activity", ADVENT_SPEC
        expected = ADVENT_MIRROR, "缺少活动单人来源任务的服务端映射", "900001"
    result = send(studio, "POST", url,
                  {"operation": "stage_" + op, "expectedRevision": 2, "spec": spec},
                  {"preview": ["true"]}, status=400)
    assert "checks" in result, result
    errors = [item for item in result["checks"] if item["blocking"] and item.get("logical")]
    assert len(errors) == 1, result
    check, = errors
    assert check["logical"] == expected[0], check
    assert check["path"], check
    if failure == "mirror":
        assert check["path"] == ["900", "6"]
    assert all(fragment in check["message"] for fragment in expected[1:]), check
    assert files(studio.boss.store.root) == before
