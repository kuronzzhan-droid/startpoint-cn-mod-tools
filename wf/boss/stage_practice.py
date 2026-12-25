"""Attach an independently compiled encounter to a native practice folder."""
from __future__ import annotations

from decimal import InvalidOperation

from wf.rules.catalog import result
from wf.view.base149 import join

from . import schema as s
from .identity import safe_id
from .links import practice_folder, reward_window
from .scene_server_projection import STAGE_REFS, number, stage_reward_columns
from .server_parameters import PRACTICE_QUEST_MIRROR, practice_server_entry
from .stage_draft import ServerEdit, StageDelta, TableEdit, server_key_sha256
from .stage_encounter import encounter_quest_values

PRACTICE = s.QUEST_TABLES["practice"]
RULE = "boss.stage-practice"
CATEGORY = 15
SPEC_FIELDS = {"folderId", "sourceQuestId", "name"}
COLUMNS = s.QUEST_COLUMNS["practice"]


def latest_practice(checks):
    return next((check for check in reversed(checks)
                 if check["rule"] == RULE and not check["blocking"]), None)


def _identity(value):
    if not isinstance(value, str):
        raise ValueError("练习 ID 必须是正整数字符串")
    safe_id("stage:" + value)
    return value


def _display_order(table, folder, quest):
    # The original scene compares c1 descending. The offset from the native
    # maximum is distinct even when two drafts are compiled on the same base.
    highest = max((int(row[1]) for path, row in s.rows_at(table, ())
                   if path != (quest,) and s.cell(row, 0) == folder), default=0)
    return number(highest + int(quest))


def _template(text):
    rows = s.parse_rows(text) if isinstance(text, str) else []
    if len(rows) != 1 or len(rows[0]) < 127 or rows[0][50] not in ("1", "2"):
        raise ValueError("入口资格缺失：需要一行原生练习战斗模板")
    row = rows[0]
    if (not row[6] or not all(s.present(row[column]) for column in (3, COLUMNS["bgm"]))
            or not number(row[COLUMNS["time_limit"]])):
        raise ValueError("入口资格缺失：模板需要缩略图、结束日期标记、BGM 和正数时限")
    if any(s.present(row[column]) for column in (56, 119)):
        raise ValueError("入口资格缺失：道具入场或固定编队模板需要单独的开局投影")
    return row


def compile_stage(inputs, ids, spec):
    """Use the native entrance template for metadata and the draft for battle identity."""
    code, logical, path = "identity", PRACTICE, ()
    try:
        quest = _identity(ids["quest"])
        path = (quest,)
        if not isinstance(spec, dict) or spec.keys() - SPEC_FIELDS:
            raise ValueError("练习入口只接收 folderId、sourceQuestId、name；quest ID 由草稿分配")
        previous = latest_practice(inputs.checks)
        table = inputs.table(PRACTICE)
        server = inputs.server(PRACTICE_QUEST_MIRROR)
        if not isinstance(server, dict):
            raise ValueError(f"练习镜像需要按 quest ID 索引的对象：{PRACTICE_QUEST_MIRROR}")
        before = table.get(quest)
        if previous is None and (quest in table or quest in server):
            raise ValueError(f"练习 quest ID 已被占用：{quest}")
        if previous is not None and (previous["questId"] != quest or
                                     not isinstance(before, str) or not isinstance(server.get(quest), dict)):
            raise ValueError(f"练习入口与草稿身份或前像不一致：{quest}")

        code, logical, path = "folder", s.PRACTICE_FOLDER, ()
        folder = _identity(spec.get("folderId"))
        path = (folder,)
        folder_row = practice_folder(inputs.table, folder)

        code, logical, path = "eligibility", PRACTICE, (quest,)
        encounter = encounter_quest_values(inputs, ids)
        if not isinstance(s.get_leaf(inputs.table(s.FIELD_DATA), (encounter["fieldData"],)), str):
            raise ValueError("入口资格缺失：草稿场域尚未编译")
        name = spec.get("name")
        if (not isinstance(name, str) or not name.strip()
                or any(char in name for char in ("\r", "\n", "\0"))):
            raise ValueError("入口资格缺失：需要单行关卡名称")

        source = _identity(spec.get("sourceQuestId"))
        path = (source,)
        if source == quest:
            raise ValueError("练习入口模板必须引用既有原生叶")
        row = _template(table.get(source))
        order = _display_order(table, folder, quest)
        row[:3] = [folder, str(order), name]
        row[COLUMNS["level"]] = str(encounter["level"])
        row[COLUMNS["recommended_element"]] = str(encounter["recommendedElement"])
        row[COLUMNS["field_data"]] = encounter["fieldData"]
        row[COLUMNS["stamina"]] = "0"
        # Practice economy follows S05. The template supplies no new rewards.
        row[89:98] = ["0"] * 9  # Rank item counts and four base reward amounts.
        row[121] = "0"  # battle_max_mana_reward
        for field, column in stage_reward_columns("practice").items():
            if field in STAGE_REFS:
                row[column] = "(None)"
        window = reward_window(inputs.table, "practice", (quest,), row)
        data = practice_server_entry(row)
    except (ValueError, TypeError, KeyError, IndexError, InvalidOperation) as exc:
        return StageDelta(checks=(result(RULE, "问题", str(exc), blocking=True, code=code,
                                         logical=logical, path=list(path)),))

    after = join(row)
    return StageDelta(
        tables=(TableEdit(PRACTICE, (quest,), before, after),) if before != after else (),
        servers=(ServerEdit(PRACTICE_QUEST_MIRROR, quest, server_key_sha256(server, quest), data),)
        if data != server.get(quest) else (),
        checks=(result(RULE, "满足", "练习目录、单人入口与零奖励镜像已核对",
                       logical=PRACTICE, path=[quest], questId=quest, selector=f"practice:{quest}",
                       category=CATEGORY, folderName=folder_row[0], folderThumbnail=folder_row[1],
                       displayOrder=order, fieldData=encounter["fieldData"], level=encounter["level"],
                       recommendedElement=encounter["recommendedElement"], window=window,
                       spec={"folderId": folder, "sourceQuestId": source, "name": name}),),
    )
