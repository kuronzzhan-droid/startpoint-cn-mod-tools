"""Offline authoring acceptance through Studio's actual Corridor HTTP routes."""
from copy import deepcopy
from dataclasses import replace
import os
from time import monotonic, sleep
from pathlib import Path

import pytest

from tests.corridor_cases.e2e.setup import editor_inputs
from tests.test_corridor_export import ACTIVE, CLIENT
from tests.test_corridor_difficulty import difficulty_target
from tests.test_corridor_event_content import selected_rule_target
from tests.test_corridor_source_map import config, rule_target
from tests.test_corridor_sr006 import draft as sr006_draft
from wf.studio.corridor import jsonio
from wf.studio.corridor.export_bundle import _pack
from tests.test_corridor_workflow import dispatch
from wf.studio.corridor.export_bundle import vfs_entries
from wf.studio.corridor.runner import node
from wf.studio.corridor.runner.quickjs import QuickJs

CASES = jsonio.read_json(Path(__file__).with_name("cases.json"))
SEED = 31


class TicketReceiver:
    """C11-shaped capture adapter. It performs no gameplay or client launch."""
    seen = None
    available = False

    def capability(self):
        return {"available": self.available, "reason": "待 C11"}

    def start(self, *, workspace, ticket, capability):
        assert capability["available"]
        self.seen = (workspace["revision"], deepcopy(ticket))
        return self.get_job("captured")

    def get_job(self, job_id):
        return {"id": job_id, "status": "completed", "result": {"source": "fixture"}}


def request(call, method, path, body=None, status=200):
    actual, result = call(method, path, body)
    assert actual == status, (path, actual, result)
    return result


def workspace(call):
    return request(call, "GET", "workspace")["workspace"]


def pointer(doc, path):
    for part in path.split("/")[1:]:
        doc = doc[int(part)] if isinstance(doc, list) else doc[part]
    return doc


def save(call, case, base):
    doc = deepcopy(base)
    data = doc["data"]["effective_inputs"]
    if "theme" in case:
        data["themes"]["themes"].append(case["theme"])
        data["sr005"]["sources"]["7"] = case["source"]
    if case["id"] != "relic-supply-event":
        for language in ("zh", "en"):
            data["locales"][language][case["text"]["key"]] = case["text"][language]
    revision = doc["revision"]
    if doc != base:
        revision = request(call, "POST", "import/workspace", {"revision": revision, "workspace": doc})["revision"]
    if case.get("commands"):
        revision = request(call, "POST", "commands", {"revision": revision, "commands": case["commands"]})["revision"]
    saved = workspace(call)
    assert saved["revision"] == revision > base["revision"]
    return saved


def assert_contents(case, data):
    for role, values in case["expected"].items():
        for path, value in values.items():
            assert pointer(data[role], path) == value
    text = case["text"]
    assert {lang: data["locales"][lang][text["key"]] for lang in ("zh", "en")} == {
        lang: text[lang] for lang in ("zh", "en")}


def select_ticket(call, revision, receiver):
    body = {"revision": revision, "seeds": [SEED], "max_steps": 12}
    job = request(call, "POST", "simulate-run", body, 202)
    deadline = monotonic() + 60
    while True:
        done = request(call, "GET", "simulate-run/jobs/" + job["id"])
        if done["status"] in {"completed", "failed"}:
            break
        assert monotonic() < deadline, done
        sleep(.05)
    assert done["status"] == "completed", done["error"]
    report = done["result"]
    pair, = report["pairs"]
    assert pair["seed"] == SEED and pair["first_difference"]
    ticket, = pair["draft"]["battles"]
    assert ticket["source"] == "script" and ticket["settled"]
    assert "statistics" not in ticket
    assert request(call, "GET", "devrun/status") == {"available": False, "reason": "待 C11"}
    selected = {"revision": revision, "jobId": job["id"], "seed": SEED, "ticketSha256": ticket["sha256"]}
    request(call, "POST", "devrun/battle", selected, 409)
    receiver.available = True
    for wrong in ({"revision": revision - 1}, {"seed": SEED + 1}, {"ticketSha256": "0" * 64}):
        request(call, "POST", "devrun/battle", selected | wrong, 409)
    assert receiver.seen is None
    assert request(call, "POST", "devrun/battle", selected, 202)["result"]["source"] == "fixture"
    assert receiver.seen == (revision, ticket)
    return report


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_author_to_diagnostic_or_ready_export(editor_inputs, case):
    service, original = editor_inputs
    receiver = TicketReceiver()
    call = dispatch(service, receiver)
    request(call, "POST", "import/source", {"revision": None})
    base = workspace(call)
    saved = save(call, case, base)
    revision = saved["revision"]
    data = saved["data"]["effective_inputs"]
    assert_contents(case, data)
    if case["id"] == "relic-supply-event":
        events = request(call, "GET", "events")["stories"]
        created = next(row for row in events if row["event"]["event_id"] not in ("e101", "e515"))
        assert created["story"]["title"] == case["commands"][-1]["title"]
        assert [row["label"] for row in created["story"]["options"]] == [
            option["label"] for option in case["commands"][-1]["options"]]
    validation = request(call, "POST", "devrun/validate", {"revision": revision})
    assert validation["input_digest"] == jsonio.digest(saved)
    diff = request(call, "GET", "diff")
    assert diff["revision"] == revision
    for role in case["expected"]:
        assert any(row["path"].startswith("/data/effective_inputs/" + role) for row in diff["pointers"])
    run = select_ticket(call, revision, receiver)
    pair, = run["pairs"]
    if case["id"] == "theme-encounter":
        ticket, = pair["draft"]["battles"]
        assert (ticket["host_quest_id"], ticket["source_quest_id"], ticket["resource_sha256"]) == (
            case["theme"]["hosts"]["battle"][0]["quest_id"], 7, case["source"]["native_manifest_hash"])
    if case["id"] == "pool-shop":
        assert pair["draft"]["economy"][0]["gold"] == str(case["expected"]["rules"]["/shop/refresh_price"])
        assert pair["baseline"]["economy"][0]["gold"] != pair["draft"]["economy"][0]["gold"]
    export_request = {"revision": revision, "inputDigest": validation["input_digest"]}
    request(call, "POST", "devrun/export", export_request | {"inputDigest": "stale"}, 409)
    result = request(call, "POST", "devrun/export", export_request)
    again = request(call, "POST", "devrun/export", export_request)
    assert result["manifestSha256"] == again["manifestSha256"]
    assert result["status"] == case["export"], result["blockers"]
    output = Path(result["output"])
    manifest_raw = (output / result["manifest"]).read_bytes()
    repeat = Path(again["output"])
    assert manifest_raw == (repeat / again["manifest"]).read_bytes()
    manifest = jsonio.parse(manifest_raw)
    for row in manifest["files"]:
        assert (output / row["source"]).read_bytes() == (repeat / row["source"]).read_bytes()
    assert manifest["revision"] == revision
    assert manifest["inputDigest"] == validation["input_digest"]
    assert manifest["contentVersion"] == run["bundles"]["draft"]["content_version"]
    assert manifest["rulesId"] == run["bundles"]["draft"]["rules_id"]
    assert manifest["candidateRulesId"] != manifest["rulesId"]
    if "blocker" in case:
        assert case["blocker"] in {row["code"] for row in manifest["blockers"]}
        assert manifest["certificate"]["hosts"]
        assert all(row["source"].startswith("diagnostics/") for row in manifest["files"])
    if case["id"] == "relic-supply-event":
        rejected = {row["entity_id"] for row in validation["findings"]
                    if row.get("related_ids") == ["unknown_client_id"]}
        assert rejected == {"TEST14", "SP28"}
    readback(service, case, original, output, manifest)
    assert workspace(call) == saved
    assert all(service.rule_target.resolve_input(key).read_bytes() == raw for key, raw in original.items())

def readback(service, case, original, output, manifest):
    lock_raw = (output / manifest["candidateLock"]).read_bytes()
    lock = jsonio.parse(lock_raw)
    assert jsonio.sha256(lock_raw) == manifest["candidateRulesId"]
    for row in manifest["files"]:
        raw = (output / row["source"]).read_bytes()
        assert len(raw) == row["size"] and jsonio.sha256(raw) == row["sha256"]

    prefix = "diagnostics/" if manifest["status"] == "blocked" else ""
    server = original | {row["logicalPath"]: (output / row["source"]).read_bytes()
                         for row in manifest["files"] if row.get("destination") == "server"}
    keys = service.workspace()["source"]["rule_target"]["data_files"]
    assert_contents(case, {role: jsonio.parse(server[key]) for role, key in keys.items()})
    client = jsonio.read_json(output / prefix / f"full/client/{CLIENT}")
    pair = case["text"]
    assert client[pair["key"].removeprefix("rogue.")] == [pair["zh"], pair["en"]]

    spec = os.getenv("WF_CORRIDOR_ORACLE_LOCK")
    quickjs = QuickJs(**jsonio.read_json(Path(spec))["quickjs"]) if spec else None
    assert set(manifest["embedded"]) == {"solo", "room"}
    read_roles = {*case["expected"], "locales"}
    for lane, record in manifest["embedded"].items():
        base = service.workflow_inputs.bundles[lane]
        files = vfs_entries(base)
        for key, value in record["members"].items():
            payload = output / prefix / f"full/{lane}/{key}"
            if payload.is_file():
                files[key] = payload.read_bytes()
            assert jsonio.sha256(files[key]) == value == lock[key]
            if key != ACTIVE:
                assert files[key] == server[key]
        assert jsonio.parse(files[ACTIVE])["content_version"] == manifest["contentVersion"]
        assert all(jsonio.sha256(raw) == lock[key] for key, raw in files.items())
        bundle = replace(base, vfs_gzip=_pack(files), rules_id=manifest["candidateRulesId"],
                         identity={**base.identity, "content_version": manifest["contentVersion"]})
        script = {"id": case["id"], "seed": SEED, "now_ms": 1764650000000,
                  "steps": [{"op": "read_content", "body": {"keys": sorted(keys[role] for role in read_roles)}}]}
        result = node.run(bundle, script)
        assert result["identity"] == bundle.identity
        step, = result["steps"]
        assert "error" not in step, step
        if quickjs:
            assert quickjs.run(bundle, script) == result
        value = step["value"]
        assert_contents(case, {role: value[keys[role]] for role in read_roles})
