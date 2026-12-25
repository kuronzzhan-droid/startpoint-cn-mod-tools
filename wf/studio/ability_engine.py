"""In-memory, assertion-first ability edits with lossless orderedmap leaves."""
from __future__ import annotations

import copy

import wf_client_legality
import wf_describe
import wf_quest_lib as codec
from wf.balance.engine import _assert_equal, _edit_rows
from wf.balance.ownership import CHARACTER, check_owner
from wf.balance.rows import TABLES, WIDTHS, column_index, join_leaf, split_leaf, unison_eligible
from wf.caps.facts import table_signals
from wf.rules.catalog import result
from wf.text.edit import _encode

from . import perf


def owner_index(view):
    """Ownership index of the view's current character table (memoized by its bytes)."""
    return perf.owners(view)


class EditState:
    """A disposable overlay; no method writes the input view or a table file."""

    def __init__(self, source):
        # StudioSource: read through its raw cache instead of reopening the patch ZIPs.
        self.view = perf.view_for(source)
        self.clone_text_cid = getattr(source, "_clone_text_cid", None)
        self.original = {}
        self.client = {}
        self.changes = []
        self.checks = []
        self.servers = {}
        self.server_original = {}
        self.registry = perf.registry()

    def clone(self):
        """Independent overlay with the same inputs and edits (inputs and leaves are immutable)."""
        other = EditState.__new__(EditState)
        other.view, other.registry = self.view, self.registry
        other.clone_text_cid = self.clone_text_cid
        other.original, other.client = dict(self.original), dict(self.client)
        other.servers, other.server_original = dict(self.servers), dict(self.server_original)
        other.changes, other.checks = list(self.changes), list(self.checks)
        return other

    def read_raw(self, logical):
        if logical not in self.original:
            self.original[logical] = self.view.read_raw(logical)[0]
        return self.client.get(logical, self.original[logical]), "draft-memory"

    def table(self, logical):
        """A mutable parse of the current table.

        View tables come from the shared parse cache (structural copy); tables this overlay
        already rewrote are parsed directly, so intermediate edit states never fill the cache.
        """
        raw = self.read_raw(logical)[0]
        if logical in self.client:
            return codec.parse_node(raw)
        return perf.parsed(raw)

    def write_table(self, logical, table):
        raw = self.read_raw(logical)[0]
        self.client[logical] = _encode(raw, codec.parse_node(raw), table)
        _assert_equal(codec.parse_node(self.client[logical]), table, logical + " encoded roundtrip")

    def character(self, cid):
        table = self.table(CHARACTER)
        if cid not in table:
            raise ValueError(f"角色 {cid} 不在当前视图")
        rows = split_leaf(table[cid], "character")
        if len(rows) != 1 or len(rows[0]) < 25:
            raise ValueError(f"character/{cid}: 不能确定能力槽归属")
        return rows[0]

    def validate_rows(self, table, key, leaf):
        if table not in {*WIDTHS, "action_skill"}:
            return
        if table in WIDTHS:
            list(table_signals(TABLES[table], (key,), leaf, registry=self.registry))
        for index, row in enumerate(split_leaf(leaf, table)):
            problems = wf_client_legality.client_legality_problems(table, row)
            if problems:
                raise ValueError(f"问题: {table}/{key}/{index}: {'; '.join(problems)}")


def _skill_structure(state, cid, operation, document, owners):
    """A skill row is one tier leaf; structural edits shift the numbered tiers."""
    key, kind, level = operation["key"], operation["op"], operation["level"]
    node = document[key]
    levels = sorted(node, key=int)
    if levels != [str(i + 1) for i in range(len(levels))]:
        raise ValueError("action_skill structural editing requires contiguous tiers starting at 1")
    _assert_equal(operation["row_count"], len(levels), "action_skill tier count")
    _assert_equal(operation["row"], 0, "action_skill tier row")
    rows = [split_leaf(node[tier], "action_skill") for tier in levels]
    if any(len(items) != 1 for items in rows):
        raise ValueError("action_skill 每档必须是单行叶")
    records = [items[0] for items in rows]
    index = int(level) - 1
    if kind == "insert_row":
        if len(records) >= 3 or index > len(records):
            raise ValueError("action_skill 插入位置越界或已达三档上限")
        incoming = _new_rows(operation, [operation["cells"]])[0]
        if len(incoming) != len(records[0]):
            raise ValueError("action_skill 插入档位列数必须与现有档位相同")
        state.validate_rows("action_skill", f"{key}/{level}", join_leaf("", [incoming]))
        records.insert(index, incoming)
    else:
        if index >= len(records):
            raise ValueError("action_skill source tier does not exist")
        for column, cell in _whole_row(operation, records[index]):
            _assert_equal(cell["new"], None if kind == "delete_row" else records[index][column],
                          f"action_skill structural new c{column}")
        if kind == "delete_row":
            if len(records) == 1:
                raise ValueError("cannot remove every action_skill tier")
            records.pop(index)
        else:
            target = operation["to_row"]
            if target >= len(records) or target == index:
                raise ValueError("action_skill move target is out of range or unchanged")
            records.insert(target, records.pop(index))
            state.checks.append(result("ability.row-order", "待验证", "技能档位顺序已改变；请核对技能等级与能量"))
    if kind in {"insert_row", "delete_row", "move_row"}:  # a move re-points every tier reference too
        from .ability_references import tier_reference_check
        state.checks.append(tier_reference_check(state, key, owners, len(levels), len(records), kind))
    document[key] = {str(i + 1): join_leaf(node.get(str(i + 1), node[levels[-1]]), [record])
                     for i, record in enumerate(records)}
    state.write_table(TABLES["action_skill"], document)
    state.changes.append({**operation, "owners": owners, "character": cid,
                          "structure": "action_skill_tiers"})


def _whole_row(operation, row, *, insert=False):
    cells = operation["cells"]
    mapped = [(column_index(operation["table"], cell["column"],
                            operation.get("column_space", "ability")), cell) for cell in cells]
    if len(mapped) != len(row) or {col for col, _ in mapped} != set(range(len(row))):
        raise ValueError(f"structural edit must assert all {len(row)} cells")
    for column, cell in mapped:
        _assert_equal(cell["old"], None if insert else row[column], f"whole-row c{column}")
    return mapped


def _new_rows(operation, assertions):
    width = WIDTHS.get(operation["table"])
    rows = []
    for cells in assertions:
        size = width or len(cells)
        row = [""] * size
        op = {**operation, "cells": cells}
        for column, cell in _whole_row(op, row, insert=True):
            if not isinstance(cell["new"], str):
                raise ValueError("new row cells must have string new values")
            row[column] = cell["new"]
        rows.append(row)
    if not rows:
        raise ValueError("a new key requires at least one row")
    return rows


def _skill_key_shape(node, expected_width=None):
    if not isinstance(node, dict) or not node:
        raise ValueError("action_skill key must contain tier leaves")
    levels = sorted(node, key=int)
    if len(levels) > 3 or levels != [str(i + 1) for i in range(len(levels))]:
        raise ValueError("action_skill tiers must be contiguous 1..3")
    widths = set()
    for leaf in node.values():
        rows = split_leaf(leaf, "action_skill")
        if len(rows) != 1 or len(rows[0]) < 2:
            raise ValueError("action_skill 每档必须为包含名称和文案的单行")
        widths.add(len(rows[0]))
    if len(widths) != 1 or expected_width is not None and widths != {expected_width}:
        raise ValueError("action_skill 档位列数不一致或与原技能不同")
    return next(iter(widths))


def _attach(state, cid, operation, *, sync_leader):
    table, key = operation["table"], operation["key"]
    slot = operation["slot"]
    if table == "ability":
        if not 1 <= slot <= 6:
            raise ValueError("ability slot must be 1..6")
        column = 18 + slot
    else:
        if slot != 0:
            raise ValueError("leader/action_skill slot must be 0")
        column = 17 if table == "leader_ability" else 8
    character = state.character(cid)
    _assert_equal(character[column], operation["old_key"], f"character/{cid} c{column}")
    if character[column] == key:
        raise ValueError("attach_key cannot be a no-op")
    logical = TABLES[table]
    target = state.table(logical)
    owners = sorted(owner_index(state)[table].get(key, set()))
    if set(owners) - {cid} and operation.get("shared_ok") is not True:
        raise ValueError(f"{table}/{key}: shared key owners={owners}; declare shared_ok: true explicitly")
    creating = "rows" in operation or "levels" in operation
    if creating:
        _assert_equal(target.get(key), None, f"{table}/{key} new-key assertion")
        if table == "action_skill":
            if "rows" in operation or not operation.get("levels"):
                raise ValueError("new action_skill keys require levels")
            value = {level: join_leaf("", _new_rows(operation, rows))
                     for level, rows in operation["levels"].items()}
        else:
            if "levels" in operation or "rows" not in operation:
                raise ValueError("new ability/leader keys require rows")
            value = join_leaf("", _new_rows(operation, operation["rows"]))
            state.validate_rows(table, key, value)
        target[key] = value
        state.write_table(logical, target)
    elif key not in target:
        raise ValueError(f"{table}/{key}: key does not exist; provide asserted rows")
    elif table in WIDTHS:
        state.validate_rows(table, key, target[key])
    if table == "action_skill":
        previous_width = _skill_key_shape(state.table(logical)[operation["old_key"]])
        _skill_key_shape(target[key], previous_width)
        for level, leaf in target[key].items():
            state.validate_rows(table, f"{key}/{level}", leaf)
    old_leaf = state.table(CHARACTER)[cid]
    character[column] = key
    characters = state.table(CHARACTER)
    characters[cid] = join_leaf(old_leaf, [character])
    state.write_table(CHARACTER, characters)
    if table == "leader_ability" and not sync_leader:
        state.checks.append(result("ability.leader-name-sync", "待验证",
            "队长技键已改变；请同步 character c18 和 character_text c10 的队长名，"
            "并核对两份服务端文本镜像。", character=cid, oldKey=operation["old_key"], newKey=key,
            targets=[{"table": "character", "key": cid, "column": 18},
                     {"table": "character_text", "key": cid, "column": 10}]))
    state.changes.append({**operation, "character": cid, "owners": owners})


def apply_operation(state, cid, requested, *, sync_leader=False):
    operation = copy.deepcopy(requested)
    if operation.get("character", cid) != cid:
        raise ValueError("operation character must match the draft character")
    if operation["table"] == "leader_ability" and any(name in operation for name in ("cells", "rows")):
        if "column_space" not in operation:
            raise ValueError("leader_ability 列空间不明确：必须显式给出 column_space；模板推荐 native")
    operation["character"] = cid
    if operation["op"] == "attach_key":
        _attach(state, cid, operation, sync_leader=sync_leader)
        return
    table, key = operation["table"], operation["key"]
    owners = check_owner(operation, owner_index(state))
    logical = TABLES[table]
    document = state.table(logical)
    if key not in document:
        raise ValueError(f"{table}/{key}: missing key")
    if table == "action_skill" and operation["op"] in {"insert_row", "delete_row", "move_row"}:
        _skill_structure(state, cid, operation, document, owners)
        return
    node, level = document[key], operation.get("level")
    if table == "action_skill":
        if not isinstance(node, dict) or level not in node:
            raise ValueError(f"action_skill/{key}: missing level {level}")
        leaf = node[level]
    else:
        if level is not None:
            raise ValueError("level only applies to action_skill")
        leaf = node
    rows = split_leaf(leaf, table)
    _assert_equal(join_leaf(leaf, rows), leaf, f"{table}/{key} original CSV roundtrip")
    before = copy.deepcopy(rows)
    index, kind = operation["row"], operation["op"]
    if table == "action_skill" and kind == "set_cells" and any(
            column_index(table, c["column"]) < 2 for c in operation["cells"]):
        raise ValueError("visible action_skill text must use wf text")
    if kind == "move_row":
        _assert_equal(len(rows), operation["row_count"], "move row_count")
        if index >= len(rows) or operation["to_row"] >= len(rows):
            raise ValueError("move row index out of range")
        if index == operation["to_row"]:
            raise ValueError("move_row cannot be a no-op")
        for column, cell in _whole_row(operation, rows[index]):
            _assert_equal(cell["new"], rows[index][column], f"move c{column} unchanged")
        rows.insert(operation["to_row"], rows.pop(index))
        state.checks.append(result("ability.row-order", "待验证", "同一键的行顺序有语义；请核对移动后的效果与合击资格"))
    else:
        rows = _edit_rows(operation, rows, f"{table}/{key}")
    value = join_leaf(leaf, rows)
    state.validate_rows(table, key, value)
    if level is None:
        document[key] = value
    else:
        document[key][level] = value
    state.write_table(logical, document)
    if table == "ability" and unison_eligible(before) != unison_eligible(rows):
        state.checks.append(result("ability.unison-first-row", "待验证",
            "首行 c1 变化导致合击资格改变，请审阅。", before=unison_eligible(before), after=unison_eligible(rows)))
    state.changes.append({**operation, "owners": owners,
                          "beforeDescription": describe(before[index], table) if index < len(before) else None,
                          "afterDescription": describe(rows[index], table) if index < len(rows) else None})


def _leader_kinds(row):
    from wf_client_legality import TRIGGER_MODE_BLOCKS
    from wf.view.layout import EM, mode_col

    column = mode_col("leader_ability")
    if column >= len(row):
        return set()
    mode = row[column]
    blocks = EM["layouts"]["leader_ability"]["blocks"]
    active = TRIGGER_MODE_BLOCKS.get(mode, ())
    active += {"0": ("instant_precontent",), "2": ("opening",)}.get(mode, ())
    return {(block, row[blocks[block]]) for block in active
            if blocks[block] < len(row) and row[blocks[block]] not in {"", "(None)"}}


def leader_precedents(document):
    """Only active fields of native leader rows establish a precedent."""
    return {kind for leaf in document.values() for row in split_leaf(leaf, "leader_ability")
            for kind in _leader_kinds(row)}


def validate_formal_rows(table, key, rows, precedents):
    awake = 3 if table == "ability" else 1
    for index, row in enumerate(rows):
        location = f"{table}/{key}/row {index}"
        if len(row) != WIDTHS[table]:
            raise ValueError(f"{location}: expected {WIDTHS[table]} native columns")
        if row[awake] not in {"0", "1", "2"}:
            raise ValueError(f"{location}/c{awake}: awake_kind must be 0, 1 or 2")
        if row[awake] != "0":
            level = row[awake + 1]
            if not level.isascii() or not level.isdecimal() or len(level) > 10 or int(level) > 2147483647:
                raise ValueError(f"{location}/c{awake + 1}: invalid awake_level")
        if table == "leader_ability":
            for block, kind in sorted(_leader_kinds(row) - precedents):
                raise ValueError(f"{location}/{block}: leader kind {kind} has no native precedent")


def describe(row, table):
    if row is None:
        return None
    if table in WIDTHS:
        return wf_describe.describe_line(row, table)
    return " · ".join(row[:2])
