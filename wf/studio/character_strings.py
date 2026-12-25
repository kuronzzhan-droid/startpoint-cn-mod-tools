"""Private ability-string references and native InvokeSkill dependency closure."""
from __future__ import annotations

import zlib

import wf_client_legality
from wf.balance.rows import split_leaf
from wf.dsl.references import linked_programs, program_logical
from wf.dsl.sanitize import forbidden_629
from wf.text.model import ABILITY, CUSTOM, LEADER, custom_text
from wf.view.layout import col, mode_col

from .deliver_media import tree
from .ids import canonical
from .skill_template_validation import validate_tree

EMPTY = {"", "(None)"}


def bound_rows(state, cid):
    character = state.character(cid)
    for table, logical, keys in (("ability", ABILITY, character[19:25]),
                                 ("leader_ability", LEADER, character[17:18])):
        if all(key in EMPTY for key in keys):
            continue
        document = state.table(logical)
        for key in keys:
            if key in EMPTY:
                continue
            if key not in document:
                raise ValueError(f"{table}/{key}: bound ability key is missing")
            yield table, key, split_leaf(document[key], table)


def invoke_strings(table, rows):
    kind = col(table, "instant_content", "kind")
    string = col(table, "instant_content", "string_id")
    action = col(table, "instant_content", "action_path")
    for index, row in enumerate(rows):
        if row[mode_col(table)] == "0" and row[kind] == "629":
            yield index, row[string], row[action]


def private_references(bound, authored, shared):
    names, references = set(), set()
    for table, key, rows in bound:
        if (table, key) in authored:
            names.update(canonical("string_id", row[0]) for row in rows)
            references.update(canonical("string_id", sid) for _, sid, _ in invoke_strings(table, rows)
                              if sid not in EMPTY)
    return names - shared, (references | names) - shared


def validate_invokes(state, bound, authored, *, owned, shared, baseline_strings):
    """Resolve the exact action_path used by Unity, including transitive action calls."""
    custom = state.table(CUSTOM)
    for key in sorted(shared):
        if key not in baseline_strings or custom.get(key) != baseline_strings[key]:
            raise ValueError(f"custom_ability_string/{key}: shared reference must exist unchanged in the base")

    checked = set()
    for table, key, rows in bound:
        for index, sid, path in invoke_strings(table, rows):
            location = f"{table}/{key}/row {index} InvokeSkill"
            problems = wf_client_legality.invoke_skill_string_problems(rows[index], custom.keys(), table)
            if problems:
                raise ValueError(f"{location}: {problems[0]}")
            if sid not in custom:
                raise ValueError(f"{location}: unknown exact string key {sid!r}")
            if (table, key) in authored and sid not in owned | shared:
                raise ValueError(f"{location}: string {sid} requires private text or an explicit shared reference")
            if not custom_text(custom[sid]).strip():
                raise ValueError(f"{location}: string {sid} is empty")
            logical = program_logical(path)
            if logical is None:
                raise ValueError(f"{location}: invalid or missing action_path {path!r}")
            pending = [logical]
            while pending:
                logical = pending.pop()
                if logical in checked:
                    continue
                try:
                    program = tree(state.read_raw(logical)[0])
                    validate_tree(program)
                    problems = forbidden_629(program)
                    if problems:
                        raise ValueError(f"forbidden PF lifecycle command {problems[0]['command']}")
                except (ValueError, TypeError, KeyError, OSError, IndexError, zlib.error) as exc:
                    raise ValueError(f"{location}: {logical}: {exc}") from exc
                checked.add(logical)
                pending.extend(sorted(linked_programs(program) - checked, reverse=True))
