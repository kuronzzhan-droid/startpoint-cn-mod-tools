"""Compile supported awakening and skill enhancement for a formal character."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime

from .character_awake_server import (AwakeServerRequest, COST_FILE, LINK_FILE, MANA_ROUTE,
                                    UNLOCK_ASSETS, cost_values, linked_slots)
from .character_awake_state import ability_rows, candidate_board, decode_rows, one_row, skill_rows, table
from .character_mana import DATE_FORMAT, INT_MAX, NONE, _integer
from .clone_tables import T, leaf, rows
from .drafts import DraftError
from .ids import canonical

AWAKE_COST = "master/mana_board/mana_node_awake.orderedmap"
AWAKE_EVENT = "master/mission/character_awake_event.orderedmap"
AWAKE_MISSION = "master/mission/character_awake_mission.orderedmap"
AWAKE_REWARD = "master/mission/character_awake_mission_reward.orderedmap"
UPSKILL_TEXT = "master/mana_board/upskill_text.orderedmap"
BUNDLED_UPSKILL_TEXT = "master/mana_board/upskill_text_iosbundled.orderedmap"


def _skill_levels(cid, nodes, awake_level):
    evolution_nodes = [node.id for node in nodes.values() if node.effect == "2"]
    if len(evolution_nodes) > 1 or (awake_level and not evolution_nodes):
        raise AwakeServerRequest(f"mana_node/{cid}/1/field5",
                                 f"觉醒需要唯一的技能进化节点，当前为 {evolution_nodes}", MANA_ROUTE)
    if not evolution_nodes:
        return ["1"]
    return ["1", "2", "3"] if awake_level else ["1", "2"]


def _awake_level(cid, value):
    level = _integer(value, f"character_awake_status/{cid}/level", 0)
    if level > 1:
        raise AwakeServerRequest(f"character_awake_status/{cid}/level", "现行任务奖励与客户端进化状态仅核实觉醒 1 级",
                                 *UNLOCK_ASSETS, MANA_ROUTE)
    return level


def required_skill_levels(character_id, client, *, awake_level=0):
    """Determine the C05 action_skill evolution keys before compiling its tiers."""
    cid = canonical("mana_node", character_id)
    _, nodes = candidate_board(client, cid)
    return _skill_levels(cid, nodes, _awake_level(cid, awake_level))


def _check_unlock(client, server, cid):
    event_location = f"character_awake_event/{cid}"
    raw = table(client, AWAKE_EVENT).get(cid)
    if raw is None or server is None or not server.unlocks:
        raise AwakeServerRequest(event_location, "缺少客户端活动或同角色的一板觉醒任务和 1 级奖励",
                                 AWAKE_EVENT, *UNLOCK_ASSETS)
    start, end = one_row(raw, 2, event_location)
    try:
        start_date = datetime.strptime(start, DATE_FORMAT)
        if end != NONE and datetime.strptime(end, DATE_FORMAT) < start_date:
            raise ValueError
    except ValueError as exc:
        raise DraftError(f"{event_location}：觉醒开放时间无效") from exc
    missions = table(client, AWAKE_MISSION)
    rewards = table(client, AWAKE_REWARD)
    for mission, stage, level in server.unlocks:
        target = f"character_awake_mission_reward/{mission}/{stage}"
        if level != 1 or mission not in missions or mission not in rewards:
            raise AwakeServerRequest(target, "服务端奖励与客户端任务或觉醒等级不一致",
                                     AWAKE_MISSION, AWAKE_REWARD, *UNLOCK_ASSETS)
        reward = rows(rewards[mission], AWAKE_REWARD).get(stage)
        # The shared reward parser consumes the first six columns for unlocks.
        values = [] if reward is None else _reward_prefix(reward, target)
        if values != ["0", cid, "1", "1"]:
            raise AwakeServerRequest(target, "客户端奖励未解锁同角色的一板觉醒 1 级",
                                     AWAKE_REWARD, *UNLOCK_ASSETS)
    return [f"{mission}/{stage}" for mission, stage, _ in server.unlocks]


def _reward_prefix(raw, label):
    values = decode_rows(raw, label)
    return values[0][1:5] if len(values) == 1 and len(values[0]) >= 6 else []


def _check_ability_levels(client, char, nodes, awake_level):
    awake_slots = {node.slot for node in nodes.values() if node.effect == "0"}
    linked = set()
    for slot, values in ability_rows(client, char):
        for _, kind, level, location in values:
            if kind == "0":
                continue
            if level > awake_level or (awake_level and slot and slot not in awake_slots):
                raise AwakeServerRequest(location,
                                         f"槽 {slot} 需要可到达的觉醒等级，当前规则无法应用该行",
                                         *UNLOCK_ASSETS, MANA_ROUTE)
            if awake_level and slot >= 4 and (level > 0 or kind == "1"):
                linked.add(slot)
    return linked


def _board_costs(client, server, cid, rarity, nodes):
    native = table(client, AWAKE_COST).get(rarity)
    native_slots = rows(native, AWAKE_COST) if native is not None else {}
    result = {}
    for node in nodes.values():
        if node.board != "1":
            continue
        location = f"mana_node_awake/{cid}/1/{node.id}/{rarity}/{node.slot}/{node.pedestal}"
        slot = str(node.slot)
        by_pedestal = rows(native_slots[slot], AWAKE_COST) if slot in native_slots else {}
        native_row = by_pedestal.get(node.pedestal)
        server_rows = server.costs.get(rarity, {}).get(slot, {}).get(node.pedestal)
        if native_row is None or not server_rows:
            raise AwakeServerRequest(location, "客户端或服务端缺少星级、槽和底座对应的共用成本", AWAKE_COST, COST_FILE)
        expected = cost_values(one_row(native_row, 3, location), location)
        actual = cost_values(server_rows[0], f"{COST_FILE}/{rarity}/{slot}/{node.pedestal}")
        if expected != actual:
            raise AwakeServerRequest(location, f"客户端成本 {expected} 与整合服成本 {actual} 不同",
                                     AWAKE_COST, COST_FILE)
        result[node.id] = expected
    return result


def _upskill_rows(client, cid, code, upskill, texts):
    if upskill is None:
        if texts:
            raise DraftError(f"upskill_text/{cid}：私有文案需要 upskill 引用")
        return {}
    if not isinstance(upskill, Mapping) or set(upskill) != {"skillEvolution", "skillLevel"}:
        raise DraftError(f"upskill/{cid}：需要 skillEvolution 和 skillLevel 两组文案键")
    if not isinstance(texts, Mapping):
        raise DraftError(f"upskill_text/{cid}：需要私有文案键到正文的对象")
    shared = table(client, BUNDLED_UPSKILL_TEXT) | table(client, UPSKILL_TEXT)
    cells, used, additions = [], set(), {}
    for field in ("skillEvolution", "skillLevel"):
        keys = upskill[field]
        if not isinstance(keys, (tuple, list)) or len(keys) > 6:
            raise DraftError(f"upskill/{cid}/{field}：最多六个原生文案键")
        for i, key in enumerate(keys, 1):
            location = f"upskill/{cid}/{field}/{i}"
            if key != NONE:
                try:
                    if not isinstance(key, str):
                        raise DraftError("non-string key")
                    canonical("string_id", key)
                except DraftError as exc:
                    raise DraftError(f"{location}：需要原生文案键") from exc
                if key in texts:
                    if key in shared or not key.startswith(code + "_"):
                        raise DraftError(f"{UPSKILL_TEXT}/{key}：私有键须以角色 code 加下划线开头且未占用")
                    value = texts[key]
                    if not isinstance(value, str) or not value.strip() or any(c in value for c in "\r\x00"):
                        raise DraftError(f"{UPSKILL_TEXT}/{key}：需要有效正文")
                    additions[key] = leaf([[value]])
                    used.add(key)
                elif key not in shared or not one_row(shared[key], 1, location)[0].strip():
                    raise DraftError(f"{location}：缺少 upskill_text 文案键 {key}")
            cells.append(key)
        cells.extend([NONE] * (6 - len(keys)))
    if unused := texts.keys() - used:
        raise DraftError(f"upskill_text/{cid}：未使用的键 {sorted(unused, key=str)}")
    return {T.UPSKILL: {cid: leaf([cells])}, **({UPSKILL_TEXT: additions} if additions else {})}


def build_character_awake(character_id, client, *, awake=None, upskill=None, upskill_text=None,
                          server=None, expected_costs=None):
    """Return C04 leaves, C03 node costs and material states for one final candidate.

    Awake None selects an ordinary character. An enabled request supplies
    level, hpPerLargeNode and atkPerLargeNode. It requires approved effective
    event/mission and server data. C06 supplies bound rows, C07 the final skill text.
    expected_costs optionally asserts selected per-node costs against the shared rule.
    """
    cid = canonical("mana_node", character_id)
    char, nodes = candidate_board(client, cid)
    if awake is not None and (not isinstance(awake, Mapping)
                              or set(awake) != {"level", "hpPerLargeNode", "atkPerLargeNode"}):
        raise DraftError(f"character_awake_status/{cid}：需要 level、hpPerLargeNode 和 atkPerLargeNode")
    level = 0 if awake is None else _awake_level(cid, awake["level"])
    if awake is not None and level == 0:
        raise DraftError(f"character_awake_status/{cid}/level：可觉醒角色需要正等级")
    levels = _skill_levels(cid, nodes, level)
    linked = _check_ability_levels(client, char, nodes, level)
    skill_rows(client, char, levels)
    additions = _upskill_rows(client, cid, char[0], upskill, {} if upskill_text is None else upskill_text)
    costs, unlocks = {}, []
    if level:
        unlocks = _check_unlock(client, server, cid)
        recorded = linked_slots(server, cid)
        if recorded != linked:
            raise AwakeServerRequest(f"{LINK_FILE}/{cid}/linked_mana_node_slots",
                                     f"候选二板槽 {sorted(linked)} 与整合服整板同步槽 {sorted(recorded)} 不同",
                                     LINK_FILE)
        costs = _board_costs(client, server, cid, char[2], nodes)
        max_large = sum(node.board == "1" and node.pedestal == "2" for node in nodes.values())
        cap = INT_MAX // max(1, max_large)
        label = f"character_awake_status/{cid}"
        hp = _integer(awake["hpPerLargeNode"], label + "/c0", 0, cap)
        atk = _integer(awake["atkPerLargeNode"], label + "/c1", 0, cap)
        additions[T.AWAKE] = {cid: leaf([[str(hp), str(atk)]])}
    elif (cid in table(client, AWAKE_EVENT) or cid in table(client, T.AWAKE)
          or server is not None and (server.unlocks or server.links)):
        raise AwakeServerRequest(f"character_awake_status/{cid}", "无觉醒声明与有效觉醒配置冲突",
                                 AWAKE_EVENT, *UNLOCK_ASSETS, LINK_FILE)

    if expected_costs is not None:
        if not isinstance(expected_costs, Mapping):
            raise DraftError(f"mana_node_awake/{cid}：成本断言需要节点到成本的对象")
        for node_id, cost in expected_costs.items():
            if costs.get(str(node_id)) != cost or str(node_id) not in costs:
                raise AwakeServerRequest(f"mana_node_awake/{cid}/1/{node_id}",
                                         "请求成本无法由现行一板共用觉醒规则表达", AWAKE_COST, COST_FILE)

    for logical, entries in additions.items():
        if collision := table(client, logical).keys() & entries.keys():
            raise DraftError(f"{logical}：目标键已占用 {sorted(collision)}")
    return {"additions": additions, "requiredLevels": levels, "awakeCosts": costs,
            "unlockMissions": unlocks, "linkedAbilitySlots": sorted(linked),
            "evolutionMaterialLevels": [0, 1]}
