import gzip
import json
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from wf.studio.corridor.jsonio import sha256
from wf.studio.corridor.oracle import compare_case, compare_draft, first_difference
from wf.studio.corridor.runner.inputs import InputError, checked_bytes, read_bundle
from wf.studio.corridor.runner.quickjs import QuickJs

CASES = json.loads((Path(__file__).parent / "corridor_cases/parity/cases.json").read_text(encoding="utf-8"))
HASH = "0" * 64
IDENTITY = dict(content_version="fixture", profile="fixture", flags={"FEATURE": "on"})
CASE = dict(id="fixture", seed=4, now_ms=12, steps=[dict(op="state")])
ROW = dict(op="state", value={"ticket": {"damage": "900719925474099312345"}})


@pytest.fixture
def locked(tmp_path):
    manifest = {"candidate_union_rules_id": HASH, "content_version": "fixture", "artifacts": {}}
    for suffix in ("runtime.js.gz", "vfs.bin.gz"):
        filename = "corridor-solo-" + suffix
        raw = gzip.compress(suffix.encode(), mtime=0)
        (tmp_path / filename).write_bytes(raw)
        manifest["artifacts"][filename] = dict(bytes=len(raw), sha256=sha256(raw))
    raw = json.dumps(manifest).encode()
    path = tmp_path / "bundle-manifest.json"
    path.write_bytes(raw)
    args = dict(manifest_sha256=sha256(raw), lane="solo", rules_id=HASH,
                profile=IDENTITY["profile"], flags=IDENTITY["flags"])
    return path, args


def test_locked_inputs_are_read_only(locked):
    path, args = locked
    before = {p.name: p.read_bytes() for p in path.parent.iterdir()}
    bundle = read_bundle(path, **args)
    assert bundle.identity == IDENTITY
    assert {p.name: p.read_bytes() for p in path.parent.iterdir()} == before


@pytest.mark.parametrize("missing", [False, True], ids=["drift", "missing-file"])
def test_locates_bad_artifact(locked, missing):
    path, args = locked
    target = path.parent / "corridor-solo-vfs.bin.gz"
    if missing:
        target.unlink()
    else:
        target.write_bytes(b"changed")
    with pytest.raises(InputError) as err:
        read_bundle(path, **args)
    assert err.value.code == ("MISSING_FILE" if missing else "SHA256_MISMATCH")
    assert err.value.path == "/manifest/artifacts/corridor-solo-vfs.bin.gz"


def test_wrong_manifest_and_rules_ids_are_independent(locked):
    path, args = locked
    with pytest.raises(InputError, match="SHA256_MISMATCH at /manifest"):
        read_bundle(path, **dict(args, manifest_sha256="f" * 64))
    with pytest.raises(InputError, match="RULES_ID_MISMATCH at /identity/rules_id"):
        read_bundle(path, **dict(args, rules_id="f" * 64))


def test_canonical_diff_and_pointer_encoding():
    assert first_difference({"b": 2, "a": [1.0]}, {"a": [1], "b": 2}) is None
    diff = first_difference({"a/~": [{"x": None}]}, {"a/~": [{}]})
    assert (diff.path, diff.missing) == ("/a~1~0/0/x", "quickjs")
    assert first_difference(True, 1).path == ""


def compare(locked, left, right, script=CASE):
    path, args = locked
    bundle = read_bundle(path, **args)
    return compare_case(bundle, script, SimpleNamespace(run=lambda *_: right), node_runner=lambda *_: left)


def test_locates_environment_flag_before_trace(locked):
    left = dict(identity=IDENTITY, steps=[ROW])
    right = dict(identity=dict(IDENTITY, flags={"FEATURE": "off"}))
    result = compare(locked, left, right)
    assert result["issues"] == [dict(engine="quickjs", code="ENVIRONMENT_MISMATCH",
                                     path="/identity/flags/FEATURE", expected="on", actual="off")]


def test_locates_wide_decimal_coerced_by_one_engine(locked):
    left = dict(identity=IDENTITY, steps=[ROW])
    right = dict(identity=IDENTITY, steps=[dict(op="state", value={"ticket": {"damage": 900719925474099300000}})])
    result = compare(locked, left, right)
    assert not result["matched"]
    assert result["difference"]["path"] == "/steps/0/value/ticket/damage"
    assert isinstance(result["difference"]["node"], str)
    assert isinstance(result["difference"]["quickjs"], int)


def test_refuses_out_of_range_json_number_before_dispatch(locked):
    raw = dict(CASE, steps=[dict(op="state", body={"amount": 9007199254740993})])
    with pytest.raises(InputError, match="USE_DECIMAL_STRING at /case/steps/0/body/amount"):
        compare(locked, None, None, raw)


def test_equal_unexpected_errors_fail_and_explicit_rejections_pass(locked):
    out = dict(identity=IDENTITY, steps=[dict(op="state", error=dict(code="STALE_REVISION"))])
    assert compare(locked, out, out)["issues"][0]["path"] == "/steps/0/error"
    script = dict(CASE, steps=[dict(op="state", expect_error="STALE_REVISION")])
    assert compare(locked, out, out, script)["matched"]


def test_draft_forwards_the_c01_projection_and_checks_bundle_identity(locked):
    path, args = locked
    bundle = read_bundle(path, **args)
    pin = dict(identity="reviewed-fixture", rules_id=bundle.rules_id, profile=bundle.identity["profile"])
    draft = dict(revision=7, source=dict(rule_target=pin))
    target = object()
    raw = {"assets/event.json": b'{"coins":"9007199254740993123"}\n'}
    out = dict(identity=IDENTITY, steps=[ROW])

    def project(workspace, rule_target):
        assert workspace is draft and rule_target is target
        return raw

    def resolve(**values):
        assert values == dict(revision=7, rule_target=pin, inputs=raw)
        return bundle

    options = dict(bundle_for_inputs=resolve, project_inputs=project, node_runner=lambda *_: out)
    fake_qjs = SimpleNamespace(run=lambda *_: out)
    result = compare_draft(draft, target, CASE, fake_qjs, **options)
    assert result["matched"] and result["revision"] == 7
    assert result["rule_target_identity"] == pin["identity"]
    assert result["effective_input_sha256"] == {key: sha256(value) for key, value in raw.items()}
    pin["rules_id"] = "f" * 64
    with pytest.raises(InputError, match="DRAFT_BUNDLE_MISMATCH at /identity/rules_id"):
        compare_draft(draft, target, CASE, fake_qjs, **options)


def _assert_matched(result):
    if not result["matched"]:
        diagnostic = {key: value for key, value in result.items() if key != "steps"}
        pytest.fail(json.dumps(diagnostic, ensure_ascii=True)[:6000], pytrace=False)


def _verify_cold_resume(bundle, quickjs, case, final):
    state = final["ops"]
    resumed = compare_case(bundle, dict(case, id="room-cold-resume", steps=[
        dict(op="room_import", body=dict(full=final, host_epoch=final["host_epoch"] + 1)),
        dict(op="room_step", body=dict(seat=0, intent=dict(
            op="vote", decision_id=state["decision_id"], node_id=state["reachable"][0]))),
        dict(op="room_full"),
    ]), quickjs)
    _assert_matched(resumed)
    opened, step, full = resumed["steps"]
    assert opened["value"]["host_epoch"] == final["host_epoch"] + 1
    assert opened["c1"] == [dict(rev=final["rev"], c1=final["state_hash"])]
    assert step["c1"][0]["rev"] == final["rev"] + 1
    assert step["c1"] == full["c1"]


@pytest.fixture(scope="module")
def config():
    config_path = os.environ.get("WF_CORRIDOR_ORACLE_LOCK")
    if not config_path:
        pytest.skip("WF_CORRIDOR_ORACLE_LOCK must pin the read-only C34 manifests and PC DLL")
    return json.loads(Path(config_path).read_text(encoding="utf-8-sig"))


@pytest.fixture(scope="module")
def engines(config):
    quickjs = QuickJs(**config["quickjs"])
    return {lane: read_bundle(lane=lane, **config[lane]) for lane in ("solo", "room")}, quickjs


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_product_parity(engines, case, record_property):
    bundles, quickjs = engines
    result = compare_case(bundles[case["lane"]], case, quickjs)
    _assert_matched(result)
    first = result["steps"][0]
    if first["op"] == "room_gate":
        value = first["value"]
        c1 = first["c1"]
        assert [row["rev"] for row in c1] == list(range(value["final"]["rev"] + 1))
        assert all(row["c1"].startswith("c1:") and len(row["c1"]) == 67 for row in c1)
        assert c1[-1]["c1"] == value["final"]["state_hash"]
        assert value["coverage"]["migrationAt"] is not None
        if case["steps"][0]["body"]["scenario"] == "drop-rejoin":
            assert value["coverage"]["actions"]["event_choose"] == 2
            assert value["coverage"]["includedOnNextNode"]
        record_property("coverage", json.dumps(value["coverage"]))
        record_property("c1_revisions", len(c1))
        if case["id"] == "room-drop-rejoin-all":
            _verify_cold_resume(bundles["room"], quickjs, case, value["final"])
    elif first["op"] == "gate_simulate_seed":
        value = first["value"]
        assert value["rollbacks"] == 1
        assert value["battles"] > 0 and value["rewards"] > 0
        assert value["element_mode"] == case["steps"][0]["body"]["element_mode"]
        record_property("coverage", json.dumps({key: value[key] for key in ("battles", "events", "shops", "rewards")}))
    else:
        assert result["steps"][-1]["value"]["save"]["run"]["seed"] == case["seed"]


def test_room_valid_purchase_from_cold_snapshot(engines, config, record_property):
    # L1 walks the real map to a funded shop and generates the resumable input in memory.
    source = config.get("room_shop")
    if source is None:
        pytest.skip("The lock must pin the L1 verify_shop.cjs witness for the funded purchase")
    script = Path(source["path"])
    checked_bytes(script, source["sha256"], "/fixtures/room_shop")
    witness = json.loads(subprocess.check_output(
        ["node", str(script)], timeout=180, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ))
    before = witness["full"]["ops"]
    case = dict(id="room-purchase", seed=before["seed"], now_ms=before["clock_ms"], steps=[
        dict(op="room_import", body=dict(full=witness["full"])),
        dict(op="room_step", body=witness["event"]),
        dict(op="room_full"),
    ])
    bundles, quickjs = engines
    result = compare_case(bundles["room"], case, quickjs)
    _assert_matched(result)
    assert result["steps"][1]["value"] == json.loads(witness["expected"])
    summary = witness["summary"]
    after = result["steps"][2]["value"]["ops"]["runs"]["1"]["data"]
    assert int(after["gold"]) == summary["gold_after"] < summary["gold_before"]
    item = next(row for row in after["pending"]["stock"] if row["slot"] == summary["slot"])
    assert item["sold"] is True
    record_property("purchase", json.dumps(summary))
