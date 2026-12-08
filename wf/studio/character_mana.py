"""Compile a new character's first two mana boards into native orderedmap leaves."""
from collections.abc import Mapping
from datetime import datetime
from graphlib import CycleError, TopologicalSorter
from pathlib import Path
import re

import wf_mod_tool as core

from .clone_tables import T, leaf
from .drafts import DraftError
from .ids import canonical

NONE = "(None)"
INT_MAX = 2**31 - 1
OPEN_LABEL = "mana_board2_open_condition"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def _integer(value, label, minimum=0, maximum=INT_MAX):
    if type(value) in (int, str) and re.fullmatch(r"-?(?:0|[1-9][0-9]{0,9})", str(value)):
        number = int(value)
        if minimum <= number <= maximum:
            return number
    raise DraftError(f"{label} 需要 {minimum}–{maximum} 范围内的整数")


def _open_condition(has_second_board, window):
    if not has_second_board:
        if window is not None:
            raise DraftError(f"{OPEN_LABEL}：仅有一板时不应填写二板开放时间")
        return [NONE, NONE]
    if not isinstance(window, (tuple, list)) or len(window) != 2:
        raise DraftError(f"{OPEN_LABEL}：二板需要开始与结束时间")
    dates = []
    for field, value in zip(("开始", "结束"), window):
        try:
            if not isinstance(value, str) or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", value
            ):
                raise ValueError
            dates.append(datetime.strptime(value, DATE_FORMAT))
        except ValueError as exc:
            raise DraftError(f"{OPEN_LABEL}/{field} 需要有效的 YYYY-MM-DD HH:MM:SS") from exc
    if dates[0] > dates[1]:
        raise DraftError(f"{OPEN_LABEL}：结束时间早于开始时间")
    return list(window)


def _map(logical, entries):
    return core.build_orderedmap_raw_rows(
        core.OrderedMap(logical, list(entries), list(entries.values()), Path(logical))
    )


def _effect(board, slot, ability_slots):
    # Native board 1 has six nodes per ability, then evolution and four skill levels.
    # The two-ability native layout starts the skill branch immediately after slot 12.
    if board == 2:
        return "0", (slot - 1) // 6 + 4
    ability_end = 12 if ability_slots[2] in ("", NONE) else 18
    if slot <= ability_end:
        return "0", (slot - 1) // 6 + 1
    return ("2" if slot == ability_end + 1 else "1"), None


def _material_costs(items, item_ids, label):
    if not isinstance(items, Mapping):
        raise DraftError(f"{label} 材料消耗需要 ID 到数量的对象")
    costs = {}
    for key, value in items.items():
        item = _integer(key, f"{label} 材料 ID", 1)
        if item in costs:
            raise DraftError(f"{label} 重复材料：{item}")
        if str(item) not in item_ids:
            raise DraftError(f"{label} 未知材料：{item}")
        costs[item] = _integer(value, f"{label} 材料 {item} 数量", 1)
    return costs


def _compile_board(board, nodes, segment, ability_slots, item_ids):
    if not isinstance(nodes, (tuple, list)) or not nodes:
        raise DraftError(f"mana_board/{board} 需要非空节点列表")
    cost_rows, layout_rows, parents = {}, {}, {}
    first = segment + 200 * board
    max_slot = 18 if board == 2 else (17 if ability_slots[2] in ("", NONE) else 23)
    for node in nodes:
        if not isinstance(node, Mapping):
            raise DraftError(f"mana_board/{board} 的节点必须是对象")
        slot = _integer(node.get("slot"), f"mana_board/{board}/槽", 1, max_slot)
        label = f"mana_board/{board}/{slot}"
        node_id = _integer(node.get("node_id", first + slot), f"{label} 节点 ID", 1)
        if not segment <= node_id <= segment + 999:
            raise DraftError(f"{label} 节点 {node_id} 超出角色玛纳号段")
        if node_id != first + slot:
            raise DraftError(f"{label} 节点 {node_id} 与板号/槽不符，应为 {first + slot}")
        if node_id in parents:
            raise DraftError(f"{label} 节点/槽重复：{node_id}")
        parent = node.get("parent")
        if parent is not None and parent != NONE:
            parent = _integer(parent, f"{label} 前置节点", 1)
            if not segment <= parent <= segment + 999:
                raise DraftError(f"{label} 前置节点 {parent} 超出角色玛纳号段")
            if not first <= parent < first + 200:
                raise DraftError(f"{label} 前置节点 {parent} 必须在同一块板")
        else:
            parent = None
        parents[node_id] = (parent, label)

        effect, ability = _effect(board, slot, ability_slots)
        if "ability_slot" in node:
            claimed = node["ability_slot"]
            if claimed is not None:
                claimed = _integer(claimed, f"{label} 能力槽", 1, 6)
            if claimed != ability:
                raise DraftError(f"{label} 能力槽不符：{claimed}，原生槽为 {ability}")
        if ability is not None and ability_slots[ability - 1] in ("", NONE):
            raise DraftError(f"{label} 能力槽 {ability} 未在候选角色挂接")

        costs = _material_costs(node.get("items"), item_ids, label)
        mana = _integer(node.get("mana_cost"), f"{label} 玛纳消耗")
        x = _integer(node.get("x"), f"{label}/x", -2**31)
        y = _integer(node.get("y"), f"{label}/y", -2**31)
        road = node.get("road")
        if not isinstance(road, str) or not re.fullmatch(r"[qwas]*", road):
            raise DraftError(f"{label}/road 需要原生 q/w/a/s 路径")
        pedestal = _integer(node.get("pedestal"), f"{label}/pedestal", 0, 2)
        if pedestal not in (0, 2):
            raise DraftError(f"{label}/pedestal 只支持原生大小 0 或 2")

        cost_rows[str(slot)] = leaf([[str(node_id), "0", ",".join(map(str, costs)),
                                      ",".join(map(str, costs.values())), str(mana),
                                      effect, "" if ability is None else str(ability)]])
        layout_rows[str(slot)] = leaf([[str(node_id), str(x), str(y), road, str(pedestal),
                                        NONE if parent is None else str(parent)]])

    graph = {}
    for node_id, (parent, label) in parents.items():
        if parent is not None and parent not in parents:
            raise DraftError(f"{label} 前置节点悬空：{parent}")
        graph[node_id] = () if parent is None else (parent,)
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        cycle = exc.args[1]
        raise DraftError(f"{parents[cycle[0]][1]} 前置节点成环：{' → '.join(map(str, cycle))}") from exc
    return _map(T.MANA_NODE, cost_rows), _map(T.MANA_BOARD, layout_rows)


def build_character_mana(character_id, character_row, boards, *, item_ids, board2_window=None):
    """Return additions for clone_tables.insert from the final C02 row and authored nodes.

    Board keys are 1/2. Node IDs are derived from board and slot; parent uses a full ID.
    item_ids is the effective material catalog supplied by the caller.
    """
    cid = canonical("mana_node", character_id)
    if not isinstance(character_row, (tuple, list)) or len(character_row) != 37:
        raise DraftError(f"character/{cid} 的玛纳板需要 37 列候选角色行")
    rarity = _integer(character_row[2], f"character/{cid}/rarity", 1, 5)
    if not isinstance(boards, Mapping):
        raise DraftError("mana_board 需要板号到节点列表的对象")
    indexed = {}
    for key, nodes in boards.items():
        board = _integer(key, "mana_board/板号", 1, 2)
        if board in indexed:
            raise DraftError(f"mana_board/{board} 板号重复")
        indexed[board] = nodes
    if 1 not in indexed:
        raise DraftError("mana_board/1 缺少一板")
    if 2 in indexed and rarity <= 2:
        raise DraftError("mana_board/2 二板需要原生可开板星级 3–5")
    open_row = _open_condition(2 in indexed, board2_window)

    segment = int(cid) * 2000
    ability_slots = character_row[19:25]
    materials = set(map(str, item_ids))
    costs, layouts = {}, {}
    for board, nodes in sorted(indexed.items()):
        costs[str(board)], layouts[str(board)] = _compile_board(
            board, nodes, segment, ability_slots, materials
        )
    return {T.MANA_NODE: {cid: _map(T.MANA_NODE, costs)},
            T.MANA_BOARD: {cid: _map(T.MANA_BOARD, layouts)},
            T.MANA_OPEN: {cid: leaf([open_row])}}
