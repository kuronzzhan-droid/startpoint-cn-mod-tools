"""Compile rewards for an attached native stage leaf."""
from __future__ import annotations

from decimal import InvalidOperation

from wf.rules.catalog import result
from wf.view.base149 import join

from . import schema as s
from .links import reward_window
from .scene_server_projection import (CLEAR, EMPTY, ITEM, RARE, SCORE, STAGE_AMOUNTS, STAGE_REFS,
                                      clear_reward, number, reward, stage_reward_columns,
                                      stage_settlement)
from .scene_types import AQ

RULE = "boss.stage-rewards"
QUESTS = {**s.QUEST_TABLES, "advent": AQ}
MIRRORS = {"boss_battle": "assets/boss_battle_quest_cnmod.json",
           "hard_multi": "assets/hard_multi_event_quest.json",
           "practice": "assets/practice_quest.json", "advent": "assets/advent_event_quest.json"}
GROUPS = {"score": (SCORE, "score_reward"), "rare": (RARE, "rare_score_reward")}
BATTLE_COLUMNS = {"practice": 50, "hard_multi": 50, "advent": 52}
ITEM_ROSTERS = {0: (ITEM, "assets/item_ids.json"), 1: (s.EQUIPMENT, "assets/equipment_ids.json"),
                2: ("master/character/character.orderedmap", "assets/character.json")}
RANK_ROSTERS = {0: "assets/item_ids_rank_p5b.json", 2: "assets/character_rank_p5b.json"}
COMMON_KINDS = {0, 4, 5, 6, 7}
CLEAR_REFS = ("clearRewardId", "sPlusRewardId")


def _id(value):
    if not isinstance(value, str) or not value.isascii() or not value.isdecimal():
        raise ValueError("ID 必须是正整数字符串")
    parsed = number(value)
    if not parsed or str(parsed) != value:
        raise ValueError("ID 必须是无前导零的正整数字符串")
    return value


def _row(text, columns):
    parsed = s.parse_rows(text) if isinstance(text, str) else []
    if len(parsed) != 1 or len(parsed[0]) < columns:
        raise ValueError(f"需要至少 {columns} 列的单行原生 CSV")
    return parsed[0]


def require_reward_item(inputs, kind, identity):
    client, server = ITEM_ROSTERS[kind]
    registry = inputs.server(server)
    server_key = str(identity) if isinstance(registry, dict) else identity
    known = server_key in registry
    if not known and kind in RANK_ROSTERS:
        known = server_key in inputs.server(RANK_ROSTERS[kind], required=False)
    if not known or not isinstance(s.get_leaf(inputs.table(client), (str(identity),)), str):
        raise ValueError(f"奖励对象缺少客户端或服务端登记：type={kind}, id={identity}")


def _grant(inputs, entry, kind, element, item_ids):
    identity = entry.get("id")
    if kind in ITEM_ROSTERS:
        require_reward_item(inputs, kind, identity)
        if kind == 0:
            item_ids.add(identity)
    elif kind in (6, 7):
        grade = "1" if kind == 6 else "2"
        # Server quest.js maps player elements to the native enemy element order.
        enemy_element = (3, 0, 1, 2, 5, 4)[element]
        mapping = inputs.server("assets/reward_element_map.json")
        try:
            item = int(mapping[grade][str(identity)][str(enemy_element)][0][0])
        except (KeyError, TypeError, IndexError, ValueError):
            raise ValueError(f"奖励缺少元素掉落映射：type={kind}, id={identity}") from None
        require_reward_item(inputs, 0, item)
        item_ids.add(item)
    elif kind not in (3, 4, 5):
        raise ValueError(f"服务端未实现奖励类型 {kind}")
    if kind != 2 and "count" not in entry:
        raise ValueError("奖励缺少数量")


def _entries(rows, rare):
    positions = sorted(rows, key=lambda value: int(_id(value)))
    if rare and positions != [str(i) for i in range(1, len(positions) + 1)]:
        raise ValueError("稀有池叶键必须从 1 连续编号，结算返回池内序号")
    values = [((position,), _row(rows[position], 6 if rare else 8)) for position in positions]
    return positions, reward(values, rare=rare, native=True) if values else []


def _group(inputs, spec, name, key, bound):
    from .stage_draft import ServerEdit, TableEdit, server_key_sha256

    logical, filename = GROUPS[name]
    target = f"assets/{filename}_cnmod.json"
    tree = inputs.table(logical)
    document = inputs.server(target)
    previous = tree.get(key, {})
    old = document.get(key, [])
    if key in inputs.server(f"assets/{filename}.json"):
        raise ValueError(f"私有{filename} ID 已被服务端基础表占用：{key}")
    if (previous or key in document) and not bound:
        raise ValueError(f"私有{filename} ID 已存在但未归属该副本：{key}")
    if (not isinstance(previous, dict) or not isinstance(old, list) or
            bool(previous) != bool(old) or any(not isinstance(entry, dict) for entry in old)):
        raise ValueError(f"{filename} 客户端与服务端私有组前像不一致")
    candidate = spec.get(name, previous)
    if candidate is None:
        candidate = {}
    if not isinstance(candidate, dict):
        raise ValueError(f"{name} 必须为原生位置到 CSV 行的对象")

    rare = name == "rare"
    positions, checked = _entries(candidate, rare)
    old_positions, old_projection = _entries(previous, rare)
    if len(old) != len(old_positions) or (
        not rare and [entry.get("position") for entry in old] != list(map(int, old_positions))
    ):
        raise ValueError(f"{filename} 服务端前像位置不一致")
    prior = dict(zip(old_positions, zip(old, old_projection)))
    projected = []
    for position, entry in zip(positions, checked):
        before, old_entry = prior.get(position, ({}, {}))
        kept = {k: v for k, v in before.items() if k not in old_entry.keys() - entry.keys()}
        projected.append({**kept, **entry})
    table_edits = [TableEdit(logical, (key, pos), previous.get(pos), candidate.get(pos))
                   for pos in sorted(previous.keys() | candidate.keys())
                   if previous.get(pos) != candidate.get(pos)]
    server_edits = []
    if projected != old:
        server_edits.append(ServerEdit(target, key, server_key_sha256(document, key), projected,
                                       delete=not projected))
    return projected, table_edits, server_edits


def _validate_clear(inputs, identity, element, item_ids):
    if identity is None:
        return
    text = s.get_leaf(inputs.table(CLEAR), (str(identity),))
    current = inputs.server("assets/clear_reward.json").get(str(identity))
    if text is None or not isinstance(current, dict):
        raise ValueError(f"客户端或服务端缺少通关奖励 ID {identity}")
    candidate = clear_reward(_row(text, 4))
    if any(current.get(key) != value for key, value in candidate.items()):
        raise ValueError(f"通关奖励 ID {identity} 的客户端和服务端内容不一致")
    _grant(inputs, candidate, candidate["type"], element, item_ids)


def _practice_policy(spec, row, columns, before):
    if (any(row[columns[field]] not in EMPTY or before.get(field) is not None for field in STAGE_REFS)
        or any(number(row[columns[field]]) or before.get(field, 0) != 0 or spec.get(field, 0) != 0
               for field in STAGE_AMOUNTS)
        or any(spec.get(field) is not None for field in ("score", "rare", *CLEAR_REFS))
        or before.get("scoreRewardGroup") not in (None, 0)):
        raise ValueError("练习目录沿用原生零经济奖励边界")


def compile_stage(inputs, ids, spec):
    """S01 adapter. Compile atomically against the current replay candidate."""
    from .stage_draft import ServerEdit, StageDelta, TableEdit, server_key_sha256

    logical, path = None, ()
    try:
        if not isinstance(spec, dict) or spec.keys() - {"kind", "questPath", "score", "rare", *CLEAR_REFS, *STAGE_AMOUNTS}:
            raise ValueError("奖励操作包含未知字段")
        kind = spec["kind"]
        logical, target = QUESTS[kind], MIRRORS[kind]
        quest, group = _id(ids["quest"]), _id(ids["reward"])
        selected = spec.get("questPath", (quest,) if kind == "practice" else ())
        if not isinstance(selected, (list, tuple)):
            raise ValueError("questPath 必须是原生关卡叶路径")
        path = tuple(selected)
        if len(path) != {"practice": 1, "boss_battle": 3}.get(kind, 2):
            raise ValueError("需要已挂载的原生关卡叶路径")
        for part in path:
            _id(part)
        original = s.get_leaf(inputs.table(logical), path)
        columns = stage_reward_columns(kind)
        row = _row(original, max(columns.values()) + 1)
        if (path[-1] if kind == "practice" else row[0]) != quest:
            raise ValueError("客户端关卡叶与本草稿 quest ID 不一致")
        if kind in BATTLE_COLUMNS and row[BATTLE_COLUMNS[kind]] not in (("1", "2") if kind == "practice" else ("1",)):
            raise ValueError("奖励操作需要原生战斗关卡")
        if kind == "advent" and row[53] != "0":
            raise ValueError("首轮 Advent 奖励操作只接受原生单人入口")
        window = reward_window(inputs.table, kind, path, row)
        document = inputs.server(target)
        before = document.get(quest, {})
        if not isinstance(before, dict):
            raise ValueError("服务端关卡叶必须是对象")
        if kind == "boss_battle" and quest in inputs.server("assets/boss_battle_quest.json"):
            raise ValueError("草稿副本 ID 已被服务端基础表占用")
        if kind == "practice":
            _practice_policy(spec, row, columns, before)

        for field in CLEAR_REFS:
            if field in spec:
                row[columns[field]] = "(None)" if spec[field] is None else _id(spec[field])
        for field in STAGE_AMOUNTS:
            if field in spec:
                if type(spec[field]) is not int:
                    raise ValueError(f"{field} 必须是非负整数")
                row[columns[field]] = str(number(spec[field]))

        tables, servers, item_ids = [], [], set()
        score, rare = [], []
        if kind != "practice":
            index = columns["scoreRewardGroupId"]
            original_group = row[index]
            bound = original_group == group and before.get("scoreRewardGroupId") == int(group)
            if original_group not in EMPTY and original_group != group and "score" not in spec:
                raise ValueError("副本须声明私有计分组或显式解除继承的计分组")
            score, edits, mirrors = _group(inputs, spec, "score", group, bound)
            tables.extend(edits)
            servers.extend(mirrors)
            rare, edits, mirrors = _group(inputs, spec, "rare", group, bound)
            tables.extend(edits)
            servers.extend(mirrors)
            pools = {entry["id"] for entry in score if entry["type"] == 1}
            if pools != ({int(group)} if rare else set()):
                raise ValueError("计分组与私有稀有池存在悬空或未引用关系")
            if "score" in spec or score:
                row[index] = group if score else "(None)"
            elif original_group == group:
                raise ValueError("计分组未在客户端与服务端同时登记")

        settlement = stage_settlement(row, kind)
        element = settlement["element"]
        for entry in score:
            if entry["type"] == 0:
                kind_id = entry["reward_type"]
                if kind_id not in COMMON_KINDS:
                    raise ValueError(f"服务端未实现常规计分奖励类型 {kind_id}")
                _grant(inputs, entry, kind_id, element, item_ids)
        for entry in rare:
            _grant(inputs, entry, entry["type"], element, item_ids)
        for field in CLEAR_REFS:
            _validate_clear(inputs, settlement.get(field), element, item_ids)

        after = {**before, **settlement}
        for field in STAGE_REFS:
            if field not in settlement:
                after.pop(field, None)
        after.setdefault("name", row[2])
        if row != s.parse_rows(original)[0]:
            tables.append(TableEdit(logical, path, original, join(row)))
        if after != before:
            servers.append(ServerEdit(target, quest, server_key_sha256(document, quest), after))
    except (ValueError, TypeError, KeyError, IndexError, InvalidOperation) as exc:
        return StageDelta(checks=(result(RULE, "问题", str(exc), blocking=True,
                                         logical=logical, path=list(path)),))
    return StageDelta(tables=tuple(tables), servers=tuple(servers), checks=(
        result(RULE, "满足", "关卡结算和奖励引用已核对", logical=logical, path=list(path),
               questId=quest, scoreRewardGroupId=settlement.get("scoreRewardGroupId"),
               itemIds=sorted(item_ids), window=window),
    ))
