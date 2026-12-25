"""Author and trace the supported native GeneralBoss state edges."""
from __future__ import annotations

from collections import deque
import math
import re

from . import schema as s
from .behavior_model import STATES, marker_actions
from .parameters import join

NONE = "(None)"
HP_COLUMNS = (45, 52, 59)
TRIAL_KINDS = {"DirectAttack": "0", "Skill": "1", "PowerFlip": "2", "SkillChain": "3"}
STATE_ID = re.compile(r"[1-4]/[^/,\r\n]+")
INT_MAX = 2**31 - 1


def fields(value, allowed, where):
    if not isinstance(value, dict) or value.keys() - set(allowed):
        raise ValueError(f"{where}: unexpected fields or invalid object")
    return value


def state_id(value, where, group=None):
    if (not isinstance(value, str) or STATE_ID.fullmatch(value) is None
            or not s.present(value[2:]) or (group is not None and value[0] != group)):
        raise ValueError(f"{where}: invalid native state target {value!r}, expected group/state")
    return value


def positive_int(value, where):
    if type(value) is not int or not 0 < value <= INT_MAX:
        raise ValueError(f"{where}: expected a positive native integer")
    return value


def one_row(text, where, minimum=1):
    rows = s.parse_rows(text) if isinstance(text, str) else []
    if len(rows) != 1 or len(rows[0]) < minimum:
        raise ValueError(f"{where}: missing or malformed native row (at least {minimum} columns)")
    return rows[0]


def _target(edit, where, group):
    return state_id(edit.get("to"), where, group)[2:]


def _edit_trial(row, trial, where, group):
    if trial is None:
        row[22:27] = [NONE, "", "", "", ""]
        return
    fields(trial, ("kind", "threshold", "to", "showCountdown", "winceWhenPrevented"), where)
    kind = trial.get("kind")
    if kind is not None and (not isinstance(kind, str) or kind not in TRIAL_KINDS):
        raise ValueError(f"{where}: unsupported HitCountCheck kind {kind!r}")
    native = TRIAL_KINDS[kind] if kind is not None else row[22]
    if native not in TRIAL_KINDS.values():
        raise ValueError(f"{where}: a new HitCountCheck requires its kind")
    count = positive_int(trial.get("threshold"), where + "/threshold")
    if native == "3" and not 4 <= count <= 9:
        raise ValueError(f"{where}: SkillChain threshold must be 4..9")
    flags = []
    for column, name in [(24, "showCountdown"), (25, "winceWhenPrevented")]:
        value = trial.get(name, row[column].lower() == "true")
        if type(value) is not bool or (name not in trial and row[column].lower() not in {"true", "false"}):
            raise ValueError(f"{where}/{name}: a native boolean is required")
        flags.append(str(value).lower())
    row[22:27] = [native, str(count), *flags, _target(trial, where, group)]


def _edit_state(row, edit, key):
    group = key[0]
    if "markerSequence" in edit:
        sequence = edit["markerSequence"]
        if not isinstance(sequence, str) or not s.present(sequence):
            raise ValueError(f"{key}/c3: expected an existing marker sequence")
        row[3] = sequence
    if "time" in edit:
        time = edit["time"]
        if time is None:
            row[29:34] = [NONE, "", "", "", NONE]
            row[46:48] = ["0", ""]
        else:
            fields(time, ("frames", "to"), key + "/time")
            frames = positive_int(time.get("frames"), key + "/time/frames")
            row[29:34] = ["0", "", _target(time, key + "/time", group), "", NONE]
            row[46:48] = ["2", str(frames)]
    if "trial" in edit:
        _edit_trial(row, edit["trial"], key + "/trial", group)
    if "hpNext" in edit:
        next_group = str(int(group) + 1)
        value = edit["hpNext"]
        row[14] = NONE if value is None else state_id(value, key + "/c14", next_group)[2:]


def _ratio(value, where):
    if type(value) not in {int, float} or not 0 < value < 1 or not math.isfinite(value):
        raise ValueError(f"{where}: expected an HP ratio strictly between 0 and 1")
    return value


def edit_hp(row, phases):
    if not isinstance(phases, list) or len(phases) > len(HP_COLUMNS):
        raise ValueError("hpPhases: expected at most three native GeneralBoss HP thresholds")
    for group, column in enumerate(HP_COLUMNS, 2):
        if group - 2 >= len(phases):
            row[column:column + 7] = [NONE] * 7
            continue
        where = f"hpPhases/{group}/c{column}"
        phase = fields(phases[group - 2], ("entry", "ratio"), where)
        entry = state_id(phase.get("entry"), where, str(group))[2:]
        ratio = _ratio(phase.get("ratio"), where)
        if not s.present(row[column]):
            row[column:column + 7] = [entry, NONE, str(ratio), "0", NONE, NONE, NONE]
        else:
            row[column] = entry
            row[column + 2] = str(ratio)


def state_rows(tree, edits, removals):
    if not isinstance(tree, dict) or not tree:
        raise ValueError("GeneralBoss routine is missing")
    rows = {}
    for path, text in s.iter_leaves(tree):
        key = state_id("/".join(path), STATES)
        rows[key] = one_row(text, key, 53)
    if not isinstance(edits, list) or not isinstance(removals, list):
        raise ValueError("states/removeStates: expected arrays")
    templates = rows.copy()
    changed = set()
    for edit in edits:
        fields(edit, ("id", "template", "markerSequence", "time", "trial", "hpNext"), "states")
        key = state_id(edit.get("id"), "states")
        if key in changed:
            raise ValueError(f"{key}: repeated state edit")
        changed.add(key)
        template = state_id(edit["template"], key + "/template") if "template" in edit else key
        if template not in templates or (key in templates and template != key):
            raise ValueError(f"{key}: invalid native template {template}")
        row = templates[template].copy()
        _edit_state(row, edit, key)
        rows[key] = row
    for value in removals:
        key = state_id(value, "removeStates")
        if key in changed or key not in rows:
            raise ValueError(f"{key}: cannot remove an unknown or edited state")
        del rows[key]
    return rows


def _targets(value):
    return [target for target in value.split(",") if s.present(target)]


def _hp_entries(boss):
    entries, previous = {}, 1.0
    for group, column in enumerate(HP_COLUMNS, 2):
        name = s.cell(boss, column)
        if not s.present(name):
            continue
        where = f"GeneralBoss c{column + 2}"
        try:
            ratio = _ratio(float(s.cell(boss, column + 2)), where)
        except ValueError as exc:
            raise ValueError(f"{where}: invalid HP ratio") from exc
        if len(entries) != group - 2 or ratio >= previous:
            raise ValueError(f"{where}: HP ratios must be consecutive and strictly descending")
        entries[str(group)] = (name, ratio, column)
        previous = ratio
    return entries


def _termination(row, key, variables):
    kind, value = row[46:48]
    if kind == "5":
        # ReferTo uses EnemySourceBase.specialVariables, separate from the
        # GeneralBoss variable table used by TimeVariable, LoopVariable and MoveVariable.
        raise ValueError(f"{key}/c47: ReferTo requires an encounter special variable {value!r}")
    if kind in {"6", "7", "8"}:
        if value not in variables:
            raise ValueError(f"{key}/c47: missing termination variable {value!r}")
        value = variables[value]
    if kind in {"2", "3", "6", "7"}:
        try:
            frames = float(value)
        except ValueError as exc:
            raise ValueError(f"{key}/c47: invalid Time/Loop count {value!r}") from exc
        if not 1 <= frames <= INT_MAX or (kind in {"2", "3"} and frames != int(frames)):
            raise ValueError(f"{key}/c47: invalid Time/Loop count {value!r}")
        if kind in {"3", "7"} and not s.present(row[2]):
            raise ValueError(f"{key}/c2: Loop requires an animation")
        if kind in {"2", "6"} and s.present(row[48]):
            try:
                scaled = frames * float(row[48])
            except ValueError as exc:
                raise ValueError(f"{key}/c48: invalid time scaling") from exc
            if not 1 <= scaled <= INT_MAX:
                raise ValueError(f"{key}/c48: time scaling must retain a positive frame count")
        return kind, int(frames)
    if kind not in {"0", "1", "4", "8"}:
        raise ValueError(f"{key}/c46: unsupported native termination {kind!r}")
    return kind, None


def _reject_unbounded(rows, edges):
    outgoing = {key: [] for key in rows}
    incoming = dict.fromkeys(rows, 0)
    for edge in edges:
        if edge["bounded"]:
            continue
        outgoing[edge["from"]].append(edge["to"])
        incoming[edge["to"]] += 1
    ready = deque(key for key in rows if incoming[key] == 0)
    while ready:
        for target in outgoing[ready.popleft()]:
            incoming[target] -= 1
            if incoming[target] == 0:
                ready.append(target)
    if any(incoming.values()):
        # A remaining node has a predecessor in the cycle or downstream of it.
        sources = {edge["to"]: edge for edge in edges if not edge["bounded"]
                   and incoming[edge["from"]] and incoming[edge["to"]]}
        current, visited = next(key for key in rows if incoming[key]), set()
        while current not in visited:
            visited.add(current)
            current = sources[current]["from"]
        edge = sources[current]
        raise ValueError(f'{edge["location"]}: unbounded state cycle {edge["from"]} -> {current}')


def trace(boss, rows, timeline, watches, variables):
    sequences = {seq["name"]: seq for seq in timeline.get("sequences", [])}
    hp = _hp_entries(boss)
    edges, markers = [], []
    initial = f"1/{boss[43]}"

    def require(target, where):
        if target not in rows:
            raise ValueError(f"{where}: missing state {target}")
        return target

    def edge(source, target, kind, where, bounded, **extra):
        require(target, where)
        edges.append({"from": source, "to": target, "kind": kind, "location": where,
                      "bounded": bounded, **extra})

    require(initial, "GeneralBoss c43")
    if s.present(boss[44]):
        require(f"1/{boss[44]}", "GeneralBoss c44")
    for group, (entry, _, column) in hp.items():
        require(f"{group}/{entry}", f"GeneralBoss c{column}")
        if s.present(boss[column + 1]):
            require(f"{group}/{boss[column + 1]}", f"GeneralBoss c{column + 1}")

    for key, row in rows.items():
        group = key[0]
        term, value = _termination(row, key, variables)
        sequence = sequences.get(row[3])
        if s.present(row[3]) and sequence is None:
            raise ValueError(f"{key}/c3: dangling marker sequence {row[3]!r}")
        slots = {slot: boss[110 + slot] for slot in range(1, 51)}
        for action in marker_actions(timeline, sequence, slots):
            if not action["dsl"]:
                raise ValueError(f'{key}/c3/{row[3]}/enemy_action{action["slot"]}: dangling marker slot')
            markers.append({"state": key, "sequence": row[3], **action})
        if s.present(row[14]):
            next_group = str(int(group) + 1)
            if next_group not in hp:
                raise ValueError(f"{key}/c14: missing native HP threshold for group {next_group}")
            _, ratio, column = hp[next_group]
            edge(key, f"{next_group}/{row[14]}", "hp", key + "/c14", True,
                 hpRatio=ratio, thresholdColumn=column + 2)
        timer = term in {"2", "3", "6", "7"} and not s.present(row[33])
        if row[22] in TRIAL_KINDS.values():
            count = int(row[23]) if re.fullmatch(r"[0-9]{1,10}", row[23]) else 0
            positive_int(count, key + "/c23")
            if row[22] == "3" and not 4 <= count <= 9:
                raise ValueError(f"{key}/c23: SkillChain threshold must be 4..9")
        columns = [(c, "backtrack", True, {}) for c in (40, 41, 42, 43)]
        if s.present(row[16]):
            columns.append((21, "damageTrial", True, {}))
        if row[22] in TRIAL_KINDS.values():
            columns.append((26, "hitCountTrial", True,
                            {"threshold": count, "trialKind": row[22]}))
        test = row[29]
        if test == "15":
            raise ValueError(f"{key}/c30: fixed GeneralBossAlive identity {row[30]!r}")
        if s.present(test):
            detail = {"frames": value} if term in {"2", "6"} and timer else {}
            if detail and term in {"2", "6"} and s.present(row[48]):
                detail["singlePlayTimeScale"] = float(row[48])
            kind = "time" if detail else "native"
            if test not in {"11", "18"}:
                columns.append((31, kind, timer, detail))
            if test != "0":
                columns.append((32, kind, timer, detail))
        for column, kind, bounded, detail in columns:
            for name in _targets(row[column]):
                edge(key, f"{group}/{name}", kind, f"{key}/c{column}", bounded, **detail)

    for path, text in s.iter_leaves(watches):
        where = "watch/" + "/".join(path)
        for row in s.parse_rows(text):
            group = s.cell(row, 1)
            if group not in {"0", "1", "2", "3", "4"}:
                raise ValueError(f"{where}/c1: invalid watch subroutine")
            group_rows = [key for key in rows if group in {"0", key[0]}]
            if not group_rows:
                raise ValueError(f"{where}/c1: missing watch subroutine {group}")
            if s.cell(row, 2) == "1":
                names = set(_targets(s.cell(row, 3)))
                absent = names - {key[2:] for key in group_rows}
                if absent:
                    raise ValueError(f"{where}/c3: missing watched states {', '.join(sorted(absent))}")
                group_rows = [key for key in group_rows if key[2:] in names]
            if s.cell(row, 14) == "0":
                for source in group_rows:
                    for name in _targets(s.cell(row, 15)):
                        # Native watch application flags reset on state change.
                        # A still-matching HP watch never proves a loop is bounded.
                        edge(source, f"{source[0]}/{name}", "watch", where + "/c15", False)

    _reject_unbounded(rows, edges)
    outgoing = {key: [] for key in rows}
    for item in edges:
        outgoing[item["from"]].append(item["to"])
    reachable, todo = set(), [initial]
    while todo:
        key = todo.pop()
        if key not in reachable:
            reachable.add(key)
            todo.extend(outgoing[key])
    if reachable != rows.keys():
        raise ValueError("unreachable phase states from " + initial + ": " + ", ".join(sorted(rows.keys() - reachable)))
    return {"initial": initial, "states": sorted(reachable), "transitions": edges, "markers": markers}


def encoded_states(rows):
    return {tuple(key.split("/", 1)): join(row) for key, row in rows.items()}
