"""Attach an independent stage to a native single-player Advent difficulty."""
from __future__ import annotations

from decimal import InvalidOperation

from wf.rules.catalog import result
from wf.view.base149 import join

from . import schema as s
from .links import reward_window
from .scene_server_projection import STAGE_REFS, stage_reward_columns, stage_settlement
from .scene_types import (ADVENT_SINGLE_CATEGORY, AE, AQ, CAS, EVENT_LIST, advent_quest_path,
                          parse_jst_datetime, validate_event_code, validate_row_dates)
from .stage_activity_economy import continue_edits, max_continue, shop_binding
from .stage_draft import ServerEdit, StageDelta, TableEdit, server_key_sha256
from .stage_encounter import encounter_quest_values, latest_encounter
from .stage_encounter_slots import native_row
from .stage_rewards import MIRRORS

RULE = "boss.stage-activity"
MIRROR = MIRRORS["advent"]
FIELDS = {"eventId", "sourceTier", "name", "availableFrom", "availableUntil"}


def latest_activity(checks):
    return next((check for check in reversed(checks)
                 if check["rule"] == RULE and not check["blocking"]), None)


def _event_list(table, event):
    text = s.get_leaf(table(AE), (event,))
    row = native_row(text, f"{AE}/{event}", minimum=27)
    code = validate_event_code(row[0])
    if issues := validate_row_dates(AE, (event,), row):
        raise ValueError("; ".join(issues))
    matches = [path[0] for path, row in s.rows_at(table(EVENT_LIST), ())
               if len(path) == 1 and row[:2] == ["0", event]]
    if len(matches) != 1:
        raise ValueError(f"event_list 缺少唯一 Advent 目录映射：{event}")
    return matches[0], code


def _single_row(text, path):
    row = native_row(text, f"{AQ}/{'/'.join(path)}", minimum=132)
    if advent_quest_path(row[0]) != path:
        raise ValueError(f"Advent 活动前缀、难度和 quest ID 不一致：{'/'.join(path)}")
    if row[52:54] != ["1", "0"]:
        raise ValueError(f"Advent 挂载需要原生单人战斗叶：{'/'.join(path)}")
    return row


def eligible_difficulties(table, event, *, at):
    """Date-eligible single battles in native difficulty order, before player-specific gates."""
    at = parse_jst_datetime(at, "Advent 查阅时间")
    _event_list(table, event)
    entries = []
    for tier, text in sorted(table(AQ).get(event, {}).items(), key=lambda entry: int(entry[0])):
        row = native_row(text, f"{AQ}/{event}/{tier}", minimum=132)
        if row[52:54] != ["1", "0"]:
            continue
        path = event, tier
        row = _single_row(text, path)
        window = reward_window(table, "advent", path, row)
        start, end = (parse_jst_datetime(window[key], key) if window[key] else None
                      for key in ("start", "end"))
        if at >= start and (end is None or at < end):
            entries.append(row[0])
    return entries


def _quest_row(row, quest, values, spec, *, attached):
    if not attached:
        # Earned reward identities belong to the source quest. S05 binds the
        # independent quest's actual score, rare and clear rewards separately.
        columns = stage_reward_columns("advent")
        for field in STAGE_REFS:
            row[columns[field]] = "(None)"
    row[0], row[78], row[112], row[115] = (
        quest, str(values["recommendedElement"]), str(values["level"]), values["fieldData"])
    if "name" in spec:
        if not isinstance(spec["name"], str) or not spec["name"].strip() or any(
                char in spec["name"] for char in "\x00\r\n"):
            raise ValueError("Advent 难度名称必须是非空单行文本")
        row[2] = spec["name"]
    for field, column in (("availableFrom", 5), ("availableUntil", 6)):
        if field in spec:
            value = "(None)" if field == "availableUntil" and spec[field] is None else spec[field]
            parse_jst_datetime(value, field, allow_none=column == 6)
            row[column] = value
    return row


def compile_stage(inputs, ids, spec):
    location = AQ
    path = ()
    try:
        if not isinstance(spec, dict) or spec.keys() - FIELDS:
            raise ValueError("Advent 挂载包含未知字段")
        event, source_tier = spec["eventId"], spec["sourceTier"]
        quest = ids["quest"]
        if not isinstance(event, str):
            raise ValueError("Advent eventId 必须是既有活动 ID 字符串")
        path = advent_quest_path(quest, expected_event=event)
        if not isinstance(source_tier, str) or source_tier not in inputs.table(AQ).get(event, {}):
            raise ValueError(f"既有活动缺少来源难度：{event}/{source_tier}")
        source_path = event, source_tier
        source = _single_row(s.get_leaf(inputs.table(AQ), source_path), source_path)

        location = EVENT_LIST
        list_id, code = _event_list(inputs.table, event)
        location = AQ
        values = encounter_quest_values(inputs, ids)
        if latest_encounter(inputs.checks)["cooperative"]:
            raise ValueError("Advent 首轮仅挂载独立单人遭遇")
        if quest in inputs.table(s.QUEST_TABLES["practice"]):
            raise ValueError(f"练习关已使用当前 quest ID：{quest}")
        if not isinstance(inputs.table(s.FIELD_DATA).get(values["fieldData"]), str):
            raise ValueError("Advent 挂载缺少草稿专用 field_data")

        previous = latest_activity(inputs.checks)
        attached = previous is not None
        before = s.get_leaf(inputs.table(AQ), path)
        location = MIRROR
        mirror = inputs.server(MIRROR)
        if not attached and (before is not None or quest in mirror or any(
                native[0] == quest for _, native in s.rows_at(inputs.table(AQ), ()) if native)):
            raise ValueError(f"Advent 难度或 quest ID 已占用：{'/'.join(path)} ({quest})")
        if not isinstance(mirror.get(source[0]), dict) or "rankPointReward" not in mirror[source[0]]:
            raise ValueError(f"缺少活动单人来源任务的服务端映射：{source[0]}")
        if attached and (previous["questPath"] != list(path) or previous["sourceTier"] != source_tier
                         or not isinstance(mirror.get(quest), dict)):
            raise ValueError("Advent 活动、来源难度或同号服务端镜像发生漂移")
        location = AQ
        row = _quest_row(_single_row(before, path) if attached else source.copy(),
                         quest, values, spec, attached=attached)
        window = reward_window(inputs.table, "advent", path, row)
        maximum = max_continue(row)
        after = {**mirror.get(quest, {}), **stage_settlement(row, "advent"), "name": row[2],
                 "eventId": int(event), "startTime": window["start"]}
        if window["end"] is None:
            after.pop("endTime", None)
        else:
            after["endTime"] = window["end"]
        if maximum is not None:
            after["maxContinueCount"] = maximum
        location = "assets/event_item_shop_id_map.json"
        shop = shop_binding(inputs, event)
        location = CAS
        continues, continue_servers, cost = continue_edits(inputs, quest, source[0], maximum, attached=attached)
        quest_edit = TableEdit(AQ, path, before, join(row))
        mirror_edit = ServerEdit(MIRROR, quest, server_key_sha256(mirror, quest), after)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, InvalidOperation) as exc:
        return StageDelta(checks=(result(RULE, "问题", str(exc), blocking=True,
                                         logical=location, path=list(path)),))
    return StageDelta(tables=(quest_edit, *continues), servers=(mirror_edit, *continue_servers),
                      checks=(result(RULE, "满足", "活动目录、单人关卡和服务端镜像已核对",
                                     logical=AQ, path=list(path), questPath=list(path), eventId=event,
                                     eventCode=code, eventListId=list_id, sourceTier=source_tier, name=row[2],
                                     questId=quest, category=ADVENT_SINGLE_CATEGORY,
                                     selector=f"advent_event:{event}/{path[-1]}",
                                     window=window, shop=shop, continueCost=cost,
                                     maxContinueCount=maximum, **values),))
