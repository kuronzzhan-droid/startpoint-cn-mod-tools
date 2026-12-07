"""C04 native leaves, cross-lane replay, and integrated-server awakening fixtures."""
from dataclasses import replace
import json
from types import SimpleNamespace
import zlib

import pytest

import wf_dsl
import wf_mod_tool as core
from test_studio_ability_text import native_row
from test_studio_character_mana import CID, OLD, build, final_candidate, mana_fixture
from test_studio_character_skill import SkillSource, skill_row
from test_studio_character_values import ordered
from test_studio_skill_template_core import attack, root
from wf.text.model import ABILITY, LEADER
from wf.studio.character_awake import (AWAKE_COST, AWAKE_EVENT, AWAKE_MISSION, AWAKE_REWARD,
                                      BUNDLED_UPSKILL_TEXT, UPSKILL_TEXT, build_character_awake,
                                      required_skill_levels)
from wf.studio.character_awake_server import AwakeServer, AwakeServerRequest, read_awake_server
from wf.studio.character_awake_state import EVOLUTION_STATUS, preview_character_awake
from wf.studio.character_skill import compile_character_skill
from wf.studio.clone_tables import T, insert, leaf, rows, server_entries
from wf.studio.drafts import DraftError, DraftStore

AWAKE = {"level": 1, "hpPerLargeNode": 23, "atkPerLargeNode": 7}
BASE = int(CID) * 2000
MISSION = CID + "4"
UNLOCK = [MISSION + "1", "0", CID, "1", "1", "3"]
COST_MATRIX = {
    "1": {"0": ["70047,99", "9,1", "500"], "2": ["70047,99", "15,2", "1000"]},
    "2": {"0": ["70047,99", "12,1", "600"], "2": ["70047,99", "20,2", "1200"]},
    "3": {"0": ["70047,99", "12,1", "600"], "2": ["70047,99", "20,2", "1200"]},
    "4": {"0": ["70047,99", "15,1", "800"], "2": ["70047,99", "25,2", "1600"]},
}


def add(client, additions):
    return {**client, **{logical: insert(client.get(logical, ordered({})), patch, logical)
                         for logical, patch in additions.items()}}


def _ability(name, kind="0", level="0", *, leader=False):
    row = native_row("leader_ability" if leader else "ability", name)
    offset = 1 if leader else 3
    row[offset:offset + 2] = [kind, level]
    return row


@pytest.fixture
def prepare(mana_fixture, tmp_path):
    char, boards = mana_fixture
    char[17] = CID
    boards[1][18]["pedestal"] = 2  # skill evolution
    boards[2][0]["pedestal"] = 2

    def create(*, awake=True, link=False):
        candidate = final_candidate(char, build(mana_fixture))
        levels = required_skill_levels(CID, candidate, awake_level=int(awake))
        source = SkillSource()
        ops = SimpleNamespace(source=source, store=DraftStore(tmp_path / "drafts"))
        specs = {}
        for tier in levels:
            row = skill_row()
            row[:2] = [f"candidate tier {tier}", f"candidate text {tier}"]
            specs[tier] = {"row": row, "tree": root(attack(10 * int(tier)))}
        compiled = compile_character_skill(ops, identity={"id": CID, "code": char[0], "rarity": 5, "element": 0},
                                           required_levels=levels, tiers=specs)
        candidate[T.ACTION] = source.raw(T.ACTION)
        candidate = add(candidate, compiled["additions"])
        # Represents the C06/C07 final rows, already replayed on C05's skill tiers.
        abilities = {key: leaf([_ability("normal")]) for key in char[19:25]}
        if awake:
            abilities[char[19]] = leaf([_ability("base", "1"), _ability("replacement", "1", "1")])
            abilities[char[20]] = leaf([_ability("retained"), _ability("appended", "2", "1")])
            if link:
                abilities[char[23]] = leaf([_ability("before_link", "1"), _ability("after_link", "1", "1")])
        candidate[ABILITY] = ordered(abilities)
        candidate[LEADER] = ordered({CID: leaf([_ability("leader", "1", leader=True),
                                               _ability("leader_awake", "1", "1", leader=True)] if awake
                                              else [_ability("leader", leader=True)])})
        candidate[T.STATUS] = ordered({CID: core.encode_status_row([("80", 1000, 200)])})
        candidate[EVOLUTION_STATUS] = ordered({"5": leaf([["30", "150", "6", "40"]])})
        candidate[T.AWAKE] = ordered({OLD: leaf([["21", "0"]])})
        candidate[T.UPSKILL] = ordered({OLD: leaf([["(None)"] * 12])})
        candidate[UPSKILL_TEXT] = ordered({"damage": leaf([["提高伤害"]])})
        candidate[BUNDLED_UPSKILL_TEXT] = ordered({"healing": leaf([["提高回复"]])})
        if not awake:
            return candidate, None, compiled
        candidate[AWAKE_COST] = ordered({"5": ordered({slot: ordered({
            pedestal: leaf([cells]) for pedestal, cells in costs.items()})
            for slot, costs in COST_MATRIX.items()})})
        candidate[AWAKE_EVENT] = ordered({CID: leaf([["2020-01-01 00:00:00", "(None)"]])})
        candidate[AWAKE_MISSION] = ordered({MISSION: leaf([["(None)", CID]])})
        candidate[AWAKE_REWARD] = ordered({MISSION: ordered({"1": leaf([UNLOCK])})})
        server = AwakeServer({"5": {slot: {size: [row] for size, row in groups.items()}
                                   for slot, groups in COST_MATRIX.items()}},
                             ((MISSION, "1", 1),),
                             ({"board_index": 2, "ability_slot": 5, "awake_level": 1},) if link else ())
        return candidate, server, compiled

    return create


def _preview(client, learned, awake, evolution):
    return preview_character_awake(CID, client, level=80, learned_nodes=learned, awake_levels=awake,
                                   evolution_level=evolution)


def test_awakening_round_trip_stats_replacements_skill_program_and_text(prepare):
    candidate, server, skill = prepare()
    original = dict(candidate)
    result = build_character_awake(
        CID, candidate, awake=AWAKE, server=server,
        upskill={"skillEvolution": ["damage", "new_mana_upgrade"], "skillLevel": ["healing"]},
        upskill_text={"new_mana_upgrade": "强化时追加，且保留原行\n下一行"},
    )
    assert candidate == original
    final = add(candidate, result["additions"])
    assert result["requiredLevels"] == ["1", "2", "3"]
    assert result["evolutionMaterialLevels"] == [0, 1]
    assert result["unlockMissions"] == [f"{MISSION}/1"]
    assert set(result["additions"]) == {T.AWAKE, T.UPSKILL, UPSKILL_TEXT}
    for table, key in ((T.AWAKE, OLD), (T.UPSKILL, OLD), (UPSKILL_TEXT, "damage")):
        assert rows(final[table])[key] == rows(original[table])[key]
    assert T.decode_blob(rows(final[T.AWAKE])[CID]) == "23,7"
    keys = T.decode_blob(rows(final[T.UPSKILL])[CID]).split(",")
    assert keys == ["damage", "new_mana_upgrade", *(["(None)"] * 4), "healing", *(["(None)"] * 5)]
    assert core.read_csv_lines(T.decode_blob(rows(final[UPSKILL_TEXT])["new_mana_upgrade"])) == [
        ["强化时追加，且保留原行\n下一行"]]

    board = list(range(BASE + 201, BASE + 224))
    before = _preview(final, board, {}, 1)
    small = _preview(final, board, {BASE + 202: 1}, 1)
    large = _preview(final, board, {BASE + 201: 1}, 1)
    evo = _preview(final, board, {BASE + 219: 1}, 2)
    after = _preview(final, board, dict.fromkeys(board, 1), 2)
    assert (before["hp"], before["atk"]) == (1150, 230)
    assert (small["hp"], small["atk"]) == (1150, 230)
    assert (large["hp"], large["atk"]) == (1173, 237)
    assert (after["hp"], after["atk"], after["awakedLargeNodes"]) == (1236, 250, 2)
    assert (before["abilities"][1], after["abilities"][1]) == (["base"], ["replacement"])
    assert (before["abilities"][2], after["abilities"][2]) == (["retained"], ["retained", "appended"])
    assert (before["abilities"][0], after["abilities"][0]) == (["leader"], ["leader_awake"])
    assert (before["skill"]["tier"], evo["skill"]["tier"], after["skill"]["tier"]) == ("2", "3", "3")
    assert (before["skill"]["level"], evo["skill"]["level"], after["skill"]["level"]) == (5, 1, 5)
    for state in (before, after):
        tier = state["skill"]["tier"]
        chosen = next(entry for entry in skill["levels"] if entry["level"] == tier)
        assert state["skill"]["description"] == f"candidate text {tier}"
        assert state["skill"]["program"] == chosen["program"]
        raw = skill["members"]["common", chosen["logical"]]
        assert wf_dsl.parse_dsl(zlib.decompress(raw, -15))["tree"] == root(attack(10 * int(tier)))
    assert before["evolutionMaterialLevel"] == after["evolutionMaterialLevel"] == 1


def test_ordinary_character_has_normal_evolution_and_no_awake_rows(prepare):
    client, _, _ = prepare(awake=False)
    result = build_character_awake(CID, client)
    assert result["requiredLevels"] == ["1", "2"]
    assert result["additions"] == result["awakeCosts"] == {}
    start = _preview(client, [], {}, 0)
    raised = _preview(client, range(BASE + 201, BASE + 224), {}, 1)
    assert (start["evolutionMaterialLevel"], raised["evolutionMaterialLevel"]) == (0, 1)
    assert (start["hp"], start["atk"]) == (1000, 200)
    assert (raised["hp"], raised["atk"]) == (1150, 230)
    assert (start["skill"]["tier"], raised["skill"]["tier"]) == ("1", "2")
    assert start["abilities"] == {0: ["leader"]}


def test_every_paid_node_cost_matches_integrated_mirror_fixture(prepare):
    client, server, _ = prepare()
    result = build_character_awake(CID, client, awake=AWAKE, server=server)
    entries = server_entries(client, CID)
    mirror = entries["mana_node.json"][CID]["1"]
    layout = {row[0][0]: row[0] for row in entries["mana_board.json"][CID]["1"].values()}
    assert set(result["awakeCosts"]) == set(mirror) and len(mirror) == 23
    assert sum(cost["manaAmount"] for cost in result["awakeCosts"].values()) == 15500
    for node, values in mirror.items():
        slot = values["field6"] or "4"
        ids, counts, mana = COST_MATRIX[slot][layout[node][4]]
        want = {"manaAmount": int(mana), "items": dict(zip(ids.split(","), map(int, counts.split(","))))}
        assert result["awakeCosts"][node] == want
    assert result == build_character_awake(CID, client, awake=AWAKE, server=server,
                                           expected_costs=result["awakeCosts"])


def test_later_ability_only_changes_with_approved_whole_board_link(prepare):
    client, server, _ = prepare(link=True)
    with pytest.raises(AwakeServerRequest) as exc:
        build_character_awake(CID, client, awake=AWAKE, server=replace(server, links=()))
    assert exc.value.as_dict()["location"].endswith("/linked_mana_node_slots")
    result = build_character_awake(CID, client, awake=AWAKE, server=server)
    final = add(client, result["additions"])
    assert result["linkedAbilitySlots"] == [5]
    first, second = range(BASE + 201, BASE + 224), range(BASE + 401, BASE + 419)
    learned = [*first, *second]
    before = _preview(final, learned, dict.fromkeys(first, 1), 2)
    after = _preview(final, learned, dict.fromkeys(learned, 1), 2)
    assert (before["abilities"][5], after["abilities"][5]) == (["before_link"], ["after_link"])
    assert before["hp"] == after["hp"]  # Second board's big pedestal adds no HP/ATK.


@pytest.mark.parametrize(("fault", "location"), [
    ("cost", f"mana_node_awake/{CID}/1/{BASE + 201}/5/1/2"),
    ("per_node", f"mana_node_awake/{CID}/1/{BASE + 201}"),
    ("mission", f"character_awake_event/{CID}"),
    ("level", f"character_awake_status/{CID}/level"),
    ("wrong_reward", f"character_awake_mission_reward/{MISSION}/1"),
    ("ineligible_ability", "ability.orderedmap/"),
])
def test_nonrepresentable_candidates_emit_located_server_request(prepare, fault, location):
    client, server, _ = prepare()
    awake, expected = AWAKE, None
    if fault == "cost":
        server = replace(server, costs={"5": {"1": {"2": [["70047", "1", "13"]]}}})
    elif fault == "per_node":
        expected = {str(BASE + 201): {"manaAmount": 1, "items": {}}}
    elif fault == "mission":
        server = replace(server, unlocks=())
    elif fault == "level":
        awake = {**AWAKE, "level": 2}
    elif fault == "wrong_reward":
        client[AWAKE_REWARD] = ordered({MISSION: ordered({"1": leaf([[*UNLOCK[:4], "2", "3"]])})})
    else:
        awake = None
    with pytest.raises(AwakeServerRequest) as err:
        build_character_awake(CID, client, awake=awake, server=server, expected_costs=expected)
    assert location in err.value.location
    assert err.value.targets
    assert "转 SR" in str(err.value)


@pytest.mark.parametrize(("keys", "text", "location"), [
    (["missing"], None, "skillEvolution/1"),
    (["!bad"], None, "skillEvolution/1"),
    (["damage"], {"damage": "覆盖已有"}, "/damage"),
    (["foreign_text"], {"foreign_text": "别人的"}, "/foreign_text"),
    (["(None)"], {"new_mana_unused": "无人引用"}, "new_mana_unused"),
])
def test_upskill_reference_errors(prepare, keys, text, location):
    client, _, _ = prepare(awake=False)
    with pytest.raises(DraftError, match=location):
        build_character_awake(CID, client, upskill={"skillEvolution": keys, "skillLevel": []},
                              upskill_text=text)


def test_missing_awake_skill_tier_is_located(prepare):
    ordinary, _, _ = prepare(awake=False)
    awake, server, _ = prepare()
    awake[T.ACTION] = ordinary[T.ACTION]
    with pytest.raises(DraftError, match="action_skill/new_mana/3"):
        build_character_awake(CID, awake, awake=AWAKE, server=server)


def test_awake_skill_row_needs_native_program(prepare):
    client, server, _ = prepare()
    skills = rows(client[T.ACTION])
    tiers = rows(skills["new_mana"])
    tiers["3"] = leaf([skill_row()])
    skills["new_mana"] = ordered(tiers)
    client[T.ACTION] = ordered(skills)
    with pytest.raises(DraftError, match="action_skill/new_mana/3/c7"):
        build_character_awake(CID, client, awake=AWAKE, server=server)


def test_server_inputs_read_different_layers_and_block_duplicate_keys(tmp_path, prepare):
    _, server, _ = prepare(link=True)
    root = tmp_path / "assets"
    root.mkdir()
    source = {
        "mana_node_awake.json": server.costs, "character_awake_extension.json": {
            CID: {"linked_mana_node_slots": list(server.links)}},
        "mission_char_awake.json": {"101": [["base"]]},
        "mission_char_awake_cnmod.json": {MISSION: [["extension"]]},
        "mission_char_awake_reward.json": {},
        "mission_char_awake_reward_cnmod.json": {MISSION: {"1": [UNLOCK]}},
    }
    for name, data in source.items():
        (root / name).write_text(json.dumps(data), encoding="utf-8")
    assert read_awake_server(tmp_path, CID) == read_awake_server(root, CID) == server
    (root / "mission_char_awake.json").write_text(json.dumps(source["mission_char_awake_cnmod.json"]),
                                                encoding="utf-8")
    with pytest.raises(DraftError, match=MISSION):
        read_awake_server(tmp_path, CID)
