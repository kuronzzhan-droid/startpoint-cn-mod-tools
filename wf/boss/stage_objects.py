"""Compile private stage terrain against the current candidate, without writing it."""
from __future__ import annotations

import zlib
from copy import deepcopy

from wf.rules.catalog import result

from . import schema as s
from .edit_state import digest
from .terrain_edit import edit_position
from .terrain_mechanisms import edit_mechanism, mechanism_info, scene_dependencies
from .terrain_objects import decode, encode, groups, logical_path
from .terrain_waves import PositionReferenceError, project_waves, validate_layout, wave_groups

_RULE = "boss.stage-objects"
_SPEC_FIELDS = {"sourceTerrain", "sourceField", "waveOrder", "positions", "mechanisms",
                "references", "cooperative"}


def _list(spec, name):
    values = spec.get(name, [])
    if not isinstance(values, list) or any(not isinstance(row, dict) for row in values):
        raise ValueError(f"{name} must contain objects")
    return values


def _native_row(table, key):
    text = table.get(key)
    rows = s.parse_rows(text) if isinstance(text, str) else []
    if len(rows) != 1:
        raise ValueError(f"expected one native row: {key}")
    return rows[0]


def _linked_field(inputs, ids, target, spec):
    table = inputs.table(s.FIELD_DATA)
    if ids["fieldData"] not in table:
        key = spec.get("sourceField")
        if not isinstance(key, str) or not key:
            raise ValueError("sourceField is required before S02 links private field_data")
        return _native_row(inputs.table(s.FIELD), key), None
    row = _native_row(table, ids["fieldData"])
    if ([s.cell(row, i) for i in (0, 2)] != [ids["field"], ids["zone"]]
            or logical_path(s.cell(row, 1)) != target):
        raise ValueError("private field_data c0/c1/c2 must bind the allocated field/terrain/zone")
    zones = inputs.table(s.ZONE).get(ids["zone"])
    if not isinstance(zones, dict) or any(not isinstance(row, str) for row in zones.values()):
        raise ValueError("private zone must provide native wave rows")
    return _native_row(inputs.table(s.FIELD), ids["field"]), zones.keys()


def _apply_edits(tree, spec, path, *, linked):
    for key in ("positions", "mechanisms"):
        path[:] = [key]
        for index, request in enumerate(_list(spec, key)):
            path[:] = [key, index]
            if key == "positions":
                if linked and request.get("action") == "delete" and "references" not in spec:
                    raise ValueError("deleting a linked position requires S02/S03 wave references")
                if request.keys() - {"layer", "action", "name", "x", "y", "width", "height"}:
                    raise ValueError("unsupported position parameter")
                edit_position(tree, request, respect_next_id=True)
            else:
                edit_mechanism(tree, request)


def _references(spec):
    refs = _list(spec, "references")
    for ref in refs:
        if (ref.keys() != {"wave", "name", "source"}
                or any(not isinstance(value, str) or not value for value in ref.values())):
            raise ValueError("each reference requires wave, name and source strings")
    return refs


def compile_stage(inputs, ids, spec):
    """S01 stage_objects compiler. S02 owns native table edits and entry linkage."""
    # The shared types arrive with S01. Keep the standalone terrain helpers
    # importable on the S04 base so S02 can test its projection independently.
    from .stage_draft import ResourceEdit, StageDelta

    path = []
    target = ids["terrain"]
    try:
        if not isinstance(spec, dict) or spec.keys() - _SPEC_FIELDS:
            raise ValueError("unknown terrain spec field")
        cooperative = spec.get("cooperative", False)
        if type(cooperative) is not bool:
            raise ValueError("cooperative must be a boolean")
        target = logical_path(target)
        prior = inputs.raw(target)
        path[:] = ["sourceTerrain"]
        if prior is None:
            source = logical_path(spec.get("sourceTerrain"))
            if source == target:
                raise ValueError("the terrain donor must be an existing, separate resource")
            raw = inputs.raw(source)
            if raw is None:
                raise ValueError(f"terrain donor is missing: {source}")
        else:
            if "sourceTerrain" in spec:
                raise ValueError("this draft already has private terrain")
            raw = prior
        original = decode(raw)
        tree = deepcopy(original)
        path[:] = ["sourceField"]
        row, zone_waves = _linked_field(inputs, ids, target, spec)
        path[:] = ["waveOrder"]
        wave_map = {name: name for name in wave_groups(tree)}
        if "waveOrder" in spec:
            if zone_waves is not None:
                raise ValueError("project linked terrain and zone order together through S02")
            tree, wave_map = project_waves(tree, spec["waveOrder"])
        _apply_edits(tree, spec, path, linked=zone_waves is not None)
        path[:] = ["references"]
        refs = _references(spec)
        path[:] = ["terrain"]
        validate_layout(tree, zone_waves=zone_waves, references=refs, cooperative=cooperative)
        path[:] = ["scene"]
        has_bumper = any(mechanism_info(obj) for wave in groups(tree) for obj in wave["objects"])
        deps = scene_dependencies(inputs.raw, row, multiwave=len(groups(tree)) > 1, has_bumper=has_bumper)
        path[:] = ["terrain"]
        candidate = raw if tree == original else encode(tree)
    except (KeyError, TypeError, ValueError, zlib.error) as exc:
        if isinstance(exc, PositionReferenceError):
            path = ["references", exc.index]
        return StageDelta(checks=(result(_RULE, "问题", str(exc), blocking=True,
                                         logical=target, path=path),))
    edits = () if candidate == prior else (ResourceEdit(target, digest(prior), candidate),)
    checks = [result(_RULE, "满足", "地形、站位与场景资源已核对", logical=target,
                     waveMap=wave_map, dependencies=deps)]
    if zone_waves is None or "references" not in spec:
        checks.append(result("boss.stage-objects-links", "待验证", "等待 S02/S03 提供场域或完整站位引用",
                             logical=target))
    return StageDelta(resources=edits, checks=tuple(checks))
