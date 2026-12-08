"""Native player/table contracts for newly authored character mana boards."""
from datetime import datetime, timedelta

import pytest

import wf_mod_tool as core

from test_studio_character_values import ordered, template_row
from wf.studio.character_values import build_character_row
from wf.studio.clone_ids import character_claims
from wf.studio.clone_tables import T, insert, leaf, rows, server_entries
from wf.studio.drafts import DraftError


CID = "199001"
OLD = "199002"
START, END = "2025-01-01 00:00:00", "2099-12-31 23:59:59"
MATERIALS = {"3", "4", "50", "99"}
OLD_LAYOUT = ordered({"1": ordered({"1": leaf([["398004201", "-5", "0", "qqqqq", "2", "(None)"]])})})
OLD_COSTS = ordered({"1": ordered({"1": leaf([["398004201", "0", "3", "4", "60", "0", "1"]])})})
OLD_LEAVES = {T.MANA_BOARD: OLD_LAYOUT, T.MANA_NODE: OLD_COSTS,
              T.MANA_OPEN: leaf([[START, END]])}


@pytest.fixture
def mana_fixture():
    draft = {"characterId": CID, "code": "new_mana",
             "characterCreate": {"assetPaths": [], "stringIds": []}, "changes": []}
    claims = character_claims(draft)
    char = build_character_row(
        template_row(5, 0),
        identity={"id": claims["characterId"], "code": claims["code"], "rarity": 5,
                  "element": 0, "races": ["Human"], "type": 1, "gender": "Male",
                  "stance": "Tank"},
        resources={}, references={"action_skill": claims["skillKey"],
                                  "abilities": claims["abilityKeys"]},
    )
    boards = {}
    for board, last_slot in ((1, 23), (2, 18)):
        first = 398002000 + board * 200
        boards[board] = [
            {"slot": slot, "node_id": first + slot, "x": -5 + slot * 5, "y": -10,
             "road": "sssss", "pedestal": 2 if slot == 1 else 0,
             "parent": None if slot == 1 else first + slot - 1,
             "items": {"50": 2, "3": slot} if board == 2 else {"3": slot},
             "mana_cost": slot * 60}
            for slot in range(1, last_slot + 1)
        ]
    return char, boards


def build(mana_fixture, *, window=(START, END)):
    from wf.studio.character_mana import build_character_mana

    char, boards = mana_fixture
    return build_character_mana(CID, char, boards, item_ids=MATERIALS, board2_window=window)


def final_candidate(char, additions):
    # Assemble the final C02 row, C07 text stub and C03 raw leaves as C12A will.
    return {T.CHAR: ordered({CID: leaf([char])}),
            T.TEXT: ordered({CID: leaf([["最终名称", "候选文案"]])}),
            **{logical: insert(ordered({OLD: OLD_LEAVES[logical]}), patch, logical)
               for logical, patch in additions.items()}}


def test_two_boards_round_trip_every_node_and_unlock_in_order(mana_fixture):
    char, _ = mana_fixture
    additions = build(mana_fixture)
    client = final_candidate(char, additions)
    assert additions == build(mana_fixture)
    for logical in additions:
        assert rows(client[logical])[OLD] == OLD_LEAVES[logical]

    entries = server_entries(client, CID)
    assert entries["character.json"][CID] == {
        "element": 0, "name": "最终名称", "rarity": 5, "skill_count": 6}
    assert entries["cdndata/character.json"][CID] == [char]
    assert entries["cdndata/character_text.json"][CID] == [["最终名称", "候选文案"]]
    boards = entries["mana_board.json"][CID]
    costs = entries["mana_node.json"][CID]
    assert set(boards) == set(costs) == {"1", "2"}
    assert costs["1"]["398002219"]["field5"] == "2"  # skill evolution
    assert costs["1"]["398002220"]["field5"] == "1"  # skill level
    learned = set()
    open_csv = core.read_orderedmap_file_from_bytes(client[T.MANA_OPEN])[CID]
    assert core.read_csv_lines(open_csv) == [[START, END]]
    start, end = [datetime.fromisoformat(value) for value in core.read_csv_lines(open_csv)[0]]
    first_board = set(costs["1"])
    max_level_exp = 153988  # Integrated server characterExpCaps[5][0], Lv80.

    def second_board_available(at, exp, uncaps):
        # Native date bounds are inclusive. Server bond.js also requires board 1
        # completion, the rarity's base-cap experience and enough uncaps.
        return start <= at <= end and first_board <= learned and exp >= max_level_exp and uncaps >= 2

    assert not second_board_available(start, max_level_exp, 2)
    for board, first, total in (("1", 398002200, 23), ("2", 398002400, 18)):
        board_ids = {str(first + slot) for slot in range(1, total + 1)}
        assert set(costs[board]) == board_ids
        native_costs = rows(rows(rows(client[T.MANA_NODE])[CID])[board])
        for slot in range(1, total + 1):
            nid = str(first + slot)
            want_parent = "(None)" if slot == 1 else str(first + slot - 1)
            [[actual_id, x, y, road, pedestal, parent]] = boards[board][str(slot)]
            assert (actual_id, x, y, road, pedestal, parent) == (
                nid, str(-5 + slot * 5), "-10", "sssss", "2" if slot == 1 else "0",
                want_parent)
            # Client OwnedManaNodeLogic checks the parent and available resources.
            available = {row[0] for group in boards[board].values() for row in group
                         if row[0] not in learned and (row[5] == "(None)" or row[5] in learned)}
            assert available == {nid}
            expected_items = {"3": slot, "50": 2} if board == "2" else {"3": slot}
            effect_slot = str((slot - 1) // 6 + (4 if board == "2" else 1)) if slot <= 18 else ""
            assert costs[board][nid] == {
                "field1": "0", "field5": "0" if slot <= 18 else ("2" if slot == 19 else "1"),
                "field6": effect_slot, "items": expected_items, "manaCost": slot * 60}
            assert str(int(nid) % 200) in native_costs
            learned.add(nid)
        assert board_ids <= learned  # learn_mana_node marks the bond token on completion.
        if board == "1":
            assert second_board_available(start, max_level_exp, 2)
            assert second_board_available(end, max_level_exp, 2)
            assert not second_board_available(start - timedelta(seconds=1), max_level_exp, 2)
            assert not second_board_available(end + timedelta(seconds=1), max_level_exp, 2)
            assert not second_board_available(start, max_level_exp - 1, 2)
            assert not second_board_available(start, max_level_exp, 1)


def test_one_board_mirrors_only_its_native_slots(mana_fixture):
    char, boards = mana_fixture
    boards.pop(2)
    char[2] = "2"
    char[21:25] = ["(None)"] * 4
    boards[1] = boards[1][:17]
    boards[1][0].update(items={}, mana_cost=0)
    client = final_candidate(char, build(mana_fixture, window=None))
    entries = server_entries(client, CID)
    assert entries["character.json"][CID]["skill_count"] == 2
    assert set(entries["mana_node.json"][CID]) == {"1"}
    assert set(entries["mana_board.json"][CID]) == {"1"}
    zero = entries["mana_node.json"][CID]["1"]["398002201"]
    assert (zero["items"], zero["manaCost"]) == ({}, 0)
    assert entries["mana_node.json"][CID]["1"]["398002213"]["field5"] == "2"
    assert entries["mana_node.json"][CID]["1"]["398002214"]["field5"] == "1"
    assert core.read_csv_lines(core.read_orderedmap_file_from_bytes(client[T.MANA_OPEN])[CID]) == [
        ["(None)", "(None)"]]


@pytest.mark.parametrize(("board", "index", "change", "message"), [
    (1, 0, {"parent": 398002299}, "悬空"),
    (1, 0, {"parent": 398002202}, "环"),
    (1, 0, {"parent": 398004201}, "号段"),
    (1, 0, {"parent": 398002401}, "同一块板"),
    (1, 0, {"node_id": 398003201}, "号段"),
    (1, 0, {"node_id": 398002202}, "槽"),
    (1, 0, {"items": {"56789": 1}}, "未知材料"),
    (1, 0, {"items": {"3": 0}}, "数量"),
    (1, 0, {"items": {"3": 1, 3: 2}}, "重复材料"),
    (1, 0, {"mana_cost": -1}, "玛纳消耗"),
    (1, 0, {"ability_slot": 4}, "能力槽"),
    (2, 0, {"ability_slot": 1}, "能力槽"),
    (1, 1, {"slot": 1, "node_id": 398002201}, "重复"),
])
def test_rejects_invalid_node_with_board_and_slot(mana_fixture, board, index, change, message):
    _, boards = mana_fixture
    boards[board][index].update(change)
    slot = boards[board][index]["slot"]
    with pytest.raises(DraftError, match=rf"{board}/{slot}.*{message}"):
        build(mana_fixture)


def test_rejects_a_node_for_an_unbound_candidate_ability(mana_fixture):
    char, _ = mana_fixture
    char[22] = "(None)"  # Slot 4, the first branch on board 2.
    with pytest.raises(DraftError, match="2/1.*能力槽"):
        build(mana_fixture)


@pytest.mark.parametrize("window", [None, (END, START), ("2025-02-30 00:00:00", END), ("(None)", END)])
def test_two_boards_need_an_ordered_native_open_window(mana_fixture, window):
    with pytest.raises(DraftError, match="mana_board2_open_condition"):
        build(mana_fixture, window=window)


def test_board_two_rejects_rarity_that_client_cannot_open(mana_fixture):
    char, _ = mana_fixture
    char[2] = "2"
    with pytest.raises(DraftError, match="二板.*星级"):
        build(mana_fixture)
