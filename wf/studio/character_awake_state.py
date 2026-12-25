"""Resolve preview state from the same tables and node levels the client uses."""
from __future__ import annotations

import zlib
from dataclasses import dataclass

import wf_mod_tool as core
from wf.text.model import ABILITY, LEADER

from .character_mana import _integer
from .clone_tables import T, rows, server_entries
from .drafts import DraftError

EVOLUTION_STATUS = "master/character/evolution_status.orderedmap"
EMPTY = {"", "(None)"}


@dataclass(frozen=True)
class ManaNode:
    board: str
    id: str
    effect: str
    slot: int
    pedestal: str


def table(client, logical):
    raw = client.get(logical)
    return rows(raw, logical) if raw is not None else {}


def decode_rows(raw, location):
    try:
        return core.read_csv_lines(zlib.decompress(raw).decode("utf-8"))
    except (ValueError, zlib.error) as exc:
        raise DraftError(f"{location}：无法解码原生行") from exc


def one_row(raw, width, location):
    data = [] if raw is None else decode_rows(raw, location)
    if len(data) != 1 or len(data[0]) != width:
        raise DraftError(f"{location}：需要一行 {width} 列")
    return data[0]


def candidate_board(client, cid):
    # Use the exact C03 projection destined for the server, including rank merge inputs.
    for logical in (T.CHAR, T.TEXT, T.MANA_BOARD, T.MANA_NODE):
        if cid not in table(client, logical):
            raise DraftError(f"{logical}/{cid}：缺少候选角色行")
    projected = server_entries(client, cid)
    char = projected["cdndata/character.json"][cid][0]
    layouts = projected["mana_board.json"][cid]
    nodes = {}
    for board, values in projected["mana_node.json"][cid].items():
        placements = {group[0][0]: group[0][4] for group in layouts.get(board, {}).values()}
        if placements.keys() != values.keys():
            mismatch = sorted(placements.keys() ^ values.keys())
            raise DraftError(f"mana_board/{cid}/{board}：布局与成本节点不一致 {mismatch}")
        for node_id, value in values.items():
            location = f"mana_node/{cid}/{board}/{node_id}"
            slot = 4
            if value["field1"] != "0" or value["field5"] not in {"0", "1", "2"}:
                raise DraftError(f"{location}：仅支持 C03 的原生学习节点")
            if value["field5"] == "0":
                allowed_slots = (1, 3) if board == "1" else (4, 6)
                slot = _integer(value["field6"], location + "/field6", *allowed_slots)
            elif value["field6"] != "" or board != "1":
                raise DraftError(f"{location}：技能节点须在一板，field6 留空")
            if node_id in nodes or placements[node_id] not in {"0", "2"}:
                raise DraftError(f"{location}：重复节点或底座不符合 C03")
            nodes[node_id] = ManaNode(board, node_id, value["field5"], slot, placements[node_id])
    return char, nodes


def skill_rows(client, char, required):
    skill = char[8]
    raw = table(client, T.ACTION).get(skill)
    tiers = rows(raw, f"action_skill/{skill}") if raw is not None else {}
    selected = {}
    for tier in required:
        location = f"action_skill/{skill}/{tier}"
        row = one_row(tiers.get(tier), 24, location)
        if row[7] in EMPTY:
            raise DraftError(f"{location}/c7: 缺少技能动作路径")
        selected[tier] = row
    return selected


def ability_rows(client, char):
    for logical, keys, kind_index in ((LEADER, char[17:18], 1), (ABILITY, char[19:25], 3)):
        document = table(client, logical)
        for slot, key in enumerate(keys, 0 if logical == LEADER else 1):
            if key in EMPTY:
                continue
            label = f"{logical}/{key}"
            if key not in document:
                raise DraftError(f"{label}：缺少候选槽 {slot}")
            values = []
            for index, row in enumerate(decode_rows(document[key], label)):
                location = f"{label}/row {index}"
                if len(row) <= kind_index + 1 or row[kind_index] not in {"0", "1", "2"}:
                    raise DraftError(f"{location}/c{kind_index}：无效觉醒类型")
                kind = row[kind_index]
                level = 0 if kind == "0" else _integer(row[kind_index + 1], f"{location}/c{kind_index + 1}")
                values.append((row[0], kind, level, location))
            yield slot, values


def _selected(values, level):
    return [name for name, kind, target, _ in values
            if kind == "0" or kind == "1" and level == target or kind == "2" and level >= target]


def preview_character_awake(character_id, client, *, level, learned_nodes, awake_levels, evolution_level):
    """Preview an explicit saved state using final client leaves. Stats exclude equipment and EX."""
    cid = str(character_id)
    char, nodes = candidate_board(client, cid)
    learned = set(map(str, learned_nodes))
    awake = {str(nid): _integer(value, f"mana_node/{cid}/{nid}/awake_level", 0, 1)
             for nid, value in awake_levels.items()}
    if unknown := (learned - nodes.keys()) | (awake.keys() - learned):
        raise DraftError(f"mana_node/{cid}：未知或未学的觉醒节点 {sorted(unknown)}")
    evolution = _integer(evolution_level, f"character/{cid}/evolution_level", 0, 2)
    skill_awake = max((awake.get(nid, 0) for nid in learned if nodes[nid].effect == "2"), default=0)
    same_stage = [nodes[nid] for nid in learned if awake.get(nid, 0) == skill_awake]
    skill_tier = str(1 + skill_awake + sum(node.effect == "2" for node in same_stage))
    skill_level = 1 + sum(node.effect == "1" for node in same_stage)
    selected_skill = skill_rows(client, char, (skill_tier,))[skill_tier]
    large = sum(nodes[nid].board == "1" and nodes[nid].pedestal == "2" and awake.get(nid, 0) > 0
                for nid in learned)
    status = table(client, T.STATUS).get(cid)
    growth = rows(status, f"character_status/{cid}") if status is not None else {}
    hp, atk = map(int, one_row(growth.get(str(level)), 2, f"character_status/{cid}/{level}"))
    if evolution:
        atk1, hp1, atk2, hp2 = map(int, one_row(table(client, EVOLUTION_STATUS).get(char[2]), 4,
                                                f"evolution_status/{char[2]}"))
        hp += hp1 + (hp2 if evolution == 2 else 0)
        atk += atk1 + (atk2 if evolution == 2 else 0)
    status = table(client, T.AWAKE).get(cid)
    hp_plus, atk_plus = map(int, one_row(status, 2, f"character_awake_status/{cid}")) if status else (0, 0)
    levels_by_slot = {0: max(0, evolution - 1)}
    for nid in learned:
        node = nodes[nid]
        if node.effect == "0":
            levels_by_slot[node.slot] = max(awake.get(nid, 0), levels_by_slot.get(node.slot, 0))
    return {
        "hp": hp + hp_plus * large, "atk": atk + atk_plus * large, "awakedLargeNodes": large,
        "evolutionLevel": evolution, "evolutionMaterialLevel": min(evolution, 1),
        "skill": {"key": char[8], "tier": skill_tier, "level": skill_level, "name": selected_skill[0],
                  "description": selected_skill[1], "program": selected_skill[7]},
        "abilities": {slot: _selected(values, levels_by_slot[slot])
                      for slot, values in ability_rows(client, char) if slot in levels_by_slot},
    }
