"""Compile a private Boss for the S01 stage-draft replay."""
from __future__ import annotations

import re

from wf.rules.boss_preload import tier
from wf.rules.catalog import result
from . import schema as s
from .behavior import edit_standard_parameters, validate_behavior_parameters
from .behavior_guards import absolute_positions
from .behavior_identity import GENERAL_FUNNEL, STATES, VARIABLES, WATCH, require_rename_safe, standard_boss_identity_links
from .behavior_loading import behavior_loading_result
from .behavior_wire import decode_wire_tree
from .behavior_model import STANDARD_EDITS, marker
from .edit_state import digest
from .enemies import _level_path
from .esdl import decode_esdl, encode_esdl
from .parameters import join
from .stage_phase_actions import general_actions, replace_slots, standard_actions
from .stage_phase_graph import edit_hp, encoded_states, fields, one_row, positive_int, state_id, state_rows, trace
from .terrain import read_terrain

ESDL = ".esdl.amf3.deflate"
RULE = "boss.stage-phases"


class _View:
    def __init__(self, inputs):
        self.inputs = inputs
        self.tables = {}

    def raw(self, logical):
        return self.inputs.raw(logical)

    def table(self, logical):
        if logical not in self.tables:
            self.tables[logical] = self.inputs.table(logical)
        return self.tables[logical]

    readonly_table = table

    def citation(self, logical):
        return {"logical": logical}


def _delta_leaves(view, logical, prefix, after):
    from .stage_draft import TableEdit
    before = dict(s.iter_leaves(s.get_leaf(view.table(logical), prefix)))
    return [TableEdit(logical, (*prefix, *key), before.get(key), after.get(key))
            for key in sorted(before.keys() | after.keys()) if before.get(key) != after.get(key)]


def _band(view, logical, code, level):
    table = view.table(logical)
    path = _level_path(table, code, level)
    if path is None or len(path) != 2 or not re.fullmatch(r"[1-9][0-9]*", path[1]):
        raise ValueError(f"{logical}/{code}: no native level band for {level}")
    return path[1], one_row(s.get_leaf(table, path), logical + "/" + "/".join(path),
                            161 if logical == s.GENERAL_BOSS else 2)


def _general(view, ids, spec, source, row, prefix, level):
    fields(spec, ("kind", "sourceEnemyCode", "level", "initial", "hpPhases",
                  "states", "removeStates", "actions"), "GeneralBoss stage_phases")
    if s.present(s.cell(row, 40)):
        raise ValueError(f"{s.GENERAL_BOSS}/{source}/c40: fixed damage-share identity {row[40]}")
    routine = row[42]
    table = view.table(STATES)
    rows = state_rows(table.get(routine), spec.get("states", []), spec.get("removeStates", []))
    if "initial" in spec:
        row[43] = state_id(spec["initial"], "initial/c43", "1")[2:]
    if "hpPhases" in spec:
        edit_hp(row, spec["hpPhases"])
    timeline = marker(view, row[25])
    if not isinstance(timeline, dict) or timeline.get("missing"):
        raise ValueError(f"{s.GENERAL_BOSS}/{source}/c25: missing or invalid marker timeline {row[25]}")
    variables = view.table(VARIABLES).get(source, {})
    band = next((key for key in variables if key.isdigit() and int(key) >= level), None)
    variable_band = variables.get(band, {})
    if not isinstance(variable_band, dict):
        raise ValueError(f"{VARIABLES}/{source}/{band}: expected a variable map")
    values = {name: one_row(text, f"{VARIABLES}/{source}/{band}/{name}")[0]
              for name, text in variable_band.items()}
    watches = s.get_leaf(view.table(WATCH), ("1", source, routine), {})
    if "1" in watches:
        raise ValueError(f"{WATCH}/1/{source}/{routine}/1: fixed partner watch cannot be isolated")
    for key, cells in rows.items():
        if cells[29] in {"16", "17"}:
            for code in (code for code in cells[30].split(",") if s.present(code)):
                if not tier(view.table(GENERAL_FUNNEL).get(code), level):
                    raise ValueError(f"{STATES}/{routine}/{key}/c30: missing GeneralFunnel {code} (C8016)")
    try:
        traced = trace(row, rows, timeline, watches, values)
        replace_slots(view, row, level, spec.get("actions", []), traced)
        watch_edits, resources, positions = general_actions(view, row, watches, prefix, level, traced, timeline)
    except ValueError as exc:
        raise ValueError(f"{STATES}/{routine}: {exc}") from exc
    boss = ids["boss"]
    row[42] = boss
    positions.update(value for value in (s.cell(row, 41),) if s.present(value))
    for key, cells in rows.items():
        if cells[49] == "0":
            if not s.present(cells[50]):
                raise ValueError(f"{STATES}/{routine}/{key}/c50: missing position name")
            positions.add(cells[50])
    tables = _delta_leaves(view, STATES, (boss,), encoded_states(rows))
    if source != boss and list(watch_edits) != sorted(watch_edits):
        # S01 adds leaves in path order. Preserve an observable watch iteration
        # order by rejecting donor sequences that it cannot represent as-is.
        raise ValueError(f"{WATCH}/1/{source}/{routine}: native watch order cannot be preserved by S01 leaf merge")
    tables += _delta_leaves(view, WATCH, ("1", boss, boss), watch_edits)
    if source != boss and variable_band:
        tables += _delta_leaves(view, VARIABLES, (boss,), {(band, name): text
                                                          for name, text in variable_band.items()})
    traced["routine"] = boss
    return tables, resources, positions, traced


def _standard(view, ids, spec, row, prefix, level):
    fields(spec, ("kind", "sourceEnemyCode", "level", "parameters"), "StandardBoss stage_phases")
    logical = row[1].removesuffix(ESDL) + ESDL
    raw = view.raw(logical)
    if raw is None:
        raise ValueError(f"{logical}: missing native EnemyDsl")
    target = "battle/enemy/boss/" + ids["resourceNamespace"] + "boss"
    links = standard_boss_identity_links(decode_wire_tree(raw))
    if links:
        kind, code = links[0]
        raise ValueError(f"{logical}: fixed {kind} identity {code}")
    document = decode_esdl(raw)
    edits = spec.get("parameters", [])
    if not isinstance(edits, list):
        raise ValueError(f"{logical}/parameters: expected an array")
    for edit in edits:
        fields(edit, ("state", "form", "intervalFrames", "trialThreshold"), logical + "/parameters")
        if not any(key in edit for key in ("intervalFrames", "trialThreshold")):
            raise ValueError(f"{logical}/parameters: select an existing editable parameter")
        if not isinstance(edit.get("state"), str) or type(edit.get("form", 0)) is not int or edit.get("form", 0) < 0:
            raise ValueError(f"{logical}/parameters: expected a canonical state and a nonnegative form")
        if "intervalFrames" in edit:
            positive_int(edit["intervalFrames"], f"{logical}/parameters/intervalFrames")
        validate_behavior_parameters(edit)
        edit_standard_parameters(document, edit)
    tree = document["tree"]
    if tree.get("referenced_funnels"):
        raise ValueError(f"{logical}/referenced_funnels: StandardBoss summon preload cannot be proven (C8016)")
    if s.present(tree.get("marker")) and marker(view, tree["marker"]).get("missing"):
        raise ValueError(f"{logical}/marker: missing marker timeline {tree['marker']}")
    resources, positions = standard_actions(view, tree, prefix, level)
    resources[target + ESDL] = encode_esdl(document)
    row[1] = target
    return [], resources, positions | absolute_positions(tree), {"esdl": target + ESDL, "supportedEdits": STANDARD_EDITS}


def _check_positions(view, ids, native_kind, level, positions, *, allow_unbound=False):
    boss, zone_id = ids["boss"], ids["zone"]
    zone = view.table(s.ZONE).get(zone_id)
    if zone is None:
        return result("boss.stage-phase-positions", "待验证", "待接 S02 的私有 zone 与 S04 波次站位",
                      requiredPositions=sorted(positions), nativeKind=native_kind, level=level)
    waves = set()
    for key, text in s.iter_leaves(zone):
        for row in s.parse_rows(text):
            for column in range(23, 35, 2):
                if s.cell(row, column + 1) != boss:
                    continue
                if s.cell(row, column) != native_kind:
                    raise ValueError(f"{s.ZONE}/{zone_id}/{'/'.join(key)}/c{column}: private {boss} requires BossKind {native_kind}")
                waves.add(key[-1])
    if not waves and allow_unbound:
        return result("boss.stage-phase-positions", "待验证", "等待遭遇槽挂载私有 Boss",
                      requiredPositions=sorted(positions), nativeKind=native_kind, level=level)
    if not waves:
        raise ValueError(f"{s.ZONE}/{zone_id}: no native zone slot refers to {boss}")
    field_data = view.table(s.FIELD_DATA).get(ids["fieldData"])
    if field_data is None:
        raise ValueError(f"{s.FIELD_DATA}/{ids['fieldData']}: missing terrain and zone binding")
    field = one_row(field_data, s.FIELD_DATA + "/" + ids["fieldData"], 3)
    if field[2] != zone_id:
        raise ValueError(f"{s.FIELD_DATA}/{ids['fieldData']}/c2: expected private zone {zone_id}")
    terrain = read_terrain(view, field[1])
    by_wave = {wave["name"]: set(wave["position_names"]) for wave in terrain["waves"]}
    for wave in sorted(waves):
        if wave not in by_wave:
            raise ValueError(f"{s.ZONE}/{zone_id}/{wave}: terrain wave missing from {terrain['logical']}")
        absent = positions - by_wave[wave]
        if absent:
            raise ValueError(f"{terrain['logical']}/{wave}: missing boss positions {', '.join(sorted(absent))} (C14102)")
    return result("boss.stage-phase-positions", "满足", "已核对私有 Boss 各波次的命名站位",
                  requiredPositions=sorted(positions), waves=sorted(waves), nativeKind=native_kind, level=level)


def check_stage_positions(inputs, ids, check, *, level):
    """S02/S04 can recheck a saved phase position result against a newer encounter."""
    if level != check["level"]:
        raise ValueError("stage_phases level must match the effective encounter level")
    return _check_positions(_View(inputs), ids, check["nativeKind"], level, set(check["requiredPositions"]))


def _compile(view, ids, spec):
    from .stage_draft import ResourceEdit, StageDelta
    if not isinstance(spec, dict):
        raise ValueError("stage_phases: expected an object")
    boss = ids["boss"]
    kinds = {"general": (s.GENERAL_BOSS, "1"), "standard": (s.STANDARD_BOSS, "0")}
    kind = spec.get("kind")
    if not isinstance(kind, str) or kind not in kinds:
        raise ValueError("stage_phases/kind: expected general or standard; native-special is read-only")
    logical, native_kind = kinds[kind]
    existing = view.table(logical).get(boss)
    if any(view.table(table).get(boss) is not None for table, _ in kinds.values() if table != logical):
        raise ValueError(f"{boss}: cannot change the native Boss kind of a private phase kit")
    source = spec.get("sourceEnemyCode", boss)
    if (existing is None) == (source == boss):
        raise ValueError(f"{boss}: supply sourceEnemyCode for creation and reuse the private kit for later edits")
    if not isinstance(source, str) or not s.present(source):
        raise ValueError("sourceEnemyCode: expected a native Boss code")
    level = positive_int(spec.get("level"), "level")
    if source != boss:
        require_rename_safe(view, source, include_general=True)
    band, row = _band(view, logical, source, level)
    if existing is not None and set(existing) != {band}:
        raise ValueError(f"{logical}/{boss}/{band}: private phase kit has an inconsistent level band")
    prefix = "battle/action/enemy/action/" + ids["resourceNamespace"]
    if kind == "general":
        tables, resources, positions, details = _general(view, ids, spec, source, row, prefix, level)
    else:
        tables, resources, positions, details = _standard(view, ids, spec, row, prefix, level)
    tables += _delta_leaves(view, logical, (boss,), {(band,): join(row)})
    if source != boss:
        levels = view.table(s.BOSS_LEVEL).get(source)
        one_row(levels, f"{s.BOSS_LEVEL}/{source}")
        tables += _delta_leaves(view, s.BOSS_LEVEL, (boss,), {(): levels})
    resource_edits = []
    for name, raw in sorted(resources.items()):
        before = view.raw(name)
        if before != raw or source != boss:
            resource_edits.append(ResourceEdit(name, digest(before), raw))
    bindings = _check_positions(view, ids, native_kind, level, positions, allow_unbound=True)
    checks = (result(RULE, "满足", "私有 Boss 行为闭包已静态核对", kind=kind,
                     enemyCode=boss, band=band, **details), bindings,
              behavior_loading_result(resources))
    return StageDelta(tables=tuple(tables), resources=tuple(resource_edits), checks=checks)


def compile_stage(inputs, ids, spec):
    """Return assertion-first S01 edits, or one located blocking diagnostic."""
    from .stage_draft import StageDelta
    try:
        return _compile(_View(inputs), ids, spec)
    except ValueError as exc:
        standard = isinstance(spec, dict) and spec.get("kind") == "standard"
        logical = s.STANDARD_BOSS if standard else STATES
        key = spec.get("sourceEnemyCode") if standard else ids["boss"]
        path = [key] if isinstance(key, str) and key else []
        return StageDelta(checks=(result(RULE, "问题", str(exc), blocking=True, issues=[str(exc)],
                                         logical=logical, path=path),))
