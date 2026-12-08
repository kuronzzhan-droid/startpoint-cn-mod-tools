"""Tests for Unity DevRun fast path, wfcheck validate/simulate, gated Player jobs, and doctor Unity mode."""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from wf.studio import devrun, doctor
from wf.studio.devrun import DevRunConfig, DevRunService, UnityGateAdapter, materialize_dev_data
from wf.studio.drafts import DraftStore
from wf.studio.server import StudioApp


def _minimal_app(tmp_path, *, compiled_members_fn=None):
    """Lightweight StudioApp stub with isolated DraftStore and optional fake compile_draft."""
    source = SimpleNamespace(
        version="1.4.254",
        table=lambda name: {} if name != "character" else {"111003": [["alk", "阿尔克"]]},
        raw=lambda logical: b"baseline-bytes",
        describe=lambda: {"version": "1.4.254"},
    )
    app = StudioApp(source, drafts=DraftStore(tmp_path / "drafts"))
    app._characters = [
        {"id": "111001", "code": "c1", "name": "角色A", "title": "", "rarity": 5, "elementId": "0", "element": "火", "type": "", "origin": "official"},
        {"id": "111002", "code": "c2", "name": "角色B", "title": "", "rarity": 5, "elementId": "0", "element": "火", "type": "", "origin": "official"},
        {"id": "111003", "code": "alk", "name": "阿尔克", "title": "", "rarity": 5, "elementId": "0", "element": "火", "type": "", "origin": "official"},
        {"id": "111004", "code": "c4", "name": "角色D", "title": "", "rarity": 5, "elementId": "0", "element": "火", "type": "", "origin": "official"},
        {"id": "111005", "code": "c5", "name": "角色E", "title": "", "rarity": 5, "elementId": "0", "element": "火", "type": "", "origin": "official"},
        {"id": "111006", "code": "c6", "name": "角色F", "title": "", "rarity": 5, "elementId": "0", "element": "火", "type": "", "origin": "official"},
    ]
    return app


def _write_dummy_draft(store: DraftStore, cid: str, revision: int = 1):
    d = store.directory(cid)
    d.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema": "wf-studio-draft/1",
        "characterId": cid,
        "code": "alk",
        "baseView": "1.4.254",
        "revision": revision,
        "createdAt": "2026-12-06T00:00:00+00:00",
        "updatedAt": "2026-12-06T00:00:00+00:00",
        "savedAt": "2026-12-06T00:00:00+00:00",
        "changes": [{"id": "c-000000000001", "kind": "ability_edit", "summary": "edit", "checks": [], "params": {}}],
    }
    (d / "changeset.json").write_text(json.dumps(doc), encoding="utf-8")


def _write_fake_wfcheck(path: Path, counter_file: Path, *, mode: str = "ok", delay: float = 0.0):
    script = f'''import json, sys, time
from pathlib import Path
counter = Path({str(counter_file)!r})
count = int(counter.read_text("utf-8")) + 1 if counter.exists() else 1
counter.write_text(str(count), encoding="utf-8")
if {delay!r} > 0:
    time.sleep({delay!r})
argv = sys.argv[1:]
cmd = next((arg for arg in argv if arg in ("validate", "simulate")), "")
def opt(flag, default=None):
    return argv[argv.index(flag) + 1] if flag in argv else default
dev_dir = opt("--dev-data-dir")
if cmd == "validate":
    if {mode!r} == "c7050":
        out = {{
            "ok": False,
            "summary": {{"tables_checked": 1, "rows_checked": 10, "l2_checked": 0, "dsl_checked": 0,
                         "assets_checked": 0, "l1_issues": 1, "l2_issues": 0, "l3_issues": 0,
                         "target_tables": ["ability"]}},
            "issues": [{{"table": "ability", "row_key": "1110031[0]", "column": "col[5](trigger)",
                         "error_code": "C7050", "message": "不存在的构造函数。", "layer": "L1"}}],
            "timing": {{"total_ms": 120.5}},
            "echo_dev_dir": dev_dir,
            "all_tables": "--all-tables" in argv,
            "calls": count,
        }}
        print(json.dumps(out, ensure_ascii=False))
        sys.exit(1)
    out = {{
        "ok": True,
        "summary": {{"tables_checked": 1, "rows_checked": 10, "l2_checked": 1, "dsl_checked": 0,
                     "assets_checked": 0, "l1_issues": 0, "l2_issues": 0, "l3_issues": 0,
                     "target_tables": ["ability"]}},
        "issues": [],
        "timing": {{"total_ms": 88.2}},
        "echo_dev_dir": dev_dir,
        "all_tables": "--all-tables" in argv,
        "calls": count,
    }}
    print(json.dumps(out, ensure_ascii=False))
    sys.exit(0)
elif cmd == "simulate":
    baseline = opt("--baseline-dir")
    seeds = int(opt("--seeds", "1"))
    spec_path = Path(opt("--spec"))
    spec = json.loads(spec_path.read_text("utf-8"))
    out = {{
        "ok": True,
        "questCategory": spec.get("quest_category", 15),
        "questId": spec.get("quest_id", 1),
        "auto": spec.get("auto", True),
        "skillDemo": spec.get("skill_demo", False),
        "runs": [{{"seed": f"s{{i}}", "clear": True, "outcome": "QuestClear", "frames": 1000,
                   "clearTime": 18000, "battleScore": 100000, "maxCombo": 40, "maxPower": 500,
                   "totalDamage": 1200000, "damageTaken": 100, "deathCount": 0,
                   "damageBreakdown": {{"normalAttack": 200000, "skill": 600000, "powerFlip": 300000, "ability": 50000, "multiball": 50000}},
                   "byCharacter": [{{"slot": 0, "characterId": 111003, "totalDamage": 900000, "normalAttackDamage": 100000,
                                     "skillDamageMain": 500000, "skillDamageUnison": 0, "powerFlipDamage": 250000,
                                     "abilityDamage": 50000, "unisonAbilityDamage": 0, "damageTaken": 0,
                                     "damageReceiveCount": 0, "deathCount": 0, "skillInvokeCount": 3, "directAttackCount": 10}}]}}
                 for i in range(seeds)],
        "summary": {{"seeds": seeds, "clearCount": seeds, "clearRate": 1.0,
                     "clearTime": {{"mean": 18000, "median": 18000, "worst": 18000, "best": 18000}},
                     "totalDamage": {{"mean": 1200000, "median": 1200000, "worst": 1200000, "best": 1200000}},
                     "damageTaken": {{"mean": 100, "median": 100, "worst": 100, "best": 100}},
                     "deathCount": {{"mean": 0, "median": 0, "worst": 0, "best": 0}}}},
        "baseline_runs": [{{"seed": f"s{{i}}", "clear": True, "outcome": "QuestClear", "frames": 1200,
                            "clearTime": 20000, "battleScore": 90000, "maxCombo": 30, "maxPower": 400,
                            "totalDamage": 1000000, "damageTaken": 100, "deathCount": 0,
                            "damageBreakdown": {{"normalAttack": 200000, "skill": 450000, "powerFlip": 250000, "ability": 50000, "multiball": 50000}},
                            "byCharacter": [{{"slot": 0, "characterId": 111003, "totalDamage": 750000}}]}}
                          for i in range(seeds)],
        "comparison": {{"clearRateDelta": 0.0, "clearTimeMeanDelta": -2000, "totalDamageMeanDelta": 200000, "deathCountMeanDelta": 0}},
        "timing": {{"total_ms": 210.0}},
        "echo_baseline": baseline,
        "echo_dev_dir": dev_dir,
        "calls": count,
    }}
    print(json.dumps(out, ensure_ascii=False))
    sys.exit(0)
'''
    path.write_text(script, encoding="utf-8")


def _write_fake_player(path: Path, args_log: Path, *, exception_mode: bool = False, delay: float = 0.05):
    script = f'''import json, sys, time
from pathlib import Path
argv = sys.argv[1:]
Path({str(args_log)!r}).write_text(json.dumps(argv, ensure_ascii=False), encoding="utf-8")
if {delay!r} > 0:
    time.sleep({delay!r})
spec_path = Path(argv[argv.index("--pl-dev-battle") + 1])
spec = json.loads(spec_path.read_text("utf-8"))
res_path = Path(spec["result_path"])
res_path.parent.mkdir(parents=True, exist_ok=True)
if {exception_mode!r}:
    payload = {{
        "clear": False,
        "outcome": "exception",
        "questCategory": spec.get("quest_category", 15),
        "questId": spec.get("quest_id", 1),
        "seed": spec.get("seed", ""),
        "clearTime": 0,
        "totalDamage": 0,
        "characterDeathCount": 0,
        "frames": 12,
        "exception": "ClientError(7050): 不存在的构造函数。\\n  at AbilityValues.parseAt5()\\n  at BattleScene.enter()",
    }}
else:
    payload = {{
        "clear": True,
        "outcome": "clear",
        "questCategory": spec.get("quest_category", 15),
        "questId": spec.get("quest_id", 1),
        "seed": spec.get("seed", ""),
        "clearTime": 24500,
        "battleScore": 880000,
        "maxCombo": 88,
        "totalDamage": 3450000,
        "characterDeathCount": 0,
        "frames": 1470,
        "exception": None,
    }}
res_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
sys.exit(0)
'''
    path.write_text(script, encoding="utf-8")


def test_fast_path_diff_sync_writes_only_changed_and_deletes_stale(tmp_path, monkeypatch):
    app = _minimal_app(tmp_path)
    _write_dummy_draft(app.ops.store, "111003", revision=1)
    members_box = [{
        ("common", "master/ability/ability.orderedmap"): b"ability-v1",
        ("common", "master/ability/leader_ability.orderedmap"): b"leader-v1",
    }]

    def fake_compile(source, store, changeset, **kw):
        assert kw.get("client_profile") is False and kw.get("provides") is None
        return (dict(members_box[0]), {}, {}, [], [])

    monkeypatch.setattr(devrun, "compile_draft", fake_compile)
    dev_root = tmp_path / "dev-data"

    first = materialize_dev_data(app, "character", "111003", dev_data_root=dev_root)
    assert sorted(first.written) == [
        "master/ability/ability.orderedmap",
        "master/ability/leader_ability.orderedmap",
    ]
    assert first.deleted == []
    ability_file = first.dev_data_dir / "master/ability/ability.orderedmap"
    os.utime(ability_file, (1_700_000_000, 1_700_000_000))

    # Second run: ability unchanged, leader_ability removed -> ability untouched, leader deleted.
    members_box[0] = {("common", "master/ability/ability.orderedmap"): b"ability-v1"}
    second = materialize_dev_data(app, "character", "111003", dev_data_root=dev_root)
    assert second.written == []
    assert second.unchanged == ["master/ability/ability.orderedmap"]
    assert second.deleted == ["master/ability/leader_ability.orderedmap"]
    assert int(ability_file.stat().st_mtime) == 1_700_000_000
    assert not (first.dev_data_dir / "master/ability/leader_ability.orderedmap").exists()
    assert first.draft_hash != second.draft_hash


def test_validate_and_simulate_routes_cache_and_c7050(tmp_path, monkeypatch):
    app = _minimal_app(tmp_path)
    counter = tmp_path / "calls.txt"
    fake_wf = tmp_path / "fake_wfcheck.py"
    _write_fake_wfcheck(fake_wf, counter, mode="ok")
    cfg = DevRunConfig(
        wfcheck=fake_wf,
        dev_data_root=tmp_path / "dev-data",
        dev_root=tmp_path / "dev-root",
    )
    app.devrun.service = DevRunService(
        app,
        config_loader=lambda: cfg,
    )

    # First validate executes fake_wfcheck; second hits cache.
    r1 = app.dispatch("POST", "/api/devrun/validate", {}, {"kind": "character", "id": "111003"})
    assert r1.status == 200
    d1 = json.loads(r1.body)
    assert d1["ok"] is True and d1["cached"] is False and d1["calls"] == 1
    assert Path(d1["echo_dev_dir"]).name == "character-111003"

    r2 = app.dispatch("POST", "/api/devrun/validate", {}, {"kind": "character", "id": "111003"})
    d2 = json.loads(r2.body)
    assert d2["cached"] is True and d2["calls"] == 1

    # Different params (--all-tables) misses cache.
    r3 = app.dispatch("POST", "/api/devrun/validate", {}, {"kind": "character", "id": "111003", "allTables": True})
    d3 = json.loads(r3.body)
    assert d3["cached"] is False and d3["all_tables"] is True and d3["calls"] == 2

    # Simulate passes --baseline-dir default and caches.
    spec = {"quest_category": 15, "quest_id": 1, "party": {"characters": [{"id": 111003}], "unison_characters": [], "equipments": [], "ability_soul_ids": []}}
    s1 = app.dispatch("POST", "/api/devrun/simulate", {}, {"kind": "character", "id": "111003", "spec": spec, "seeds": 3})
    assert s1.status == 200
    sd1 = json.loads(s1.body)
    assert sd1["ok"] is True and sd1["echo_baseline"] == "default" and sd1["cached"] is False
    assert sd1["comparison"]["clearTimeMeanDelta"] == -2000

    s2 = app.dispatch("POST", "/api/devrun/simulate", {}, {"kind": "character", "id": "111003", "spec": spec, "seeds": 3})
    assert json.loads(s2.body)["cached"] is True

    # Exit code 1 with C7050 JSON payload is returned cleanly (HTTP 200, ok=False, issues populated).
    _write_fake_wfcheck(fake_wf, counter, mode="c7050")
    app.devrun.service._cache.clear()
    rc = app.dispatch("POST", "/api/devrun/validate", {}, {"kind": "character", "id": "111003"})
    assert rc.status == 200
    dc = json.loads(rc.body)
    assert dc["ok"] is False and dc["issues"][0]["error_code"] == "C7050"


def test_per_draft_single_flight_serializes_same_draft(tmp_path):
    app = _minimal_app(tmp_path)
    counter = tmp_path / "calls.txt"
    fake_wf = tmp_path / "slow_wfcheck.py"
    _write_fake_wfcheck(fake_wf, counter, mode="ok", delay=0.15)
    cfg = DevRunConfig(
        wfcheck=fake_wf,
        dev_data_root=tmp_path / "dev-data",
        dev_root=tmp_path / "dev-root",
    )
    service = DevRunService(
        app,
        config_loader=lambda: cfg,
    )

    results = []
    def worker():
        results.append(service.validate("character", "111003"))

    t1 = threading.Thread(target=worker)
    t2 = threading.Thread(target=worker)
    t1.start(); t2.start()
    t1.join(); t2.join()
    assert len(results) == 2
    # Serialized: first executes wfcheck, second acquires lock after first finishes and hits cache!
    assert int(counter.read_text("utf-8")) == 1
    assert sorted(r["cached"] for r in results) == [False, True]


def write_fake_gate(directory):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "resource-gate.sh").touch()
    gate = directory / "unity_gate.py"
    gate.write_text(
        """import os, sys
from pathlib import Path
WS = Path(__file__).parent
GATE = WS / "resource-gate.sh"
BASH = sys.executable
SLOTS = 2

def _cap():
    return int((WS / "gate-cap").read_text()) if (WS / "gate-cap").is_file() else SLOTS

def _gpu_slot(path):
    return path.is_file()

def _acquire(label):
    import time
    queue = WS / "queue"
    queue.mkdir(exist_ok=True)
    ticket = queue / f"{time.time_ns()}-{label}"
    ticket.touch()
    try:
        while True:
            if min(queue.iterdir()) == ticket and sum(_gpu_slot(WS / f"gate-slot-{i}") for i in range(SLOTS)) < _cap():
                for i in range(SLOTS):
                    slot = WS / f"gate-slot-{i}"
                    try:
                        with slot.open("x") as fp:
                            fp.write(f"{os.getpid()} {label} (launcher waiting)\\n")
                        return None, slot
                    except FileExistsError:
                        continue
            time.sleep(0.02)
    finally:
        ticket.unlink()

def wait(label, player=False):
    import subprocess
    assert player
    assert _Orig([sys.executable, "-c", "pass"], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).wait() == 0

def wait_175():
    import time
    while (WS / "hold-launch").exists():
        time.sleep(0.02)

def no_focus_kwargs():
    return {}
""", encoding="utf-8",
    )
    return gate


def test_battle_queue_gate_launch_and_exception_handling(tmp_path):
    app = _minimal_app(tmp_path)
    slot_dir = tmp_path / "isolated-slots"
    slot_dir.mkdir()
    # Occupy both slots with current (alive) PID so the battle job starts in queued state!
    s0 = slot_dir / "gate-slot-0"
    s1 = slot_dir / "gate-slot-1"
    s0.write_text(f"{os.getpid()} blocker-0\n", encoding="utf-8")
    s1.write_text(f"{os.getpid()} blocker-1\n", encoding="utf-8")

    args_log = tmp_path / "player-args.json"
    fake_player = tmp_path / "fake_player.py"
    _write_fake_player(fake_player, args_log, exception_mode=False, delay=0.05)

    cfg = DevRunConfig(
        player_exe=fake_player,
        dev_data_root=tmp_path / "dev-data",
        dev_root=tmp_path / "dev-root",
    )
    app.devrun.service = DevRunService(
        app,
        config_loader=lambda: cfg,
        gate_factory=lambda c: UnityGateAdapter(write_fake_gate(slot_dir)),
    )

    spec = {"quest_category": 15, "quest_id": 1, "party": {"characters": [{"id": 111003}], "unison_characters": [], "equipments": [], "ability_soul_ids": []}}
    start_resp = app.dispatch("POST", "/api/devrun/battle", {}, {"kind": "character", "id": "111003", "spec": spec})
    assert start_resp.status == 200
    job = json.loads(start_resp.body)
    assert job["status"] == "queued"
    assert job["gate"]["busy"] == 2 and job["gate"]["slots"] == 2

    # Release one slot -> job acquires slot, launches fake Player, finishes, and releases slot!
    s1.unlink()
    deadline = time.time() + 10
    final = None
    while time.time() < deadline:
        poll = json.loads(app.dispatch("GET", f"/api/devrun/jobs/{job['id']}", {}).body)
        if poll["status"] in ("completed", "failed"):
            final = poll
            break
        time.sleep(0.05)

    assert final is not None and final["status"] == "completed"
    assert final["result"]["clear"] is True and final["result"]["totalDamage"] == 3450000
    # Gate slot must be released after exit (only s0 remains).
    assert not (slot_dir / "gate-slot-1").exists() and s0.exists()

    # Check exact Player CLI arguments.
    launched = json.loads(args_log.read_text("utf-8"))
    assert "--pl-dev-data-dir" in launched
    assert "--pl-dev-battle" in launched
    assert "--pl-test-root" in launched
    assert launched[launched.index("-screen-width") + 1] == "1280"
    assert launched[launched.index("-screen-height") + 1] == "720"
    assert launched[launched.index("--pl-fps") + 1] == "60"

    # Exception outcome with OS exit code 0 must be reported as failed with full stack.
    _write_fake_player(fake_player, args_log, exception_mode=True, delay=0.02)
    exc_job = json.loads(app.dispatch("POST", "/api/devrun/battle", {}, {"kind": "character", "id": "111003", "spec": spec}).body)
    deadline = time.time() + 10
    exc_final = None
    while time.time() < deadline:
        poll = json.loads(app.dispatch("GET", f"/api/devrun/jobs/{exc_job['id']}", {}).body)
        if poll["status"] in ("completed", "failed"):
            exc_final = poll
            break
        time.sleep(0.05)
    assert exc_final is not None and exc_final["status"] == "failed"
    assert "ClientError(7050)" in exc_final["error"]
    assert "AbilityValues.parseAt5" in exc_final["exception"]
    s0.unlink()


def test_missing_config_returns_clear_error_and_status(tmp_path):
    app = _minimal_app(tmp_path)
    cfg = DevRunConfig(wfcheck=None, player_exe=None, dev_data_root=tmp_path / "d", dev_root=tmp_path / "r")
    app.devrun.service = DevRunService(
        app,
        config_loader=lambda: cfg,
    )

    st = json.loads(app.dispatch("GET", "/api/devrun/status", {}).body)
    assert st["wfcheck"]["available"] is False
    assert st["player"]["available"] is False
    assert "c34" in st["player"]["hint"]

    v = app.dispatch("POST", "/api/devrun/validate", {}, {"kind": "character", "id": "111003"})
    assert v.status == 400 and json.loads(v.body)["code"] == "devrun_wfcheck_unconfigured"

    b = app.dispatch("POST", "/api/devrun/battle", {}, {"kind": "character", "id": "111003", "spec": {"quest_id": 1, "party": {}}})
    assert b.status == 400 and json.loads(b.body)["code"] == "devrun_player_unconfigured"


def test_doctor_apk_missing_is_info_in_unity_mode(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("WF_"):
            monkeypatch.delenv(key)
    fake_player = tmp_path / "WFPort.exe"
    fake_player.write_bytes(b"fake")
    config = tmp_path / "local.json"
    config.write_text(json.dumps({"devrun": {"player_exe": str(fake_player)}}), encoding="utf-8")
    monkeypatch.setenv("WF_PATHS_PROFILE", str(config))
    monkeypatch.setattr(doctor, "REPOSITORY", tmp_path)
    monkeypatch.setattr(doctor.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    monkeypatch.setattr("wf.caps.profiles.resolve_client", lambda: (tmp_path / "provides.json", "fixture"))

    report = doctor.run_doctor(fast=True)
    items = {row["id"]: row for row in report["items"]}
    assert items["client_apks"]["status"] == "info"
    assert "Unity 模式" in items["client_apks"]["current"]
    assert report["counts"]["info"] >= 1

    # Removing player_exe restores fail status.
    config.write_text("{}", encoding="utf-8")
    report2 = doctor.run_doctor(fast=True)
    items2 = {row["id"]: row for row in report2["items"]}
    assert items2["client_apks"]["status"] == "fail"


def test_devrun_revision_binds_validated_bytes_and_queued_job(tmp_path, monkeypatch):
    app = _minimal_app(tmp_path)
    cid, logical = "111003", "master/ability/ability.orderedmap"
    _write_dummy_draft(app.ops.store, cid, revision=1)
    content = [b"first"]
    monkeypatch.setattr(devrun, "compile_draft", lambda *args, **kw:
                        ({("common", logical): content[0]}, {}, {}, [], []))
    wfcheck = tmp_path / "wfcheck.py"
    _write_fake_wfcheck(wfcheck, tmp_path / "calls.txt")
    player = tmp_path / "player.py"
    log = tmp_path / "player-args.json"
    _write_fake_player(player, log)
    from test_studio_devrun_binding import HeldGate

    gate = HeldGate(tmp_path / "slot")
    cfg = DevRunConfig(wfcheck=wfcheck, player_exe=player,
                      dev_data_root=tmp_path / "data", dev_root=tmp_path / "run")
    app.devrun.service = service = DevRunService(app, config_loader=lambda: cfg,
        gate_factory=lambda _: gate)
    spec = {"quest_id": 1, "party": {"characters": [{"id": int(cid)}]}}
    first = service.validate("character", cid)
    body = {"kind": "character", "id": cid, "revision": 1,
            "draftHash": first["draftHash"], "spec": spec}
    response = app.dispatch("POST", "/api/devrun/battle", {}, body)
    job = json.loads(response.body)
    try:
        assert job["status"] == "queued"
        _write_dummy_draft(app.ops.store, cid, revision=2)
        content[0] = b"second"
        second = service.validate("character", cid)
        assert second["draftHash"] != first["draftHash"]
        assert app.dispatch("POST", "/api/devrun/simulate", {}, body).status == 400
        assert (Path(job["devDataDir"]) / logical).read_bytes() == b"first"
        assert job["revision"] == 1 and job["draftHash"] == first["draftHash"]
    finally:
        gate.resume.set()
        done = gate.finish(service, job["id"])
    assert done["status"] == "completed", done



def test_revision_bumps_cache_even_if_compiled_members_are_identical(tmp_path):
    app = _minimal_app(tmp_path)
    cid = "111003"
    wfcheck = tmp_path / "wfcheck.py"
    _write_fake_wfcheck(wfcheck, tmp_path / "calls.txt")
    cfg = DevRunConfig(wfcheck=wfcheck, dev_data_root=tmp_path / "data", dev_root=tmp_path / "run")
    service = DevRunService(app, config_loader=lambda: cfg)
    spec = {"quest_id": 1, "party": {"characters": [{"id": int(cid)}]}}
    report = service.simulate("character", cid, spec=spec)
    assert service.simulate("character", cid, spec=spec)["cached"]
    app.ops.store.create(cid, devrun_draft := app.ops.store.load_or_new(cid, "alk", app.source.version))
    newer = service.simulate("character", cid, spec=spec)
    assert newer["revision"] == devrun_draft["revision"]
    assert newer["draftHash"] != report["draftHash"]
    assert not newer["cached"]
