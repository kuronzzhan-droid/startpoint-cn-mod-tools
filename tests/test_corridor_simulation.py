"""C10 input locks, canonical cache, CLI, validation and asynchronous cancellation."""
from dataclasses import replace
import ctypes
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from tests.test_corridor_pool_rules import pack
from wf.studio.corridor import jsonio
from wf.studio.corridor.layout import RuleTarget
from wf.studio.corridor.runner.inputs import InputError, LockedBundle
from wf.studio.corridor.simulation import BattleEvidence, Simulation, _canonical
from wf.studio.corridor.simulation_process import RunProcess, SimulationCancelled
from wf.studio.corridor.simulation_request import normalize
from wf.studio.corridor.simulation_routes import SimulationRoutes
from wf.studio.corridor.simulation_validation import UnityChanges
from wf.studio.corridor.source_fields import CONSUMERS
from wf.studio.corridor.source_map import load_rule_target
from wf.studio.corridor.store import ConflictError

RELICS = "out/lib/rogue-relic-config-v6.json"
VERSION = "sha256:" + "a" * 64
FIXTURE_JS = Path(__file__).parent / "corridor_cases" / "simulation" / "loop.js"


def reviewed(tmp, inputs, identity):
    root = tmp / "inputs"
    root.mkdir()
    role_paths = {"relics_v6": RELICS}
    for key, raw in inputs.items():
        path = root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(raw)
    module = b"// C01 projection fixture for C10\n"
    (root / "fixture.js").write_bytes(module)
    lock = _canonical({**{key: jsonio.sha256(raw) for key, raw in inputs.items()}, "fixture.js": jsonio.sha256(module)})
    (tmp / "rules.json").write_bytes(lock)
    rules_id = jsonio.sha256(lock)
    metadata = {"schema_version": 1, "rules_id": rules_id, "content_version": identity["content_version"],
                "profile": identity["profile"], "compiler_version": "c10-fixture", "data_files": role_paths,
                "consumers": {name: {"package_id": name, "package_sha256": "b" * 64, "rules_id": rules_id,
                                     "flags": identity["flags"], "capabilities": [], "verified_fields": []}
                              for name in CONSUMERS}}
    jsonio.write_json(tmp / "target.json", metadata)
    target = RuleTarget(tmp / "rules.json", tmp / "target.json", lambda key: root / key)
    loaded = load_rule_target(target)
    return target, {"revision": 7, "source": {"rule_target": loaded.pin}, "data": {"effective_inputs": loaded.data}}


@pytest.fixture
def fixture(tmp_path):
    identity = {"profile": "trial_preview", "flags": {"ROGUE_CORRIDOR_PROFILE": "trial_preview"},
                "content_version": VERSION}
    base = {RELICS: b'{"gold":10}'}
    target, ws = reviewed(tmp_path, base, identity)
    ws["data"]["effective_inputs"]["relics_v6"]["gold"] = 20
    runtime = gzip.compress(FIXTURE_JS.read_bytes(), mtime=0)

    def bundle_for_inputs(*, lane, revision, rule_target, inputs):
        return LockedBundle(lane, "c" * 64, rule_target["rules_id"], identity, runtime, pack(inputs))

    return target, ws, bundle_for_inputs, base


@pytest.mark.parametrize("patch", [
    {"revision": True}, {"seeds": [3, 3]}, {"seeds": [2**32]}, {"now_ms": 0}, {"strategy": "random"},
    {"max_steps": 401}, {"entry_mode": "endless", "ascension": 9}, {"party": {"main": [1, 2, 3]}},
    {"path": [{"at": 2, "op": "import_save", "body": {}}]},
    {"path": [{"at": 2, "op": "move", "body": {"node_id": 11, "revision": 50}}]},
    {"path": [{"at": 1, "op": "move", "body": {"node_id": 11}}]},
    {"path": [{"at": 2, "op": "move", "body": {"node_id": 2**60}}]},
])
def test_invalid_request(patch):
    with pytest.raises(InputError):
        normalize({"revision": 7, **patch})


def test_reviewed_defaults():
    request = normalize({"revision": 7})
    assert request["seeds"] == list(range(20))
    assert (request["strategy"], request["max_steps"], request["stop_at"]) == ("fixed", 400, "act_end")
    assert request["battle_mode"] == "script"


def test_cache_and_canonical_output(fixture):
    target, ws, assemble, _ = fixture
    engine = Simulation(target, assemble)
    options = {"revision": 7, "seeds": [19], "max_steps": 4}
    report, cached = engine.run(ws, options)
    again, hit = engine.run(ws, options)
    assert not cached and hit and _canonical(report) == _canonical(again)
    assert report["pairs"][0]["first_difference"]["pointer"] == "/steps/1/economy/0/gold"
    assert "real_battle_statistics" not in report["summary"]["draft"]
    assert report["pairs"][0]["draft"]["economy"][0]["gold"] == "90071992547409931234567"
    for change in ({"now_ms": 8}, {"seeds": [20]}, {"max_steps": 3}, {"stop_at": "run_end"},
                   {"party": {slot: [1, None, None] for slot in ("main", "unison", "weapons", "souls")}},
                   {"path": [{"at": 4, "op": "move", "body": {"node_id": 5}}]},
                   {"battle_mode": "real"}):
        different, cached = engine.run(ws, {**options, **change})
        assert not cached and different["cache_key"] != report["cache_key"]
    assert different["summary"]["draft"]["real_battle_statistics"]["count"] == 0
    with pytest.raises(ConflictError):
        engine.run(ws, {**options, "revision": 8})
    ws["revision"] = 8
    updated, hit = engine.run(ws, {**options, "revision": 8})
    assert not hit and updated["cache_key"] != report["cache_key"]
    ws["data"]["effective_inputs"]["relics_v6"]["gold"] = 30
    edited, hit = engine.run(ws, {**options, "revision": 8})
    assert not hit and edited["cache_key"] != updated["cache_key"]
    repacked, hit = Simulation(target, lambda **kwargs: replace(assemble(**kwargs), manifest_sha256="d" * 64)
                             ).run(ws, {**options, "revision": 8})
    assert not hit and repacked["cache_key"] != edited["cache_key"]


def test_stale_or_misprojected_bundle_is_not_executed(fixture):
    target, ws, assemble, base = fixture
    def drift(**kwargs):
        return replace(assemble(**kwargs), vfs_gzip=pack(base))
    with pytest.raises(InputError, match="SIMULATION_VFS_MISMATCH at /draft/vfs/"):
        Simulation(target, drift, runner=lambda *_args, **_kw: pytest.fail("unexpected runner")).run(
            ws, {"revision": 7, "max_steps": 1, "seeds": [0]})
    with pytest.raises(InputError, match="RULES_ID_MISMATCH"):
        Simulation(target, lambda **kwargs: replace(assemble(**kwargs), rules_id="0" * 64)).run(
            ws, {"revision": 7, "seeds": [0]})


@pytest.mark.parametrize("blocked", [False, True])
def test_unity_changes_validate_table_and_dsl_with_p3_contract(tmp_path, fixture, blocked):
    target, ws, assemble, _ = fixture
    validator = tmp_path / "wfcheck.py"
    validator.write_text(
        "import json,sys\nfrom pathlib import Path\n"
        "assert sys.argv[1:3] == ['validate', '--dev-data-dir']\n"
        "files = Path(sys.argv[3])\n"
        "assert (files/'master/ability/ability.orderedmap').read_bytes() == b'table'\n"
        "assert (files/'battle/sample.action.dsl.json').read_bytes() == b'{}'\n"
        f"print(json.dumps({{'ok': {not blocked}, 'summary': {{'dsl_checked': 1}}, 'issues': []}}))\n"
        f"sys.exit({int(blocked)})\n", encoding="utf-8")
    def project(**kwargs):
        assert kwargs["revision"] == 7
        assert kwargs["inputs"][RELICS] != kwargs["baseline_inputs"][RELICS]
        return UnityChanges("d" * 64, {"master/ability/ability.orderedmap": b"table",
                                       "battle/sample.action.dsl.json": b"{}"}, (sys.executable, str(validator)), tmp_path)
    report, _ = Simulation(target, assemble, unity_for_inputs=project).run(ws, {"revision": 7, "seeds": [3], "max_steps": 1})
    assert report["unity_validation"]["status"] == ("blocked" if blocked else "passed")
    assert report["unity_validation"]["summary"]["dsl_checked"] == 1
    assert bool(report["pairs"]) is not blocked
    assert not list(tmp_path.glob("corridor-wfcheck-*"))


def test_wfcheck_rejects_unsafe_input(tmp_path, fixture):
    target, ws, assemble, _ = fixture
    def invalid(**_):
        return UnityChanges("d" * 64, {"../bad.esdl.json": b"{}"}, ("unused",), tmp_path)
    with pytest.raises(InputError, match="INVALID_UNITY_INPUT"):
        Simulation(target, assemble, unity_for_inputs=invalid).run(ws, {"revision": 7, "seeds": [3]})


def test_cli_reads_explicit_pinned_artifacts_and_writes_canonical_stdout(tmp_path, fixture):
    target, ws, assemble, base = fixture
    from wf.studio.corridor.source_map import project_effective_inputs
    config = {"target": {"root": "inputs", "rules_lock": "rules.json", "metadata": "target.json"}}
    for side, inputs in (("baseline", base), ("draft", project_effective_inputs(ws, target))):
        folder = tmp_path / side
        folder.mkdir()
        bundle = assemble(lane="solo", revision=7, rule_target=ws["source"]["rule_target"], inputs=inputs)
        artifacts = {}
        for name, raw in (("runtime.js.gz", bundle.source_gzip), ("vfs.bin.gz", bundle.vfs_gzip)):
            filename = "corridor-solo-" + name
            (folder / filename).write_bytes(raw)
            artifacts[filename] = {"bytes": len(raw), "sha256": jsonio.sha256(raw)}
        manifest = _canonical({"artifacts": artifacts, "candidate_union_rules_id": bundle.rules_id, "content_version": VERSION})
        (folder / "manifest.json").write_bytes(manifest)
        config[side] = {"manifest_path": f"{side}/manifest.json", "manifest_sha256": jsonio.sha256(manifest),
                        "rules_id": bundle.rules_id, "profile": bundle.identity["profile"], "flags": bundle.identity["flags"]}
    configs = ["cli.json", "workspace.json", "request.json"]
    for name, content in zip(configs, (config, ws, {"revision": 7, "seeds": [3], "max_steps": 1})):
        jsonio.write_json(tmp_path / name, content)
    command = [sys.executable, "-B", "-m", "wf.studio.corridor.simulation", "simulate-run",
               "--lock", str(tmp_path / configs[0]), "--workspace", str(tmp_path / configs[1]),
               "--request", str(tmp_path / configs[2])]
    result = subprocess.run(command, capture_output=True, timeout=30, check=True)
    report = json.loads(result.stdout)
    assert result.stdout == _canonical(report) + b"\n"
    assert report["pairs"][0]["seed"] == 3
    assert report["pairs"][0]["first_difference"]["pointer"] == "/steps/1/economy/0/gold"


def test_route_revision_status_and_process_cancellation(tmp_path, fixture):
    target, ws, assemble, _ = fixture
    started = tmp_path / "started"
    processes = []
    def slow(bundle, case, *, execute):
        processes.append(execute.__self__)
        execute(["node", "-e", "require('fs').writeFileSync(process.argv[1], '1'); setInterval(() => {}, 1000)",
                 str(started)], timeout=30)
        pytest.fail("cancelled process returned a result")
    engine = Simulation(target, assemble, runner=slow)
    routes = SimulationRoutes(lambda: ws, engine)
    status = json.loads(routes.status({}).body)
    assert status["battle_modes"] == ["script"] and status["job_id"] is None
    assert routes.start({}, {"revision": 6}).status == 409
    response = routes.start({}, {"revision": 7, "seeds": [3]})
    assert response.status == 202
    job = json.loads(response.body)
    until = time.monotonic() + 15
    while not started.exists() and time.monotonic() < until:
        time.sleep(0.03)
    assert started.exists()
    proc, _ = processes[0]._active
    assert proc.poll() is None
    assert routes.start({}, {"revision": 7}).status == 409
    assert json.loads(routes.cancel({}, {}, job["id"]).body)["status"] == "cancelling"
    until = time.monotonic() + 10
    while time.monotonic() < until:
        final = json.loads(routes.job({}, job["id"]).body)
        if final["status"] == "cancelled":
            break
        time.sleep(0.03)
    assert final["status"] == "cancelled" and final["result"] is None
    assert proc.poll() is not None and processes[0]._active is None
    assert not engine._cache


def test_adapter_result_is_keyed_to_ticket(fixture):
    target, ws, assemble, _ = fixture
    engine = Simulation(target, assemble, battle_evidence=BattleEvidence("a" * 64, {}))
    options = {"revision": 7, "seeds": [19], "max_steps": 7, "battle_mode": "real",
               "path": [{"at": 5, "op": "move", "body": {"node_id": 99}}]}
    missing, _ = engine.run(ws, options)
    run = missing["pairs"][0]["draft"]
    assert run["stop"] == "battle_adapter_required" and run["battles"][0]["source"] is None
    battle = run["battles"][0]
    ticket = battle["sha256"]
    payload = {key: value for key, value in battle.items() if key not in ("sha256", "source", "step")}
    assert ticket == jsonio.sha256(_canonical(payload))
    engine.battle_evidence = BattleEvidence("a" * 64, {ticket: {
        "is_accomplished": True, "reported_fallen": 0,
        "statistics": {"elapsed_time_ms": 1250, "rogue_scaling": {"logical_damage": "90071992547409931234567"}},
    }})
    result, hit = engine.run(ws, options)
    assert not hit and missing["cache_key"] != result["cache_key"]
    battle = result["pairs"][0]["draft"]["battles"][0]
    assert battle["source"] == "real" and battle["statistics"] == {
        "clear": True, "elapsed_ms": 1250, "logical_damage": "90071992547409931234567"}
    assert result["summary"]["draft"]["real_battle_statistics"] == {"count": 1, "clear_rate": 1.0}


@pytest.mark.skipif(os.name != "nt", reason="Windows wfcheck process tree")
def test_cancelling_wfcheck_reaps_its_child(tmp_path):
    file = tmp_path / "child-pid"
    command = [
        sys.executable, "-B", "-c",
        "from pathlib import Path; import subprocess,sys; "
        "child = subprocess.Popen([sys.executable, '-B', '-c', 'import time; time.sleep(30)']); "
        "Path(sys.argv[1]).write_text(str(child.pid)); child.wait()",
        str(file),
    ]
    process = RunProcess()
    done = []

    def execute():
        try:
            process.run(command, timeout=30, tree=True)
        except SimulationCancelled:
            done.append("cancelled")

    worker = threading.Thread(target=execute)
    worker.start()
    try:
        deadline = time.monotonic() + 5
        while (not file.exists() or not file.stat().st_size) and time.monotonic() < deadline:
            time.sleep(0.03)
        pid = int(file.read_text())
        kernel = ctypes.WinDLL("kernel32")
        kernel.OpenProcess.restype = ctypes.c_void_p
        kernel.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
        kernel.CloseHandle.argtypes = (ctypes.c_void_p,)
        handle = kernel.OpenProcess(0x00100000, False, pid)
        assert handle
        try:
            process.cancel()
            assert kernel.WaitForSingleObject(handle, 5000) == 0
        finally:
            kernel.CloseHandle(handle)
    finally:
        process.cancel()
        worker.join(timeout=5)
    assert not worker.is_alive() and done == ["cancelled"] and process._active is None
