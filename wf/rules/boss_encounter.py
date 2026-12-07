"""Native encounter closure checks for the stage editor."""
from __future__ import annotations

from collections import defaultdict

from wf.boss import schema as s
from wf.boss.behavior_guards import absolute_positions
from wf.boss.behavior_identity import STATES
from wf.boss.behavior_model import Programs, marker, tree_info
from wf.boss.behavior_positions import PositionReferences
from wf.boss.enemies import POSITION_COLUMNS, ZAKO_SPAWN_POINT
from wf.boss.esdl import decode_esdl
from wf.boss.stage_phase_actions import standard_action_refs
from wf.boss.terrain_objects import bounds, objects, require_within_bounds
from wf.boss.terrain_waves import validate_layout, wave_groups
from .boss_preload import preload_check, programs


def slot_key(enemy):
    return enemy["wave"], enemy["mode"], enemy["slot"]


def slot_source(enemy):
    wave, mode, slot = slot_key(enemy)
    return f"zone/{wave}/{mode}/{slot} ({enemy['code']})"


def check_zone_rosters(zones, enemies, *, cooperative):
    by_wave = defaultdict(set)
    for enemy in enemies:
        by_wave[enemy["wave"]].add(enemy["mode"])
    for wave, row in zones.items():
        where = f"zone/{wave}"
        if row[0] not in {"0", "1", "2"} or row[22] not in {"0", "1"}:
            raise ValueError(f"{where}: invalid native objective c0 or BossGroupKind c22")
        for mode in s.BOSS_SLOT_OFFSETS:
            for slot in range(1, s.BOSS_SLOT_COUNT + 1):
                column = s.zone_slot_column(mode, slot)
                if s.present(row[column]) and not s.present(row[column + 1]):
                    raise ValueError(f"{where}/{mode}/{slot}: missing Boss code")
        if row[0] == "0":
            if not row[1].isdigit() or int(row[1]) == 0 or "both" not in by_wave[wave]:
                raise ValueError(f"{where}: ZakoKill requires a positive count and a zako slot")
        elif row[0] == "1" and ("single" not in by_wave[wave] or cooperative and "multi" not in by_wave[wave]):
            raise ValueError(f"{where}: BossClear requires a Boss slot for each enabled mode")


def _movement_names(view, logical, routine, source):
    states = list(s.iter_leaves(view.table(logical).get(routine)))
    if not s.present(routine) or not states:
        raise ValueError(f"{source}: missing native routine {logical}/{routine}")
    names = set()
    for path, text in states:
        for row in s.parse_rows(text):
            if s.cell(row, 49) == "0":
                name = s.cell(row, 50)
                if not s.present(name):
                    raise ValueError(f"{source}: {routine}/{'/'.join(path)}/c50 requires a named position")
                names.add(name)
    return names


def _program_positions(graph, roots):
    closure = graph.closure(roots)
    positions = {name for tree in closure.values() for name in tree_info(tree)[2]}
    return positions, [path for path, tree in closure.items() if tree is None]


def encounter_references(view, enemies, *, strict_slots=()):
    """Resolve positions from effective rows, routines and available action programs."""
    general, actions = PositionReferences(view), Programs(view)
    refs, pending, starting = [], [], {}
    for enemy in enemies:
        row, kind, code, where = enemy["row"], enemy["native_kind"], enemy["code"], slot_source(enemy)
        strict = slot_key(enemy) in strict_slots
        if enemy["missing"] is not False or len(row) < {"0": 2, "1": 162, "8": 162, "zako": 41}.get(kind, 1):
            raise ValueError(f"{where}: no valid native enemy band at level {enemy['level']}")
        names = set()
        if kind in POSITION_COLUMNS:
            name = enemy["position_name"]
            if s.present(name):
                names.add(name)
                starting[slot_key(enemy)] = name
            elif strict:
                raise ValueError(f"{where}: missing initial position")
        missing = []
        if kind in {"1", "8", "zako"}:
            zako = kind == "zako"
            level_table = s.ZAKO_LEVEL if zako else s.BOSS_LEVEL
            if not isinstance(view.table(level_table).get(code), str):
                raise ValueError(f"{where}: missing {level_table}/{code}")
            routine_column, marker_column = (17, 10) if zako else (42, 25)
            names.update(_movement_names(view, s.ZAKO_STATES if zako else STATES, row[routine_column], where))
            if zako:
                extra, missing = _program_positions(actions, [p for value in row for p in programs(value)])
            else:
                extra, missing = general.general(enemy)
            names.update(extra)
            if strict and marker(view, row[marker_column]).get("missing"):
                raise ValueError(f"{where}: missing native marker {row[marker_column]}")
        elif kind == "0":
            logical = row[1].removesuffix(".esdl.amf3.deflate") + ".esdl.amf3.deflate"
            raw = view.raw(logical)
            if raw is None:
                raise ValueError(f"{where}: missing native EnemyDsl {logical}")
            tree = decode_esdl(raw)["tree"]
            names.update(absolute_positions(tree))
            initial = tree.get("initialPosition")
            if isinstance(initial, list) and len(initial) == 2 and initial[0] == "Absolute" and s.present(initial[1]):
                starting[slot_key(enemy)] = initial[1]
            base = tree.get("action_base_path") or ""
            roots = [base + container[key] for container, key in standard_action_refs(tree)]
            extra, missing = _program_positions(actions, roots)
            names.update(extra)
            if strict and s.present(tree.get("marker")) and marker(view, tree["marker"]).get("missing"):
                raise ValueError(f"{where}: missing native EnemyDsl marker {tree['marker']}")
        if missing:
            message = f"{where}: unresolved action preload {', '.join(sorted(missing))}"
            if strict:
                raise ValueError(message)
            pending.append(message)
        if kind == "zako":
            names.discard(ZAKO_SPAWN_POINT)
        refs.extend({"wave": enemy["wave"], "name": name, "source": where} for name in sorted(names))
    return refs, pending, starting


def check_encounter_layout(tree, zones, enemies, refs, starting, *, cooperative, edited_positions=()):
    validate_layout(tree, zone_waves=zones, references=refs, cooperative=cooperative)
    waves = wave_groups(tree)
    # An authored terminal wave never carries an exit, including a single-wave encounter.
    last = str(len(waves) - 1)
    if any(objects(waves[last], kind) for kind in ("GATE", "TRANSIT")):
        raise ValueError(f"wave {last}: final wave cannot contain GATE or TRANSIT")
    occupied = set()
    for enemy in enemies:
        wave, mode, _ = slot_key(enemy)
        name = starting.get(slot_key(enemy))
        if not s.present(name) or mode == "both" and name == ZAKO_SPAWN_POINT:
            continue
        if slot_key(enemy) in edited_positions:
            group = waves[wave]
            match = next(obj for obj in objects(group, "CUSTOM_POSITION") if obj["name"] == name)
            require_within_bounds(match, bounds(group), layer_name=wave)
        if mode == "both" or zones[wave][22] != "0":
            continue
        key = wave, mode, name
        if key in occupied:
            raise ValueError(f"{slot_source(enemy)}: duplicate simultaneous Boss position {name}")
        occupied.add(key)


def check_encounter_elements(view, changed, recommended):
    """Use the existing fixed-attribute summon proof for changed GeneralBoss slots."""
    general = [enemy for enemy in changed if enemy["native_kind"] in {"1", "8"}]
    if not general:
        return None
    current = {"quest": {"fields": {"recommended_element": recommended}}, "enemies": general}
    return preload_check(current, view=view, baseline=current, context={"validateEnemyPreload": True})
