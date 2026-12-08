"""C13 HTTP composition with temporary inputs and an isolated C11 adapter."""
from copy import deepcopy
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

from tests.test_corridor_export import ACTIVE, MANIFEST, RULES, inputs, validation
from wf.studio import devrun_export
from wf.studio.corridor import jsonio
from wf.studio.corridor.layout import CorridorConfig
from wf.studio.corridor.routes import CorridorRoutes, CorridorService
from wf.studio.corridor.runner.inputs import vfs_member_hashes
from wf.studio.corridor.simulation_validation import UnityChanges
from wf.studio.corridor.source_map import load_rule_target
from wf.studio.corridor.workflow_inputs import load_workflow
from wf.studio.server import StudioApp


@pytest.fixture
def editor(inputs, tmp_path, monkeypatch):
    target, workspace, bundles, _ = inputs
    base = deepcopy(workspace)
    workspace["data"]["effective_inputs"]["rules"]["shop"]["refresh_price"] = "42"
    scratch = tmp_path / "exports"
    monkeypatch.setattr(devrun_export, "EXPORT_ROOT", scratch)
    monkeypatch.setattr("wf.studio.corridor.export_projection.local_output", lambda path: path)
    monkeypatch.setattr(devrun_export, "local_output", lambda path: path)
    config = CorridorConfig(tmp_path, tmp_path, tmp_path / "draft")
    workflow = SimpleNamespace(target=target, bundles=bundles, simulation=None, preview=None, export_options={})
    service = CorridorService(None, config=config, workflow_inputs=workflow)
    jsonio.atomic_write(service.store.workspace_path, jsonio.dumps(workspace))
    jsonio.atomic_write(service.store.base_dir / "workspace.json", jsonio.dumps(base))
    service.validation = validation
    return service, workspace


def dispatch(service, battle=None):
    routes = CorridorRoutes(None, service, battle=battle)
    app = SimpleNamespace(routes=routes.routes())

    def call(method, path, body=None):
        resp = StudioApp.dispatch(app, method, "/api/corridor/" + path, {}, body)
        return resp.status, jsonio.parse(resp.body)

    return call


def test_validate_export_and_open_same_revision(editor, monkeypatch):
    service, workspace = editor
    call = dispatch(service)
    assert call("POST", "devrun/validate", {"revision": 6})[0] == 409
    assert call("POST", "devrun/validate", {"revision": True})[0] == 400
    status, report = call("POST", "devrun/validate", {"revision": 7})
    assert (status, report["input_digest"]) == (200, jsonio.digest(workspace))
    request = {"revision": report["revision"], "inputDigest": report["input_digest"]}
    assert call("POST", "devrun/export", {**request, "inputDigest": "wrong"})[0] == 409
    code, result = call("POST", "devrun/export", request)
    assert (code, result["revision"], result["status"]) == (200, 7, "ready")
    assert any(row["logicalPath"] == RULES and row["destination"] == "server" for row in result["files"])
    output = Path(result["output"])
    manifest = jsonio.parse((output / result["manifest"]).read_bytes())
    assert set(manifest["embedded"]) == {"solo", "room"}
    assert manifest["inputDigest"] == request["inputDigest"]
    opened = []
    monkeypatch.setattr(devrun_export, "os", SimpleNamespace(name="nt", startfile=lambda path, **_: opened.append(path)))
    assert devrun_export.open_export_directory(result["exportId"]) == {"ok": True}
    assert opened == [output]
    with pytest.raises(ValueError, match="导出目录标识"):
        devrun_export.open_export_directory("../" + result["exportId"])
    workspace["revision"] += 1
    jsonio.atomic_write(service.store.workspace_path, jsonio.dumps(workspace))
    assert call("POST", "devrun/export", request)[0] == 409


def test_blockers_keep_diagnostics_openable(editor):
    service, _ = editor
    finding = {"code": "B-005", "severity": "block", "pointer": "/data/events/0"}
    service.validation = lambda ws: validation(ws, (finding,))
    call = dispatch(service)
    _, report = call("POST", "devrun/validate", {"revision": 7})
    code, result = call("POST", "devrun/export", {"revision": 7, "inputDigest": report["input_digest"]})
    assert (code, result["status"]) == (200, "blocked")
    assert finding in result["blockers"]
    assert any(row["source"].startswith("diagnostics/") for row in result["files"])
    assert (Path(result["output"]) / "export.json").is_file()


def test_config_pins_artifacts_and_projects_manifest_for_simulation(editor, tmp_path, monkeypatch):
    service, workspace = editor
    target = service.rule_target
    loaded = load_rule_target(target)
    bundles = service.workflow_inputs.bundles
    config = {
        "target": {"root": "source", "rules_lock": "lock.json", "metadata": "target.json"},
        "bundles": {"solo": "solo.json", "room": "room.json"}, "quickjs": {"dll_path": "vm.dll", "dll_sha256": "c" * 64},
        "client_path": "corridor/locale.json", "unity": {
            "files": {"master/demo.orderedmap": "demo.json"}, "base_sha256": "d" * 64,
            "wfcheck_command": ["wfcheck"], "scratch": "scratch",
        },
    }
    (tmp_path / "demo.json").write_bytes(b"{}")
    path = tmp_path / "workflow.json"
    path.write_bytes(jsonio.dumps(config))
    requested = []

    def read_bundle(manifest, *, lane, **identity):
        assert manifest == tmp_path / f"{lane}.json"
        assert identity == {"manifest_sha256": loaded.pin["consumers"][f"{lane}_vm"]["package_sha256"],
                            "rules_id": loaded.pin["rules_id"], "profile": loaded.pin["profile"],
                            "flags": bundles[lane].identity["flags"]}
        requested.append(lane)
        return bundles[lane]

    monkeypatch.setattr("wf.studio.corridor.workflow_inputs.read_bundle", read_bundle)
    fake_vm = object()
    monkeypatch.setattr("wf.studio.corridor.workflow_inputs.QuickJs", lambda *_a, **_k: fake_vm)
    monkeypatch.setattr("wf.studio.corridor.workflow_inputs.local_output", lambda path: path)
    workflow = load_workflow(path)
    assert requested == ["solo", "room"]
    assert workflow.preview.quickjs is fake_vm
    assert set(workflow.export_options) == {"client_path"}
    assert workflow.simulation.unity_for_inputs() == UnityChanges("d" * 64, {"master/demo.orderedmap": b"{}"},
                                                               ("wfcheck",), tmp_path / "scratch")
    workflow.simulation.unity_for_inputs = None
    checked = []

    def runner(bundle, case, **_):
        checked.append(vfs_member_hashes(bundle, (RULES, MANIFEST, ACTIVE)))
        value = {"steps": [], "path": [], "maps": [], "economy": [], "offers": [], "battles": [],
                 "status": "active", "stop": "step_budget", "floor": 1, "cleared": False, "rejections": [],
                 "unused_path": [], "pool_frequency": {}, "theme_frequency": {}}
        return {"identity": bundle.identity, "steps": [{"value": value}]}

    workflow.simulation.runner = runner
    report, cached = workflow.simulation.run(workspace, {"revision": 7, "seeds": [1]})
    assert not cached and len(checked) == 2
    assert all(checked[0][key] != checked[1][key] for key in (RULES, MANIFEST, ACTIVE))
    assert report["bundles"]["draft"]["inputs_sha256"][MANIFEST] == checked[1][MANIFEST]
    assert report["bundles"]["draft"]["content_version"] != report["bundles"]["baseline"]["content_version"]


def until(call, path, wanted):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        code, data = call("GET", path)
        if code == 200 and data["status"] in wanted:
            return data
        sleep(.01)
    pytest.fail(f"Job did not reach {wanted}")


def test_run_jobs_and_ticket_capability(editor):
    service, _ = editor
    running = Event()
    permit_finish = Event()
    original_ticket = {"sha256": "a" * 64, "node_id": 12, "bound_party": [1, None, None]}

    class FakeRun:
        battle_evidence = None

        def run(self, ws, request, *, process):
            running.set()
            for _ in range(200):
                process.check()
                if permit_finish.wait(.01):
                    break
            return {"pairs": [{"seed": request["seeds"][0], "draft": {"battles": [original_ticket]}}]}, False

    class FakeBattle:
        available = False
        job = None

        def capability(self):
            return {"available": self.available, "reason": "等待本地票据适配证据"}

        def start(self, *, workspace, ticket, capability):
            assert workspace["revision"] == 7 and ticket == original_ticket
            assert capability["available"]
            ticket["bound_party"].clear()
            self.job = {"id": "test-job", "status": "queued", "stageLabel": "等待"}
            return self.job

        def get_job(self, job_id):
            assert job_id == "test-job"
            return self.job

        def cancel_job(self, job_id):
            self.get_job(job_id)
            self.job = {**self.job, "status": "cancelled"}
            return self.job

    service.workflow_inputs.simulation = FakeRun()
    battle = FakeBattle()
    call = dispatch(service, battle)
    assert call("GET", "simulate-run/status")[1]["available"]
    assert call("POST", "simulate-run", {"revision": 6})[0] == 409
    code, job = call("POST", "simulate-run", {"revision": 7, "seeds": [31]})
    assert code == 202 and job["status"] == "queued" and running.wait(2)
    path = "simulate-run/jobs/" + job["id"]
    until(call, path, {"running"})
    assert call("POST", path + "/cancel", {})[0] == 200
    until(call, path, {"cancelled"})

    permit_finish.set()
    code, job = call("POST", "simulate-run", {"revision": 7, "seeds": [31]})
    assert code == 202
    until(call, "simulate-run/jobs/" + job["id"], {"completed"})
    body = {"revision": 7, "jobId": job["id"], "seed": 31, "ticketSha256": original_ticket["sha256"]}
    capability = call("GET", "devrun/status")[1]
    assert capability == {"available": False, "reason": "等待本地票据适配证据"}
    assert call("POST", "devrun/battle", body) == (409, {"error": capability["reason"]})
    battle.available = True
    assert call("POST", "devrun/battle", {**body, "seed": 30})[0] == 409
    assert call("POST", "devrun/battle", {**body, "revision": 8})[0] == 409
    assert call("POST", "devrun/battle", {**body, "ticket": original_ticket})[0] == 400
    assert call("POST", "devrun/battle", body)[0] == 202
    assert call("GET", "devrun/jobs/test-job")[1]["status"] == "queued"
    assert call("POST", "devrun/jobs/test-job/cancel", {})[1]["status"] == "cancelled"
    assert original_ticket["bound_party"] == [1, None, None]


def test_encounters_use_same_revision_locked_theme_inputs(editor):
    service, workspace = editor
    workspace["data"].update(rules={}, encounter_pool={}, sr005={"wrong": "legacy"})
    workspace["policy"] = {"acts": {}, "encounters": {}}
    jsonio.atomic_write(service.store.workspace_path, jsonio.dumps(workspace))
    code, result = dispatch(service)("GET", "encounters")
    assert (code, result["revision"]) == (200, 7)
    assert [theme["theme_id"] for theme in result["theme_matrix"]["themes"]] == ["demo"]
