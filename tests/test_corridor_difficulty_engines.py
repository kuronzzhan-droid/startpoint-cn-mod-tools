"""Exercise delivered rule artifacts with the C02 Node and native QuickJS hosts."""
import gzip
import hashlib
import json
import os
from pathlib import Path

import pytest

from tests.test_corridor_oracle import _assert_matched, config as oracle_config
from wf.studio.corridor.oracle import compare_case, first_difference
from wf.studio.corridor.runner import node
from wf.studio.corridor.runner.inputs import LockedBundle, checked_bytes, read_bundle
from wf.studio.corridor.runner.quickjs import QuickJs

NOW = 1764650000000
SEED = 91000
WIDE = "90071992547409931234567"
COLD_ERROR = "FROZEN_CONTENT_REFERENCE_MISSING_OR_CORRUPT"
LONG_TIMEOUT_MS = 900_000


def step(op, body=None, *, error=None):
    out = {"op": op}
    if body is not None:
        out["body"] = body
    if error is not None:
        out["expect_error"] = error
    return out


def compare(bundle, qjs, case_id, *steps, seed=SEED):
    report = compare_case(bundle, dict(id=case_id, seed=seed, now_ms=NOW, steps=list(steps)), qjs)
    _assert_matched(report)
    return [row.get("value", row.get("error")) for row in report["steps"]]


def replay_engines(bundle, qjs, case_id, inputs, actions, *, return_save=False):
    # Keep native dispatches separate as the PC host does. The VM retains the
    # run, while each request string and response buffer can be released.
    script = dict(id=case_id, seed=SEED, now_ms=NOW, steps=[])
    expected = node.run(bundle, {**script, "steps": [step("difficulty_replay", {
        **inputs, "actions": actions, "return_save": return_save,
    })]})
    assert expected["identity"] == bundle.identity
    row, = expected["steps"]
    assert "error" not in row, row.get("error")
    with qjs.session(bundle, now_ms=NOW) as call:
        def dispatch(op, body):
            try:
                return call(op, body)
            except RuntimeError as error:
                pytest.fail(f"{case_id}/{op}: {error}", pytrace=False)

        probe = json.loads(dispatch("oracle_run", {
            "lane": bundle.lane, "flag_keys": sorted(bundle.identity["flags"]),
            "expected": bundle.identity, "case": script,
        }))
        assert probe["identity"] == bundle.identity
        dispatch("mem_stats", {})
        restored = json.loads(dispatch("import_save", inputs))
        assert restored["restored"]
        outputs = []
        for action in actions:
            dispatch("mem_stats", {})
            raw = dispatch(action["op"], action["body"])
            response = json.loads(raw)
            assert not response.get("error") and response.get("ok") is not False, response.get("error")
            outputs.append({"op": action["op"], "sha256": hashlib.sha256(raw).hexdigest()})
        dispatch("mem_stats", {})
        raw = dispatch("export_save", {})
    result = {"restored": restored, "outputs": outputs, "state_sha256": hashlib.sha256(raw).hexdigest()}
    if return_save:
        result["save"] = json.loads(raw)["save"]
    difference = first_difference(row["value"], result)
    assert difference is None, difference
    return result


@pytest.fixture(scope="module")
def engines(oracle_config):
    qjs = QuickJs(**oracle_config["quickjs"])
    return {lane: read_bundle(lane=lane, **oracle_config[lane]) for lane in ("solo", "room")}, qjs


@pytest.fixture(scope="module")
def r8(engines):
    path = os.environ.get("WF_CORRIDOR_DIFFICULTY_LOCK")
    if not path:
        pytest.skip("WF_CORRIDOR_DIFFICULTY_LOCK must pin the combined R8 rule pack")
    lock = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    pack = checked_bytes(Path(lock["pack_path"]), lock["pack_sha256"], "/r8/rule_pack")
    version = checked_bytes(Path(lock["version_path"]), lock["version_sha256"], "/r8/rules_version")
    assert version.decode("ascii").strip() == lock["rules_id"]
    # The production hosts load this entry out of the combined VFS.
    loader = gzip.compress(b"(0,eval)(__wf_vfs_read('local/corridor-runtime.js'))", mtime=0)
    original, qjs = engines
    bundle = LockedBundle("solo", lock["pack_sha256"], lock["rules_id"], original["solo"].identity, loader, pack)
    return bundle, qjs


def start(a, element, entry="main", *, unlocked=False):
    body = dict(player_id=1, run_id=f"rcl1-difficulty-{a}-{element}-{entry}", ascension=str(a),
                element_mode=element, entry_mode=entry, character_pool_mode="all")
    if unlocked:
        body["local_profile"] = {"cloud": {"modes": {
            f"solo_{element}": {"highest_cleared": 10, "formal_a10_clear": True},
        }}}
    return body


def assert_a10_pair(layers):
    first, second = (layer[0] for layer in layers[-2:])
    assert (first["floor"], second["floor"]) == (60, 61)
    assert (first["boss_index"], second["boss_index"]) == (1, 2)
    assert (first["reward_source"], second["reward_source"]) == ("act_boss", "final_boss")
    assert first["next"] == [second["node_id"]] and second["next"] == []
    assert all(node["source_quest_id"] and node["host_quest_id"] and node["native_manifest_hash"]
               and node["wave_count"] == 1 for node in (first, second))


@pytest.mark.parametrize("ascension,element,seed", [
    (0, "fixed", 2654435761), (1, "fixed", 1013904226), (2, "fixed", 3668339987),
    (3, "fixed", 2027808452), (4, "fixed", 387276917), (5, "all", 3041712678),
    (6, "all", 1401181143), (7, "all", 4055616904), (8, "all", 2415085369),
    (9, "all", SEED), (10, "fixed", SEED),
], ids=[f"A{a}" for a in range(11)])
def test_a0_through_a10_real_map_curve(r8, ascension, element, seed):
    bundle, qjs = r8
    actions = [step("difficulty_curve", {"ascension": str(ascension), "element_mode": element})]
    if ascension == 10:
        actions += [step("difficulty_curve", {"ascension": "11", "element_mode": element},
                         error="SR006_ASCENSION_RANGE")]
    snapshot, *_ = compare(bundle, qjs, f"curve-{ascension}", *actions, seed=seed)
    assert str(snapshot["ascension"]) == str(ascension)
    assert snapshot["element_mode"] == element
    expected_final = 61 if ascension == 10 else 60
    assert snapshot["map_hash"] and snapshot["final_floor"] == expected_final
    assert [layer[0]["floor"] for layer in snapshot["floors"]] == list(range(1, expected_final + 1))
    for act in (1, 2, 3):
        nodes = [node for layer in snapshot["floors"] for node in layer if node["act"] == act]
        plans = [node for node in nodes if "hp" in node]
        assert nodes[0]["act_floor"] == 1 and nodes[-1]["act_floor"] in (20, 21)
        assert {"battle", "boss"} <= {node["kind"] for node in plans}
        for node in plans:
            assert node["hp"] == node["exact"]["hp"] and node["attack"] == node["exact"]["attack"]
            assert int(node["hp"]) > 0 and int(node["attack"]) > 0
    assert snapshot["gold_for_10000"] == (snapshot["gold_bps"] if ascension >= 4
                                         else dict.fromkeys(snapshot["gold_bps"], 10000))
    assert snapshot["damage_policy"]["single_hit_limit"] == "9999999999"
    if ascension == 10:
        assert_a10_pair(snapshot["floors"])


@pytest.mark.parametrize("element,seats", [("fixed", "two"), ("all", "three")])
def test_room_difficulty_boundary(engines, element, seats):
    bundles, qjs = engines
    room = bundles["room"]
    gate, rejection = compare(room, qjs, f"room-difficulty-{element}",
        step("room_gate", dict(scenario=seats, index=0, element_mode=element, long=False)),
        step("room_difficulty_endless", {"element_mode": element}, error="SR009_COOP_ENDLESS_LOCKED"))
    assert gate["final"]["state_hash"].startswith("c1:")
    assert len(gate["final"]["ops"]["runs"]) == (2 if seats == "two" else 3)
    assert rejection["error"]["code"] == "SR009_COOP_ENDLESS_LOCKED"


def test_exact_wide_engine_values(r8):
    bundle, qjs = r8
    where = dict(ascension="10", act="3", floor="20", cycle="1", element_mode="fixed", party_size=1,
                 endless_map="7")
    row, = compare(bundle, qjs, "wide-scaling", step("difficulty_kernel", {
        "where": where, "base": {"hp": WIDE, "attack": "9007199254740993"},
    }))
    assert row["reference_row"] == {"hp": WIDE, "attack": "9007199254740993"}
    assert isinstance(row["hp"], str) and int(row["hp"]) > 2**53
    assert int(row["hp"]) == int(row["quotient"]) * int(row["scale"]) + int(row["remainder"])
    assert row["depth"] == "140"


def test_a10_normal_settlement(r8):
    bundle, qjs = r8
    result, = compare(bundle, qjs, "ordinary-a10", step("gate_simulate_seed", {
        "ascension": "10", "entry_mode": "main", "element_mode": "fixed", "max_steps": 500, "rollback": True,
    }))
    assert (result["status"], result["floor"], result["endless_maps"], result["acts"]) == ("cleared", 61, 0, [1, 2, 3])


@pytest.mark.parametrize("element", ["fixed", "all"])
def test_r8_formal_a10_and_endless_entry_cold(r8, element):
    bundle, qjs = r8
    compare(bundle, qjs, f"locked-{element}", step("start", start(10, element, "endless"), error="SR009_ENDLESS_LOCKED"))
    for entry in ("main", "endless"):
        _, exported = compare(bundle, qjs, f"a10-export-{element}-{entry}",
                              step("start", start(10, element, entry, unlocked=True)), step("export_save"))
        save = exported["save"]
        assert save["freeze_inputs"]["entry_mode"] == entry
        restored, again = compare(bundle, qjs, f"a10-cold-{element}-{entry}",
                                  step("import_save", {"save": save}), step("export_save"))
        assert restored["restored"] and again["save"] == save


def test_r7_legacy_endless_resume_reproduces_at_entry(engines):
    bundles, qjs = engines
    bundle = bundles["solo"]
    _, exported = compare(bundle, qjs, "r7-entry-save", step("start", start(10, "fixed", "endless", unlocked=True)),
                          step("export_save"))
    save = exported["save"]
    assert save["run"]["v3n"]["difficulty"]["frozen_blob_ref"]["sha256"]
    compare(bundle, qjs, "r7-entry-cold", step("import_save", {"save": save}, error=COLD_ERROR))


@pytest.mark.parametrize("number,element", [(1, "fixed"), (4, "fixed"), (7, "all")])
def test_endless_map_checkpoint_and_cold_battle_replay(r8, number, element):
    bundle, qjs = r8
    capture = step("difficulty_checkpoint", {
        "ascension": "10", "entry_mode": "endless", "element_mode": element, "max_steps": 1700,
        "endless_maps": number, "capture": number, "rollback": True,
    })
    # Generate the checkpoint once with the delivered reducer. The cold replay
    # starts both engines from exactly those bytes, including the frozen blob.
    generated = node.run(bundle, dict(id=f"endless-path-{number}", seed=SEED, now_ms=NOW, steps=[capture]),
                         timeout_ms=LONG_TIMEOUT_MS)
    assert generated["identity"] == bundle.identity
    result, = generated["steps"]
    assert "error" not in result, result.get("error")
    assert_endless_checkpoint(bundle, qjs, number, result["value"])


def assert_endless_checkpoint(bundle, qjs, number, witness):
    save, blobs = witness["save"], witness["frozen_blobs"]
    run = save["run"]
    digest = run["v3n"]["difficulty"]["frozen_blob_ref"]["sha256"]
    assert hashlib.sha256(blobs[digest].encode()).hexdigest() == digest
    assert run["sr006"]["r9"]["map_number"] == str(number)
    assert run["sr009"]["cycle"] == str((number - 1) // 3 + 1)
    assert len(run["sr005"]["themes"]) == 1 and run["map"]["themes"] == run["sr005"]["themes"]
    assert all(node["kind"] == "boss" for node in run["map"]["floors"][-1])
    challenges = [row["id"] for row in run["sr006"]["r9"].get("local_challenges", [])]
    assert len(challenges) == len(set(challenges)) == (number - 1) // 3
    if number == 4:
        assert challenges == ["guard"]
    # Compare both real engines from the same frozen data and release the VM
    # again after battle binding. Large intermediate replies are hashed in-VM.
    inputs = {"save": save, "frozen_blobs": blobs}
    actions = [step(row["name"], row["body"]) for row in witness["trace"]]
    bound = next(i for i, row in enumerate(actions) if row["op"] == "bind_battle")
    floors = run["map"]["floors"]
    assert [layer[0]["act_floor"] for layer in floors] == list(range(1, 21))
    for layer, expected in ((floors[0], (number - 1) * 20 + 1), (floors[-1], number * 20)):
        plans = [node["difficulty_v6"] for node in layer if "difficulty_v6" in node]
        assert {int(plan["exact"]["depth"]) for plan in plans} == {expected}
    assert all(set(challenges) <= {row["id"] for row in node.get("sr006_affix", {}).get("affixes", [])}
               for layer in floors for node in layer if "difficulty_v6" in node)
    continuous = replay_engines(bundle, qjs, f"map-{number}-continuous", inputs, actions)
    opened = replay_engines(bundle, qjs, f"map-{number}-bound-before-release", inputs,
                            actions[:bound + 1], return_save=True)
    assert opened["save"]["run"]["pending"]["scaling_ticket"]["single_hit_limit"] is None
    cold = replay_engines(bundle, qjs, f"map-{number}-after-release",
                          {"save": opened["save"], "frozen_blobs": blobs}, actions[bound + 1:])
    assert cold["restored"]["restored"]
    assert cold["outputs"] == continuous["outputs"][bound + 1:]
    assert cold["state_sha256"] == continuous["state_sha256"]
