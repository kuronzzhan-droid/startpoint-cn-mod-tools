"""Project a private field, native zone rows and terrain as one S01 delta."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import zlib

from wf.rules.boss_encounter import (check_encounter_elements, check_encounter_layout, check_zone_rosters,
                                     encounter_references, slot_key)
from wf.rules.catalog import result

from . import schema as s
from .behavior_identity import GENERAL_FUNNEL, STATES, VARIABLES, WATCH
from .edit_state import digest
from .enemies import BOSS_TABLES, enemies, enemy_table, zone_rows
from .parameters import encounter_level, join
from .stage_draft import ResourceEdit, StageDelta, StageInputs, TableEdit
from .stage_encounter_slots import edit_slots, native_row
from .stage_phases import check_stage_positions
from .terrain import read_terrain
from .terrain_mechanisms import mechanism_info, scene_dependencies
from .terrain_objects import decode, encode, groups, logical_path, objects
from .terrain_waves import PositionReferenceError, project_waves, wave_groups

RULE = "boss.stage-encounter"
_FIELDS = {"sourceFieldData", "level", "recommendedElement", "cooperative",
           "waveOrder", "append", "transitionSource", "slots"}
_BUILTIN_ENEMY_TABLES = {s.GENERAL_ZAKO, s.ZAKO_LEVEL, s.ZAKO_STATES, s.ZAKO_VARIABLES,
                         s.BOSS_LEVEL, STATES, VARIABLES, WATCH, GENERAL_FUNNEL,
                         *(enemy_table(kind) for kind in BOSS_TABLES)}


class EncounterView:
    """Overlay the assertion-first edits so every check reads the final candidate."""

    def __init__(self, inputs, aliases=()):
        self.inputs = inputs
        self.tables, self.edits, self.resources = {}, {}, {}
        self._native = {}
        self.aliases = set(aliases)

    def table(self, logical):
        if logical in self.tables:
            return self.tables[logical]
        return self.native_table(logical)

    def native_table(self, logical):
        if logical not in self._native:
            primary = self.inputs.table(logical)
            if logical in _BUILTIN_ENEMY_TABLES:
                stem = logical.removesuffix(".orderedmap")
                merged = dict(self.inputs.table(stem + "_bundled.orderedmap"))
                merged.update(self.inputs.table(stem + "_iosbundled.orderedmap"))
                merged.update(primary)
                primary = merged
            self._native[logical] = primary
        return self._native[logical]

    readonly_table = table

    def raw(self, logical):
        return self.resources[logical] if logical in self.resources else self.inputs.raw(logical)

    def citation(self, logical, path=None):
        return {"logical": logical, "path": list(path) if path else []}

    def write_leaf(self, logical, path, after):
        if logical not in self.tables:
            self.tables[logical] = dict(self.table(logical))
        before = s.get_leaf(self.inputs.table(logical), path)
        if before == after:
            return
        parent = self.tables[logical]
        for key in path[:-1]:
            parent[key] = dict(parent.get(key, {}))
            parent = parent[key]
        if after is None:
            del parent[path[-1]]
        else:
            parent[path[-1]] = after
        self.edits[logical, path] = TableEdit(logical, path, before, after)

    def add_leaf(self, logical, path, after, *, identity_depth=1):
        original = self.native_table(logical)
        occupied = s.get_leaf(original, path[:identity_depth]) is not None
        if occupied and (path[identity_depth - 1] not in self.aliases or s.get_leaf(original, path) != after):
            raise ValueError(f"private slot ID collision: {logical}/{'/'.join(path)}")
        added = self.edits.get((logical, path))
        if added is not None and added.after != after:
            raise ValueError(f"conflicting private slot edit: {logical}/{'/'.join(path)}")
        self.write_leaf(logical, path, after)


@dataclass
class NativeEncounter:
    field_data: list
    field: list
    zones: dict
    raw: bytes
    tree: dict


def _read(inputs, key, *, raw=None):
    if not isinstance(key, str) or not s.present(key):
        raise ValueError("sourceFieldData requires an existing field_data key")
    fd = native_row(inputs.table(s.FIELD_DATA).get(key), f"{s.FIELD_DATA}/{key}", minimum=3)
    field = native_row(inputs.table(s.FIELD).get(fd[0]), f"{s.FIELD}/{fd[0]}", minimum=10)
    zones = inputs.table(s.ZONE).get(fd[2])
    logical = logical_path(fd[1])
    raw = inputs.raw(logical) if raw is None else raw
    if raw is None:
        raise ValueError(f"missing terrain resource: {logical}")
    tree = decode(raw)
    if not isinstance(zones, dict) or zones.keys() != wave_groups(tree).keys():
        raise ValueError(f"{s.ZONE}/{fd[2]}: native zone and terrain wave keys differ")
    for name, text in zones.items():
        native_row(text, f"{s.ZONE}/{fd[2]}/{name}", minimum=41)
    return NativeEncounter(fd, field, zones, raw, tree)


def _check_binding(source, ids):
    fd = source.field_data
    if fd[0] != ids["field"] or logical_path(fd[1]) != ids["terrain"] or fd[2] != ids["zone"]:
        raise ValueError("private field_data must bind the allocated field, terrain and zone")


def _donor(inputs, request, source, *, use):
    if not isinstance(request, dict) or request.keys() != {"sourceFieldData", "wave"}:
        raise ValueError(f"{use} requires sourceFieldData and wave")
    native = _read(inputs, request["sourceFieldData"])
    name = request["wave"]
    if not isinstance(name, str) or name not in native.zones:
        raise ValueError(f"{use}: unknown donor wave {name}")
    if native.tree.get("tilesets") != source.tree.get("tilesets"):
        raise ValueError(f"{use}: incompatible donor tilesets")
    return native, wave_groups(native.tree)[name]


def _projection(inputs, source, spec):
    groups_by_name = wave_groups(source.tree)
    last = groups_by_name[str(len(groups_by_name) - 1)]
    if any(objects(last, kind) for kind in ("GATE", "TRANSIT")):
        raise ValueError(f"wave {last['name']}: final wave cannot contain GATE or TRANSIT")
    order = spec.get("waveOrder", sorted(groups_by_name, key=int))
    append = spec.get("append", [])
    if not isinstance(append, list):
        raise ValueError("append must be an array of native wave donors")
    added = [_donor(inputs, item, source, use="append") for item in append]
    transition = spec.get("transitionSource")
    if "transitionSource" in spec:
        native, layer = _donor(inputs, transition, source, use="transitionSource")
        if not all(objects(layer, kind) for kind in ("GATE", "TRANSIT")):
            raise ValueError("transitionSource must have native GATE and TRANSIT")
    else:
        native, layer = next(((donor, wave) for donor in [source, *(a[0] for a in added)]
                              for wave in groups(donor.tree)
                              if all(objects(wave, kind) for kind in ("GATE", "TRANSIT"))), (None, None))
    if order == sorted(groups_by_name, key=int) and not added:
        return source.tree, dict(source.zones), {name: name for name in order}, source.field
    tree, wave_map = project_waves(source.tree, order, append=[wave for _, wave in added], transition=layer)
    sources = {new: source.zones[old] for old, new in wave_map.items()}
    for i, (donor, wave) in enumerate(added, start=len(wave_map)):
        sources[str(i)] = donor.zones[wave["name"]]
    field = source.field.copy()
    if len(sources) > 1 and native is not None:
        for column in (7, 8):
            if not s.present(field[column]):
                field[column] = native.field[column]
    return tree, sources, wave_map, field


def _settings(spec, previous):
    previous = previous or {}
    level = encounter_level(spec.get("level", previous.get("level")))
    element = spec.get("recommendedElement", previous.get("recommendedElement"))
    if type(element) is not int or element not in range(6):
        raise ValueError("recommendedElement requires a native quest element (0..5)")
    cooperative = spec.get("cooperative", previous.get("cooperative", False))
    if type(cooperative) is not bool:
        raise ValueError("cooperative must be a boolean")
    return level, element, cooperative


def _enemies(view, zone, level):
    rows = zone_rows(view, zone)
    rows.sort(key=lambda entry: int(entry["path"][-1]))
    quest = {"kind": "stage", "fields": {"level": str(level)}}
    return rows, enemies(view, rows, quest)


def latest_encounter(checks):
    return next((check for check in reversed(checks)
                 if check["rule"] == RULE and not check["blocking"]), None)


def latest_phase_positions(checks):
    return next((check for check in reversed(checks) if check["rule"] == "boss.stage-phase-positions"), None)


def encounter_quest_values(inputs, ids):
    """S07/S08 use these native values when they materialize a quest entry."""
    check = latest_encounter(inputs.checks)
    if check is None:
        raise ValueError("compile stage_encounter before attaching a quest entry")
    return {"fieldData": ids["fieldData"], "level": check["level"],
            "recommendedElement": check["recommendedElement"]}


def read_encounter(inputs, ids, check):
    if check is None:
        return None
    view = EncounterView(inputs)
    rows, roster = _enemies(view, ids["zone"], check["level"])
    custom_codes = {*check.get("aliases", ()), ids["boss"]}
    for enemy in roster:
        enemy["origin"] = "custom" if enemy["code"] in custom_codes else "native"
    return {**{key: check[key] for key in ("level", "recommendedElement", "cooperative", "waveMap")},
            "fieldData": ids["fieldData"], "field": ids["field"], "zone": ids["zone"],
            "zoneRows": rows, "enemies": roster, "terrain": read_terrain(view, ids["terrain"])}


def linked_references(inputs, ids, check, phase):
    """Supply S04 current candidate references when a linked draft edits terrain."""
    view = EncounterView(inputs)
    _, roster = _enemies(view, ids["zone"], check["level"])
    refs, pending, _ = encounter_references(view, roster)
    if phase and any(enemy["code"] == ids["boss"] for enemy in roster):
        bound = check_stage_positions(inputs, ids, phase, level=check["level"])
        refs.extend({"wave": wave, "name": name, "source": ids["boss"]}
                    for wave in bound["waves"] for name in bound["requiredPositions"])
    return refs, pending


def compile_stage(inputs, ids, spec):
    previous, phase = latest_encounter(inputs.checks), latest_phase_positions(inputs.checks)
    path = []
    logical = s.FIELD_DATA
    try:
        if not isinstance(spec, dict) or spec.keys() - _FIELDS:
            raise ValueError("unsupported stage_encounter field")
        path[:] = ["level", "recommendedElement", "cooperative"]
        level, element, cooperative = _settings(spec, previous)
        path[:] = ["sourceFieldData"]
        before = inputs.table(s.FIELD_DATA).get(ids["fieldData"])
        prior_raw = inputs.raw(ids["terrain"])
        if before is None:
            source = _read(inputs, spec.get("sourceFieldData"), raw=prior_raw)
            if spec["sourceFieldData"] == ids["fieldData"]:
                raise ValueError("sourceFieldData must be a separate native source")
        else:
            if "sourceFieldData" in spec:
                raise ValueError("the draft already owns private field_data")
            source = _read(inputs, ids["fieldData"])
            _check_binding(source, ids)

        path[:] = ["waveOrder"]
        logical = ids["terrain"]
        tree, source_zones, wave_map, field = _projection(inputs, source, spec)
        path[:] = ["slots"]
        logical = s.ZONE
        original_zones = {name: native_row(text, name, minimum=41) for name, text in source_zones.items()}
        zones = deepcopy(original_zones)
        view = EncounterView(inputs, (previous or {}).get("aliases", ()))
        previous_level = (previous or {}).get("level", level)
        original_view = EncounterView(inputs)
        original_key = source.field_data[2]
        _, previous_roster = _enemies(original_view, original_key, previous_level)
        edited = edit_slots(view, ids, zones, level, spec.get("slots", []), path)
        previous_text = inputs.table(s.ZONE).get(ids["zone"], {})
        for name in sorted(previous_text.keys() | zones.keys(), key=int):
            text = source_zones.get(name)
            if name in zones and zones[name] != original_zones[name]:
                text = join(zones[name])
            view.write_leaf(s.ZONE, (ids["zone"], name), text)

        path[:] = ["terrain"]
        logical = ids["terrain"]
        raw = source.raw if tree == source.tree else encode(tree)
        view.resources[logical] = raw
        fd = [ids["field"], ids["terrain"].removesuffix(".amf3.deflate"), ids["zone"], *source.field_data[3:]]
        view.write_leaf(s.FIELD_DATA, (ids["fieldData"],), join(fd))
        if before is None or field != source.field:
            view.write_leaf(s.FIELD, (ids["field"],), join(field))

        path[:] = ["roster"]
        logical = s.ZONE
        _, roster = _enemies(view, ids["zone"], level)
        if previous_level != level and any(enemy["code"] in (previous or {}).get("aliases", ()) for enemy in roster):
            raise ValueError("level change requires reselecting native records for slots with private overrides")
        check_zone_rosters(zones, roster, cooperative=cooperative)
        strict = edited | {slot_key(enemy) for enemy in roster
                           if int(enemy["wave"]) >= len(wave_map) or previous_level != level}
        refs, pending, positions = encounter_references(view, roster, strict_slots=strict)
        phase_binding = None
        if phase and (any(enemy["code"] == ids["boss"] for enemy in roster)
                      or any(enemy["code"] == ids["boss"] for enemy in previous_roster)):
            phase_binding = check_stage_positions(StageInputs(view.raw, view.table, inputs.server),
                                                  ids, phase, level=level)
            refs.extend({"wave": wave, "name": name, "source": ids["boss"]}
                        for wave in phase_binding["waves"] for name in phase_binding["requiredPositions"])
        path[:] = ["terrain"]
        logical = ids["terrain"]
        check_encounter_layout(tree, zones, roster, refs, positions, cooperative=cooperative,
                               edited_positions=edited)
        path[:] = ["field"]
        logical = s.FIELD
        bumper = any(mechanism_info(obj) for group in groups(tree) for obj in group["objects"])
        dependencies = scene_dependencies(inputs.raw, field, multiwave=len(zones) > 1, has_bumper=bumper)
        old_element = (previous or {}).get("recommendedElement", element)
        changed = [enemy for enemy in roster if slot_key(enemy) in strict or element != old_element or before is None]
        preload = check_encounter_elements(view, changed, element)
        if preload and preload["blocking"]:
            return StageDelta(checks=(preload,))
    except (ValueError, TypeError, KeyError, EOFError, IndexError, zlib.error) as exc:
        if isinstance(exc, PositionReferenceError):
            path = ["references", exc.index]
        return StageDelta(checks=(result(RULE, "问题", str(exc), blocking=True, logical=logical, path=path),))
    check = result(RULE, "满足", "场域、波次、出口与敌人槽已核对", logical=s.ZONE,
                   level=level, recommendedElement=element, cooperative=cooperative,
                   waveMap=wave_map, waves=list(zones), aliases=sorted(view.aliases),
                   references=refs, dependencies=dependencies)
    checks = [check]
    if pending:
        checks.append(result("boss.stage-encounter-preload", "待验证", "部分原有敌人动作资源未能读回", limitations=pending))
    checks.extend(entry for entry in (phase_binding, preload) if entry is not None)
    edits = () if prior_raw == raw else (ResourceEdit(ids["terrain"], digest(prior_raw), raw),)
    return StageDelta(tables=tuple(view.edits.values()), resources=edits, checks=tuple(checks))
