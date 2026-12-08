"""PR 43 regressions using synthetic processes and empty local asset fixtures."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from pathlib import Path
from types import SimpleNamespace
import subprocess
import sys
import time
from zipfile import ZipFile

import pytest
import wf_quest_lib as codec

from wf.boss.schema import QUEST_TABLES
from wf.deliver.changeset import member_name

from test_studio_devrun import _minimal_app, _write_dummy_draft, _write_fake_player, _write_fake_wfcheck, write_fake_gate
from wf.studio import devrun
from wf.studio.devrun import DevRunConfig, DevRunConfigError, DevRunService
from wf.studio.devrun_process import NO_WINDOW
from wf.studio.drafts import DraftError
from wf.studio.server import serve


SPEC = {"quest_category": 15, "quest_id": 1, "party": {}}
CHAR = ("character", "111003")


def eventually(fn, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = fn()
        if result:
            return result
        time.sleep(0.02)
    pytest.fail("condition did not become true")


def finished(service, job):
    return eventually(lambda: (snapshot := service.get_job(job["id"]))["finishedAt"] and snapshot)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    app = _minimal_app(tmp_path)
    player = tmp_path / "fake_player.py"
    tool = tmp_path / "fake_wfcheck.py"
    counter = tmp_path / "calls.txt"
    _write_fake_player(player, tmp_path / "player-args.json")
    _write_fake_wfcheck(tool, counter)
    tree = tmp_path / "tree"
    assets = tree / "Assets" / "StreamingAssets"
    assets.mkdir(parents=True)
    with ZipFile(assets / "bundle.zip", "w") as bundle:
        for kind, quest in (("practice", "1"), ("boss_battle", "4")):
            bundle.writestr(member_name("common", QUEST_TABLES[kind]).replace("/upload/", "/bundle/"),
                            codec.build_node({quest: "fixture"}))
    cfg = DevRunConfig(unity_tree=tree, player_exe=player, wfcheck=tool, unity_gate=write_fake_gate(tmp_path / "ws"),
                       dev_data_root=tmp_path / "overlays", dev_root=tmp_path / "runs")
    active = [cfg]
    monkeypatch.setattr(devrun, "CACHE_ROOT", tmp_path / "wfcheck-cache")
    monkeypatch.setattr(devrun, "compile_draft", lambda *a, **k: ({}, {}, {}, [], []))
    service = app.devrun.service = DevRunService(app, config_loader=lambda: active[0], battle_timeout=5)
    try:
        yield app, service, active
    finally:
        service.close()


def test_shared_gate_is_required_even_with_configured_player(rig):
    app, service, cfg = rig
    for gate in (None, cfg[0].unity_gate.with_name("missing.py")):
        cfg[0] = replace(cfg[0], unity_gate=gate)
        status = service.status()
        assert status["player"]["available"] is False
        assert status["player"]["configKey"] == "devrun.unity_gate"
        response = app.dispatch("POST", "/api/devrun/battle", {},
                                dict(kind=CHAR[0], id=CHAR[1], spec=SPEC))
        assert response.status == 503
        assert json.loads(response.body)["code"] == "devrun_gate_unavailable"
        assert not cfg[0].dev_root.exists()


def test_cancel_resource_wait_releases_slot_and_stops_gate_child(rig):
    _, service, cfg = rig
    gate = cfg[0].unity_gate
    win = gate.parent / "resource-gate.sh"
    marker = gate.parent / "probe"
    text = gate.read_text(encoding="utf-8")
    slow = f"from pathlib import Path; Path({str(marker)!r}).touch(); import time; time.sleep(60)"
    gate.write_text(text.replace('"pass"', repr(slow)), encoding="utf-8")
    assert win.exists()
    job = service.start_battle(*CHAR, spec=SPEC)
    eventually(marker.exists)
    assert list(gate.parent.glob("gate-slot-*"))
    assert service.cancel_job(job["id"])["ok"]
    assert finished(service, job)["status"] == "cancelled"
    assert not list(gate.parent.glob("gate-slot-*"))
    assert not (cfg[0].dev_root / "jobs" / job["id"] / "console.log").exists()



def test_startup_wait_has_deadline_and_releases_slot(rig):
    _, service, cfg = rig
    gate = cfg[0].unity_gate
    text = gate.read_text(encoding="utf-8")
    gate.write_text(text.replace('"pass"', '"import time; time.sleep(60)"'), encoding="utf-8")
    service._gate_factory = lambda _: devrun.UnityGateAdapter(gate, startup_timeout=0.5)
    job = service.start_battle(*CHAR, spec=SPEC)
    result = finished(service, job)
    assert result["status"] == "failed" and "超时" in result["error"]
    assert not list(gate.parent.glob("gate-slot-*"))

def test_player_output_exceeds_pipe_and_releases_slot_after_exit(rig):
    _, service, cfg = rig
    player = cfg[0].player_exe
    content = player.read_text(encoding="utf-8")
    player.write_text("import sys\nprint('x'*500000)\nprint('y'*500000, file=sys.stderr)\n" + content, encoding="utf-8")
    job = service.start_battle(*CHAR, spec=SPEC)
    assert finished(service, job)["status"] == "completed"
    assert (Path(job["specPath"]).parent / "console.log").stat().st_size >= 1_000_000
    assert not list(cfg[0].unity_gate.parent.glob("gate-slot-*"))



def test_player_timeout_does_not_release_new_owner_slot(rig):
    _, service, cfg = rig
    service._battle_timeout = 1.5
    _write_fake_player(cfg[0].player_exe, cfg[0].dev_root / "started", delay=60)
    job = service.start_battle(*CHAR, spec=SPEC)
    eventually((cfg[0].dev_root / "started").exists)
    slot = cfg[0].unity_gate.parent / "gate-slot-0"
    replacement = f"{os.getpid()} replacement-owner"
    slot.write_text(replacement, encoding="utf-8")
    result = finished(service, job)
    assert result["status"] == "failed" and "超时" in result["error"]
    assert slot.read_text(encoding="utf-8") == replacement
    assert not Path(job["resultPath"]).exists()

def test_server_close_joins_player_and_releases_its_slot(rig):
    app, service, cfg = rig
    _write_fake_player(cfg[0].player_exe, cfg[0].dev_root / "started", delay=60)
    job = service.start_battle(*CHAR, spec=SPEC)
    eventually((cfg[0].dev_root / "started").exists)
    # A different live owner's slot must survive shutdown.
    neighbor = cfg[0].unity_gate.parent / "gate-slot-1"
    neighbor.write_text(f"{os.getpid()} other", encoding="utf-8")
    server = serve(app, port=0)
    server.server_close()
    assert service.get_job(job["id"])["status"] == "cancelled"
    assert list(cfg[0].unity_gate.parent.glob("gate-slot-*")) == [neighbor]
    assert not Path(job["resultPath"]).exists()


def test_queued_job_freezes_draft_and_runtime_root(rig, monkeypatch):
    app, service, cfg = rig
    ws = cfg[0].unity_gate.parent
    (ws / "gate-cap").write_text("1", encoding="utf-8")
    blocker = ws / "gate-slot-0"
    blocker.write_text(f"{os.getpid()} other", encoding="utf-8")
    relative = "master/ability/ability.orderedmap"
    content = [b"revision-1"]
    _write_dummy_draft(app.ops.store, CHAR[1], revision=1)
    monkeypatch.setattr(devrun, "compile_draft",
                        lambda *a, **k: ({("common", relative): content[0]}, {}, {}, [], []))
    first = service.start_battle(*CHAR, spec=SPEC)
    eventually(lambda: len(list((ws / "queue").glob("*"))) == 1)
    assert first["gate"]["slots"] == 1
    _write_dummy_draft(app.ops.store, CHAR[1], revision=2)
    content[0] = b"revision-2"
    service.validate(*CHAR)
    second = service.start_battle(*CHAR, spec=SPEC)
    eventually(lambda: len(list((ws / "queue").glob("*"))) == 2)
    blocker.unlink()
    assert finished(service, first)["status"] == "completed"
    assert finished(service, second)["status"] == "completed"
    assert (Path(first["devDataDir"]) / relative).read_bytes() == b"revision-1"
    assert (Path(second["devDataDir"]) / relative).read_bytes() == b"revision-2"
    assert (Path(first["specPath"]).parent / "runtime").is_dir()
    assert (Path(second["specPath"]).parent / "runtime").is_dir()
    assert Path(first["specPath"]).parent != Path(second["specPath"]).parent


def test_junction_cleanup_does_not_delete_outside_or_unmanaged(rig, monkeypatch, tmp_path):
    app, _, cfg = rig
    _write_dummy_draft(app.ops.store, CHAR[1], revision=1)
    relative = "nested/generated"
    members = [{("common", relative): b"generated"}]
    monkeypatch.setattr(devrun, "compile_draft", lambda *a, **k: (members[0], {}, {}, [], []))
    draft = devrun.materialize_dev_data(app, *CHAR, dev_data_root=cfg[0].dev_data_root)
    unmanaged = draft.dev_data_dir / "unmanaged"
    unmanaged.write_bytes(b"keep")
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "generated"
    sentinel.write_bytes(b"keep")
    nested = draft.dev_data_dir / "nested"
    (nested / "generated").unlink()
    nested.rmdir()
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(nested), str(outside)],
                       capture_output=True, check=True, creationflags=NO_WINDOW)
    else:
        nested.symlink_to(outside, target_is_directory=True)
    try:
        members[0] = {}
        result = devrun.materialize_dev_data(app, *CHAR, dev_data_root=cfg[0].dev_data_root)
        assert result.deleted == []
        assert sentinel.read_bytes() == unmanaged.read_bytes() == b"keep"
        members[0] = {("common", relative): b"replacement"}
        with pytest.raises(DraftError, match="联接|越界"):
            devrun.materialize_dev_data(app, *CHAR, dev_data_root=cfg[0].dev_data_root)
    finally:
        nested.rmdir() if os.name == "nt" else nested.unlink()


def test_cancel_simulation_before_post_or_while_waiting_on_draft(rig):
    _, service, _ = rig
    early = "sim-aabbccdd"
    assert service.cancel_job(early)["ok"]
    with pytest.raises(DraftError, match="取消"):
        service.simulate(*CHAR, spec=SPEC, request_id=early)

    queued = "sim-00112233"
    with service._draft_lock("character-111003"), ThreadPoolExecutor() as pool:
        future = pool.submit(service.simulate, *CHAR, spec=SPEC, request_id=queued)
        eventually(lambda: queued in service._requests)
        assert service.cancel_job(queued)["ok"]
        with pytest.raises(DraftError, match="取消"):
            future.result(timeout=5)
    assert not service._requests


def test_cancel_simulation_stops_descendant_before_late_write(rig, tmp_path):
    _, service, cfg = rig
    started = tmp_path / "started"
    orphan = tmp_path / "orphan"
    child = (f"from pathlib import Path; import time; Path({str(started)!r}).touch(); "
             f"time.sleep(1.5); Path({str(orphan)!r}).touch()")
    cfg[0].wfcheck.write_text(f"import subprocess, sys\nsubprocess.run([sys.executable, '-c', {child!r}])\n",
                             encoding="utf-8")
    with ThreadPoolExecutor() as pool:
        future = pool.submit(service.simulate, *CHAR, spec=SPEC, request_id="sim-00112233")
        eventually(started.exists)
        service.cancel_job("sim-00112233")
        with pytest.raises(DraftError, match="取消"):
            future.result(timeout=5)
    time.sleep(1.6)
    assert not orphan.exists()


def test_job_table_preserves_live_jobs_and_evicts_terminal(rig, monkeypatch):
    _, service, cfg = rig
    monkeypatch.setattr(devrun, "_JOBS_MAX", 2)
    marker = cfg[0].unity_gate.parent / "hold-launch"
    marker.touch()
    oldest = service.start_battle(*CHAR, spec=SPEC)
    next_job = service.start_battle(*CHAR, spec=SPEC)
    with pytest.raises(DevRunConfigError) as exc:
        service.start_battle(*CHAR, spec=SPEC)
    assert exc.value.code == "devrun_jobs_full"
    assert service.get_job(oldest["id"]) and service.get_job(next_job["id"])
    service.cancel_job(next_job["id"])
    finished(service, next_job)
    service.start_battle(*CHAR, spec=SPEC)
    assert service.get_job(oldest["id"])
    assert not service.get_job(next_job["id"])


def test_result_caches_include_store_tree_tool_and_refresh_revision(rig, tmp_path):
    app, service, cfg = rig
    store, tree = tmp_path / "store", tmp_path / "tree"
    (store / "production").mkdir(parents=True)
    assets = tree / "Assets" / "StreamingAssets"
    store_file, asset_file = store / "production/input", assets / "input"
    store_file.write_bytes(b"old store")
    asset_file.write_bytes(b"old bundle")
    cfg[0] = replace(cfg[0], store_dir=store, unity_tree=tree)
    _write_dummy_draft(app.ops.store, CHAR[1], revision=1)
    for op in (lambda: service.validate(*CHAR), lambda: service.simulate(*CHAR, spec=SPEC)):
        assert op()["cached"] is False
        assert op()["cached"] is True
    _write_dummy_draft(app.ops.store, CHAR[1], revision=2)
    assert service.validate(*CHAR)["revision"] == 2
    assert service.simulate(*CHAR, spec=SPEC)["revision"] == 2
    for path in (store_file, asset_file, cfg[0].wfcheck):
        with path.open("ab") as stream:
            stream.write(b"\n")
        assert service.validate(*CHAR)["cached"] is False
        assert service.simulate(*CHAR, spec=SPEC)["cached"] is False


def test_exit_two_structured_error_and_utf8_pipes_for_both_commands(rig, monkeypatch):
    _, service, cfg = rig
    monkeypatch.setenv("PYTHONIOENCODING", "cp936")
    monkeypatch.setenv("PYTHONUTF8", "0")
    cfg[0].wfcheck.write_text(
        "import json, sys\nprint(json.dumps({'error': 'BadSpec', 'message': '种子错误 🧪'}, ensure_ascii=False))\n"
        "raise SystemExit(2)\n", encoding="utf-8",
    )
    for op in (lambda: service.validate(*CHAR), lambda: service.simulate(*CHAR, spec=SPEC)):
        with pytest.raises(DevRunConfigError, match=r"rc=2.*种子错误 🧪") as exc:
            op()
        assert exc.value.status == 502
    assert service._cache == {}



def test_seed_errors_return_report_but_are_never_cached(rig):
    _, service, cfg = rig
    cfg[0].wfcheck.write_text(
        "import json\nprint(json.dumps({'ok': False, 'summary': {}, "
        "'runs': [{'seed': 's1', 'exception': 'failed'}]}))\nraise SystemExit(1)\n",
        encoding="utf-8",
    )
    result = service.simulate(*CHAR, spec=SPEC)
    assert result["runs"][0]["exception"] == "failed" and result["ok"] is False
    assert service._cache == {} and service.last_simulate(*CHAR, 15, 1) is None

def test_last_simulate_identifies_actual_quest_and_current_revision(rig):
    app, service, _ = rig
    _write_dummy_draft(app.ops.store, CHAR[1], revision=1)
    service.simulate(*CHAR, spec={**SPEC, "quest_category": 2, "quest_id": 4})
    assert service.last_simulate(*CHAR, 2, 4)["revision"] == 1
    assert service.last_simulate(*CHAR, 15, 4) is None
    assert service.last_simulate(*CHAR, 2, 5) is None
    _write_dummy_draft(app.ops.store, CHAR[1], revision=2)
    assert service.last_simulate(*CHAR, 2, 4) is None


def test_shared_battle_never_dispatches_advent(rig):
    _, service, _ = rig
    with pytest.raises(DraftError, match="共同决战"):
        service.simulate(*CHAR, spec={**SPEC, "quest_category": 0})
    with pytest.raises(DraftError, match="共同决战"):
        service.start_battle(*CHAR, spec={**SPEC, "quest_category": 0})
    from wf.studio.stage_devrun import require_trial_entry
    shared = SimpleNamespace(entry={"category": 26, "logical": QUEST_TABLES["hard_multi"], "path": ["1006", "1"]})
    with pytest.raises(DraftError, match="共同决战"):
        require_trial_entry(shared, {"quest_category": 7})


def test_wfcheck_cache_serializes_across_processes_and_publishes_manifest(rig, tmp_path):
    _, _, cfg = rig
    tool = cfg[0].wfcheck
    tool.write_text(
        "from pathlib import Path\nimport time\n"
        f"DEFAULT_REPO = Path({str(tmp_path)!r})\n"
        "OBJ_DIR = Path(__file__).parent / 'obj'\n"
        "def main(args):\n"
        "    (OBJ_DIR / 'build-active').touch(exist_ok=False)\n"
        "    time.sleep(0.2)\n"
        "    (OBJ_DIR / 'cache-manifest.json').write_text('{\"ok\": true}', encoding='utf-8')\n"
        "    (OBJ_DIR / 'build-active').unlink()\n"
        "    return 0\n", encoding="utf-8",
    )
    driver = tmp_path / "driver.py"
    driver.write_text(
        "from pathlib import Path\nfrom threading import Event\nimport sys\n"
        "from wf.studio.devrun_wfcheck import exclusive_cache, run_driver\n"
        "tool, root = map(Path, sys.argv[1:])\n"
        "with exclusive_cache(root, tool, cancel=Event(), timeout=10):\n"
        "    raise SystemExit(run_driver(tool, root, []))\n", encoding="utf-8",
    )
    cache = tmp_path / "cache"
    command = [sys.executable, "-B", str(driver), str(tool), str(cache)]
    env = dict(os.environ, PYTHONPATH=str(Path.cwd()))
    processes = [subprocess.Popen(command, creationflags=NO_WINDOW, stderr=subprocess.PIPE, env=env)
                 for _ in range(2)]
    try:
        for proc in processes:
            _, stderr = proc.communicate(timeout=12)
            assert proc.returncode == 0, stderr.decode("utf-8", errors="replace")
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stderr.close()
    manifest, = cache.glob("*/cache-manifest.json")
    assert json.loads(manifest.read_text(encoding="utf-8")) == {"ok": True}
    assert not list(cache.glob("*/.in-progress"))
    assert not (tool.parent / "obj").exists()
