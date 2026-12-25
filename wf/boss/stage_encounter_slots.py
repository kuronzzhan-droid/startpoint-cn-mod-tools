"""Apply isolated slot edits using the native enemy constructors and level tables."""
from __future__ import annotations

import json

from . import schema as s
from .behavior_identity import VARIABLES, WATCH, require_rename_safe
from .edit_state import digest
from .enemies import POSITION_COLUMNS, _level_path, enemy_table
from .parameters import join

_NONE = "(None)"
_EDITABLE = {"0", "1", "zako"}


def native_row(text, label, *, minimum=1):
    rows = s.parse_rows(text) if isinstance(text, str) else []
    if len(rows) != 1 or len(rows[0]) < minimum:
        raise ValueError(f"{label}: expected one native row with at least {minimum} columns")
    return rows[0]


def _inherited_element(row, kind, element):
    """An inherited row already names the native artwork for each of the six elements."""
    if kind == "zako":
        row[1] = row[1 + element]
        payload = row[1:2]
    else:
        start = 1 + 2 * element
        payload = row[start:start + 2]
        row[1:3] = payload
    if any(not s.present(value) for value in payload):
        raise ValueError("the native inherited row lacks artwork for the selected element")
    row[0] = str(element)


def _variant(view, ids, code, kind, level, request):
    if kind not in {"1", "zako"} or code == ids["boss"]:
        raise ValueError("slot element/position overrides require a native GeneralBoss or GeneralZako donor")
    logical = enemy_table(kind)
    path = _level_path(view.table(logical), code, level)
    if path is None or len(path) != 2:
        raise ValueError(f"{logical}/{code}: no native level band at {level}")
    row = native_row(s.get_leaf(view.table(logical), path), "/".join(path),
                     minimum=162 if kind == "1" else 41)
    original = row.copy()
    if "element" in request:
        element = request["element"]
        if type(element) is not int or not 1 <= element <= 6:
            raise ValueError("element requires native fixed red/blue/yellow/green/white/black (1..6)")
        if row[0] != str(element):
            if row[0] != "0":
                raise ValueError("a fixed-element donor needs a matching native record for another element")
            _inherited_element(row, kind, element)
    if "position" in request:
        name = request["position"]
        if not isinstance(name, str) or not name.strip() or name != name.strip() or "\n" in name or "\r" in name:
            raise ValueError("position requires a named CUSTOM_POSITION")
        row[POSITION_COLUMNS[kind]] = name
    if row == original:
        return code

    if kind == "1":
        if s.present(row[40]):
            raise ValueError("GeneralBoss c40 damage-sharing identity cannot be isolated for a slot")
        require_rename_safe(view, code, include_general=True)
    band = path[1]
    alias_hash = digest(json.dumps([kind, code, band, row], ensure_ascii=False).encode("utf-8"))
    alias = f"{ids['zone']}_enemy_{alias_hash[:20]}"
    view.add_leaf(logical, (alias, band), join(row))
    level_table = s.ZAKO_LEVEL if kind == "zako" else s.BOSS_LEVEL
    level_text = view.table(level_table).get(code)
    native_row(level_text, f"{level_table}/{code}")
    view.add_leaf(level_table, (alias,), level_text)

    variable_table = s.ZAKO_VARIABLES if kind == "zako" else VARIABLES
    variables = view.table(variable_table)
    selected = _level_path(variables, code, level)
    if selected:
        for key, text in s.iter_leaves(s.get_leaf(variables, selected)):
            view.add_leaf(variable_table, (alias, *selected[1:], *key), text)
    if kind == "1":
        watch = s.get_leaf(view.table(WATCH), ("1", code, row[42]), {})
        leaves = list(s.iter_leaves(watch))
        if list(watch) != sorted(watch) or [path for path, _ in leaves] != sorted(path for path, _ in leaves):
            raise ValueError("native watch iteration order cannot be preserved by the stage leaf merge")
        for key, text in leaves:
            view.add_leaf(WATCH, ("1", alias, row[42], *key), text, identity_depth=2)
    view.aliases.add(alias)
    return alias


def _slot_edit(view, ids, row, mode, column, level, request):
    common = {"wave", "mode", "slot", "code", "element", "position"}
    zako = mode == "both"
    if request.keys() - (common | ({"spawnInterval"} if zako else {"kind"})):
        raise ValueError("slot request includes an unsupported field")
    if not zako and s.present(row[column]) and row[column] not in _EDITABLE:
        raise ValueError("specialized Boss slots are read-only")
    old_code = row[column if zako else column + 1]
    code = request.get("code", old_code)
    if code is None:
        if request.keys() - {"wave", "mode", "slot", "code"}:
            raise ValueError("slot removal takes only code=null")
        row[column:column + 2] = [_NONE, _NONE]
        return
    if not isinstance(code, str) or not s.present(code) or code.strip() != code:
        raise ValueError("slot requires an existing enemy code")
    if code.startswith(ids["zone"] + "_enemy_") and code not in view.aliases:
        raise ValueError("slot cannot use an unowned private enemy code")
    kind = "zako" if zako else request.get("kind", row[column])
    if type(kind) is int:
        kind = str(kind)
    if not isinstance(kind, str) or kind not in _EDITABLE:
        raise ValueError("editable BossKind values are 0 (StandardBoss) and 1 (GeneralBoss)")
    if request.keys() & {"element", "position"}:
        code = _variant(view, ids, code, kind, level, request)
    if zako:
        interval = row[column + 1] if s.present(old_code) else _NONE
        if "spawnInterval" in request:
            value = request["spawnInterval"]
            if value is not None and (type(value) is not int or not 1 <= value <= 2147483647):
                raise ValueError("spawnInterval must be null or a positive native frame count")
            interval = _NONE if value is None else str(value)
        row[column:column + 2] = [code, interval]
    else:
        row[column:column + 2] = [kind, code]


def edit_slots(view, ids, zones, level, requests, diagnostic_path):
    if not isinstance(requests, list):
        raise ValueError("slots must be an array")
    edited = set()
    for index, request in enumerate(requests):
        diagnostic_path[:] = ["slots", index]
        if not isinstance(request, dict):
            raise ValueError("slot request must be an object")
        wave, mode, slot = (request.get(key) for key in ("wave", "mode", "slot"))
        if not isinstance(wave, str) or wave not in zones or not isinstance(mode, str):
            raise ValueError("slot needs a candidate wave key and a native mode")
        column = s.zone_slot_column(mode, slot)
        key = wave, mode, slot
        if key in edited:
            raise ValueError(f"duplicate slot edit: {'/'.join((wave, mode, str(slot)))}")
        _slot_edit(view, ids, zones[wave], mode, column, level, request)
        edited.add(key)
    return edited
