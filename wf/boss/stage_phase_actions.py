"""Resolve and isolate programs used by a private stage Boss."""
from __future__ import annotations

import re

from wf.rules.boss_preload import _expected, tier, walk
from wf.rules.multiplayer_inputs import ACTION_SUFFIX
from . import schema as s
from .behavior import _programs_at
from .behavior_guards import borrowed_check, effect_dependencies, reject_loops
from .behavior_identity import GENERAL_FUNNEL
from .behavior_model import Programs, tree_info
from .behavior_wire import compress, write_tree
from .enemies import _level_path
from .parameters import join
from .scene_dsl import references
from .stage_phase_graph import fields, one_row, positive_int

ACTION_PATH = re.compile(r"battle/action/(?:[A-Za-z0-9_.$-]+/)*[A-Za-z0-9_.$-]+")


def action_paths(value, where):
    if not s.present(value):
        return []
    roots = [path.strip() for path in value.split(",")]
    if any(not ACTION_PATH.fullmatch(path) or any(part in {".", ".."} for part in path.split("/"))
           for path in roots):
        raise ValueError(f"{where}: invalid action path {value!r}")
    return roots


def replace_slots(view, row, level, edits, traced):
    if not isinstance(edits, list):
        raise ValueError("actions: expected an array")
    used, fired = set(), {action["slot"] for action in traced["markers"]}
    for edit in edits:
        fields(edit, ("slot", "sourceEnemyCode", "sourceSlot"), "actions")
        slot = positive_int(edit.get("slot"), "actions/slot")
        source_slot = positive_int(edit.get("sourceSlot"), "actions/sourceSlot")
        if slot not in fired or slot in used or slot > 50 or source_slot > 50:
            raise ValueError(f"enemy_action{slot}: duplicate or untriggered marker slot, or invalid donor slot")
        used.add(slot)
        code = edit.get("sourceEnemyCode")
        table = view.table(s.GENERAL_BOSS)
        path = _level_path(table, code, level) if isinstance(code, str) else None
        if path is None:
            raise ValueError(f"enemy_action{slot}: missing action donor {code!r} at level {level}")
        donor = one_row(s.get_leaf(table, path), "/".join(path), 161)
        try:
            roots = _programs_at(view, donor, source_slot)
            borrowed_check(view, roots, row)
        except ValueError as exc:
            raise ValueError(f"enemy_action{slot} <- {code}/enemy_action{source_slot}: {exc}") from exc
        row[110 + slot] = ",".join(roots)


def _summons(closure):
    for program, tree in closure.items():
        for node in walk(tree):
            if not isinstance(node, list) or not node:
                continue
            if node[0] in ("SpawnAlterEgo", "CreateSummonsMultiball"):
                raise ValueError(f"C8016: unsupported fixed summon/preload {node[0]} in {program}")
            if node[0] == "SpawnFunnel":
                if (len(node) < 2 or not isinstance(node[1], list) or len(node[1]) != 2
                        or node[1][0] != "Funnel" or not isinstance(node[1][1], str)):
                    raise ValueError(f"C8016: unsupported summon target in {program}: {node[1:]!r}")
                yield program, node[1][1]


def _graph(view, roots, label, *, graph=None):
    graph = Programs(view) if graph is None else graph
    closure = graph.closure(roots)
    missing = sorted(program for program, tree in closure.items() if tree is None)
    if missing:
        raise ValueError(f"C8016: {label} action preload missing: {', '.join(missing)}")
    try:
        reject_loops(closure, roots=roots)
    except RecursionError as exc:
        raise ValueError(f"C8016: {label} exceeds the supported action traversal depth") from exc
    issues = references(view, {p.removesuffix(ACTION_SUFFIX) + ACTION_SUFFIX: tree
                               for p, tree in closure.items()}, check_constructors=False)
    if issues:
        raise ValueError("C8016: " + "; ".join(issues))
    return closure


def _summon_positions(view, closure, level, element, shim_trees):
    """Validate shared Funnel kits and fixed-element preloads without cloning their identities."""
    needed, checked, positions = list(_summons(closure)), set(), set()
    graph = Programs(view)
    while needed:
        parent, code = needed.pop()
        if code in checked:
            continue
        checked.add(code)
        row = tier(view.table(GENERAL_FUNNEL).get(code), level)
        if not row:
            raise ValueError(f"C8016: {parent} summon missing {GENERAL_FUNNEL}/{code} at level {level}")
        own = int(row[0])
        roots = [program for cell in row if cell.startswith("battle/action/")
                 for program in action_paths(cell, f"{GENERAL_FUNNEL}/{code}")]
        children = _graph(view, roots, f"{parent} -> Funnel/{code}", graph=graph)
        effect_dependencies(view, children, own)
        for program, tree in children.items():
            positions.update(tree_info(tree)[2])
            if own not in {0, element}:
                fixed = _expected(tree, row[0])
                if fixed is not None and fixed not in shim_trees:
                    raise ValueError(f"C8016: {parent} -> Funnel/{code}/{program} missing fixed-element "
                                     f"{own} preload in a non-triggered slot")
        nested = list(_summons(children))
        if nested:
            program, target = nested[0]
            raise ValueError(f"C8016: nested summon preload cannot be proven: {code}/{program} -> {target}")
    return positions


def _rewrite(value, mapping):
    if isinstance(value, str):
        return ",".join(mapping.get(part.strip(), part) for part in value.split(","))
    if isinstance(value, dict):
        return {key: _rewrite(item, mapping) for key, item in value.items()}
    if isinstance(value, list):
        return [_rewrite(item, mapping) for item in value]
    return value


def isolate_programs(view, prefix, roots, level, *, element, shims=None):
    from .behavior_clone import identity
    closure = _graph(view, roots, "private Boss")
    for program in closure:
        action_paths(program, "private Boss closure")
    mapping = {}
    for program in closure:
        canonical = program.removesuffix(ACTION_SUFFIX)
        if canonical.startswith(prefix):
            mapping[program] = canonical
        else:
            mapping[program] = prefix + identity(prefix, canonical)
    if shims is None:
        # StandardBoss's legacy parameter path does not alter summon behavior.
        # The independent compiler only accepts summons whose preload can be audited.
        for program, code in _summons(closure):
            raise ValueError(f"C8016: StandardBoss summon preload cannot be proven: {program} -> {code}")
        effect_dependencies(view, closure, element)
        positions = set()
    else:
        effect_dependencies(view, closure, element)
        positions = _summon_positions(view, closure, level, element, [closure[p] for p in shims])
    resources = {}
    for program, tree in closure.items():
        positions.update(tree_info(tree)[2])
        target = mapping[program] + ACTION_SUFFIX
        rewritten = _rewrite(tree, mapping)
        raw = view.raw(program.removesuffix(ACTION_SUFFIX) + ACTION_SUFFIX)
        resources[target] = raw if tree == rewritten else compress(write_tree(rewritten))
    return mapping, resources, positions


def watch_cells(watches):
    for path, text in s.iter_leaves(watches):
        yield path, s.parse_rows(text)


def general_actions(view, row, watches, prefix, level, traced, timeline):
    roots, shims, columns = [], [], {}
    # Only a slot unused by the entire native timeline can act as a preload shim.
    fired = {point["path"] for point in timeline.get("points", []) if any(
        frame.get("data") for frame in point.get("frames", []))}
    for column in (109, *range(111, 161)):
        paths = action_paths(row[column], f"GeneralBoss c{column}")
        columns[column] = paths
        roots.extend(paths)
        if column > 110 and f"enemy_action{column - 110}" not in fired:
            shims.extend(paths)
    entries = list(watch_cells(watches))
    for path, rows in entries:
        for watch in rows:
            if s.cell(watch, 14) == "5":
                roots.extend(action_paths(s.cell(watch, 18), f"watch/{'/'.join(path)}/c18"))
    mapping, resources, positions = isolate_programs(
        view, prefix, roots, level, element=int(row[0]), shims=shims)
    for column, paths in columns.items():
        if paths:
            row[column] = ",".join(mapping[p] for p in paths)
    for action in traced["markers"]:
        action["dsl"] = [mapping[p] for p in columns[110 + action["slot"]]]
    encoded = {}
    for path, rows in entries:
        for watch in rows:
            if s.cell(watch, 14) == "5":
                watch[18] = _rewrite(watch[18], mapping)
        encoded[path] = "\n".join(join(watch) for watch in rows)
    return encoded, resources, positions


def standard_action_refs(tree):
    refs = []
    for node in walk(tree):
        if isinstance(node, list) and len(node) == 4 and node[0] == "ExecuteAction":
            refs.extend((node[1], index) for index, value in enumerate(node[1]) if value)
        if isinstance(node, dict):
            if node.get("filePath"):
                refs.append((node, "filePath"))
            pre = node.get("pre_action_path") or []
            refs.extend((pre, index) for index, value in enumerate(pre) if value)
    return refs


def standard_actions(view, tree, prefix, level):
    base = tree.get("action_base_path") or ""
    refs = standard_action_refs(tree)
    roots = []
    for container, key in refs:
        paths = action_paths(base + container[key], f"EnemyDsl/{key}")
        if len(paths) != 1:
            raise ValueError(f"EnemyDsl/{key}: an action reference must resolve to one program")
        roots.extend(paths)
    mapping, resources, positions = isolate_programs(view, prefix, roots, level, element=tree.get("element"))
    if refs:
        tree["action_base_path"] = prefix
    for (container, key), program in zip(refs, roots):
        container[key] = mapping[program].removeprefix(prefix)
    return resources, positions
