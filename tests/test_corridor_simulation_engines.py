"""Same-seed paired runs against C02's pinned Corridor rule artifacts."""
from dataclasses import replace
import gzip
import struct

import pytest

from tests.test_corridor_oracle import config as oracle_config
from tests.test_corridor_pool_rules import pack
from tests.test_corridor_simulation import RELICS, reviewed
from wf.studio.corridor.oracle import compare_case
from wf.studio.corridor.runner.inputs import read_bundle
from wf.studio.corridor.runner.quickjs import QuickJs
from wf.studio.corridor.simulation import Simulation, _canonical
from wf.studio.corridor.simulation_request import normalize


@pytest.fixture(scope="module")
def candidate(oracle_config):
    return read_bundle(lane="solo", **oracle_config["solo"])


def unpack(bundle):
    data = memoryview(gzip.decompress(bundle.vfs_gzip))
    offset = 12
    def field():
        nonlocal offset
        size, = struct.unpack_from("<I", data, offset)
        offset += 4
        value = bytes(data[offset:offset + size])
        offset += size
        return value
    files = {field().decode(): field() for _ in range(struct.unpack_from("<I", data, 8)[0])}
    assert offset == len(data)
    return files


@pytest.fixture
def pair_setup(tmp_path, candidate):
    files = unpack(candidate)
    target, ws = reviewed(tmp_path, {RELICS: files[RELICS]}, candidate.identity)
    config = ws["data"]["effective_inputs"]["relics_v6"]
    config["economy"]["relic_prices"] = {key: value * 2 for key, value in config["economy"]["relic_prices"].items()}

    def assemble(*, lane, revision, rule_target, inputs):
        assert lane == "solo" and revision == 7
        # C12 fixture: keep the pinned product runtime, project only locked data keys into its VFS.
        updated = files | inputs
        vfs = candidate.vfs_gzip if updated == files else pack(updated)
        return replace(candidate, rules_id=rule_target["rules_id"], vfs_gzip=vfs)

    return target, ws, assemble


def test_three_paired_seeds_repeat_canonical_results(pair_setup):
    target, ws, assemble = pair_setup
    request = {"revision": 7, "seeds": [2654435761, 1013904226, 3668339987], "max_steps": 110}
    a, cached_a = Simulation(target, assemble).run(ws, request)
    b, cached_b = Simulation(target, assemble).run(ws, request)
    assert not cached_a and not cached_b and _canonical(a) == _canonical(b)
    assert len(a["pairs"]) == 3
    assert a["bundles"]["baseline"]["inputs_sha256"] != a["bundles"]["draft"]["inputs_sha256"]
    assert a["summary"]["baseline"]["theme_frequency"] and a["summary"]["draft"]["pool_frequency"]
    assert "real_battle_statistics" not in a["summary"]["baseline"]
    assert [pair["seed"] for pair in a["pairs"]] == request["seeds"]
    for pair in a["pairs"]:
        for side in ("baseline", "draft"):
            run = pair[side]
            assert run["stop"] == "act_end" and run["floor"] == 20, (pair["seed"], run["steps"][-8:])
            assert all(node["node_id"] and node["floor"] > 0 for node in run["path"])
            assert all(battle["settled"] and battle["source"] == "script" and "statistics" not in battle
                       for battle in run["battles"])


def test_paired_run_reaches_settlement_and_shows_shop_delta(pair_setup):
    target, ws, assemble = pair_setup
    report, _ = Simulation(target, assemble).run(ws, {"revision": 7, "seeds": [2654435761], "stop_at": "run_end",
        "path": [{"at": 53, "op": "shop_buy", "body": {"slot": 1}}]})
    pair, = report["pairs"]
    for side in ("baseline", "draft"):
        run = pair[side]
        assert run["cleared"] and run["status"] == "cleared" and run["floor"] == 60 and run["stop"] == "run_end"
        assert {"start", "choose_pack", "event_choose", "shop_buy", "shop_service",
                "bind_battle", "reward_pick", "settle_battle"} <= {step["op"] for step in run["steps"]}
        assert run["battles"][-1]["floor"] == 60 and run["battles"][-1]["scaling"]["sha256"]
        assert run["battles"][-1]["host_quest_id"] and run["battles"][-1]["resource_sha256"]
        assert any(row["op"] == "shop_buy" and "error" not in row for row in run["steps"])
        economy = {row["step"]: row["gold"] for row in run["economy"]}
        assert int(economy[53]) < int(economy[52])
        assert len(run["rejections"]) > 0
    shelves = [next(row for row in pair[side]["offers"] if row["source"] == "shop")["entries"]
               for side in ("baseline", "draft")]
    relic_prices = [{row[1]: row[2] for row in shelf if row[0] == "relic"} for shelf in shelves]
    assert relic_prices[0] and relic_prices[0].keys() == relic_prices[1].keys()
    assert all(relic_prices[1][item] > price for item, price in relic_prices[0].items())
    difference = pair["first_difference"]
    assert difference["step"] == 7 and difference["pointer"] == "/steps/7/battles/0/relic/config_sha256"
    assert report["summary"]["draft"]["clear_rate"] == 1


def test_a10_dual_boss_to_endless_hits_exact_step_budget(candidate):
    from wf.studio.corridor.runner import node
    request = normalize({"revision": 7, "seeds": [91000], "ascension": 10,
                         "entry_mode": "endless", "stop_at": "run_end"})
    case = {"id": "a10-endless", "seed": 91000, "now_ms": request["now_ms"],
            "steps": [{"op": "simulate_run", "body": request}]}
    raw = node.run(candidate, case)
    assert raw["identity"] == candidate.identity
    row, = raw["steps"]
    assert "error" not in row, row
    run = row["value"]
    assert run["stop"] == "step_budget" and len(run["steps"]) == 400
    bosses = [ticket for ticket in run["battles"] if ticket["map_number"] == 0 and ticket["floor"] in (60, 61)]
    assert [row["floor"] for row in bosses] == [60, 61]
    assert all(row["settled"] for row in bosses) and bosses[0]["sha256"] != bosses[1]["sha256"]
    assert run["cleared"] and run["floor"] > 61 and run["last"]["map_number"] >= 2
    assert run["maps"][1]["themes"] != run["maps"][2]["themes"]


def test_short_simulation_matches_node_and_quickjs(candidate, oracle_config):
    req = normalize({"revision": 7, "seeds": [2654435761], "max_steps": 8})
    case = {"id": "simulate-c02-parity", "seed": req["seeds"][0], "now_ms": req["now_ms"],
            "steps": [{"op": "simulate_run", "body": req}]}
    result = compare_case(candidate, case, QuickJs(**oracle_config["quickjs"]))
    assert result["matched"], {key: value for key, value in result.items() if key != "steps"}
    assert result["steps"][0]["value"]["battles"][0]["settled"]
