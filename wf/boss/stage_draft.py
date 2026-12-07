"""Allocation and assertion-first compilation for an independent stage draft."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import json
from typing import Callable

import wf_mod_tool
import wf_quest_lib as codec
from wf.deliver.changeset import relative_path
from wf.text.edit import _encode

from . import schema as s
from .behavior_identity import STATES, WATCH
from .edit_state import BossEditState, digest, freeze_tree, leaf, parse_readonly_node, put
from .identity import safe_id
from .scene_types import AQ
from .template import REWARD_FILES

ENCOUNTER_TABLES = {"fieldData": s.FIELD_DATA, "field": s.FIELD, "zone": s.ZONE}
BOSS_TABLES = (s.GENERAL_BOSS, s.STANDARD_BOSS, STATES, WATCH,
               "master/battle/boss/general_boss_variable.orderedmap")
QUEST_MIRRORS = tuple(f"assets/{name}.json" for name in (
    "boss_battle_quest", "boss_battle_quest_cnmod", "hard_multi_event_quest",
    "practice_quest", "advent_event_quest",
))


def allocation(quest):
    stem = f"studio_stage_{quest}"
    return {"quest": quest, "fieldData": f"{stem}_field_data", "field": f"{stem}_field",
            "zone": f"{stem}_zone", "boss": f"{stem}_boss", "reward": quest,
            "terrain": f"battle/terrain/studio/stage_{quest}.amf3.deflate",
            "resourceNamespace": f"studio/stage_{quest}/"}


def stage_base(source):
    """K01 supplies the versioned effective Unity view; tests supply the same protocol."""
    base = getattr(source, "stage_base", None)
    if base is None:
        raise ValueError("副本草稿需要 K01 提供有效 Unity 基底")
    return base


def _parse_table(raw, logical):
    try:
        return parse_readonly_node(raw)
    except ValueError:
        # The legacy decoder rejects zero-key maps, including nested empty wave groups.
        node = wf_mod_tool.read_orderedmap_raw_rows_from_bytes(raw, logical)
        return freeze_tree({key: _parse_table(child, logical) for key, child in zip(node.keys, node.rows)})


class StageState(BossEditState):
    def raw(self, logical):
        raw = super().raw(logical)
        # A missing resource is an asserted preimage, including for read-only inputs.
        self.original.setdefault(logical, raw)
        return raw

    def readonly_table(self, logical):
        if logical not in self.trees:
            raw = self.raw(logical)
            tree = {} if raw is None else _parse_table(raw, logical)
            if not isinstance(tree, dict):
                raise ValueError(f"expected an orderedmap: {logical}")
            self.trees[logical] = freeze_tree(tree)
        return self.trees[logical]

    def apply_table_edits(self, logical, edits):
        after = self.table(logical)
        for edit in edits:
            if edit.after is None:
                del leaf(after, edit.path[:-1])[edit.path[-1]]
            else:
                put(after, edit.path, edit.after)
        raw = self.original[logical]
        before = {} if raw is None else _parse_table(raw, logical)
        encoded = codec.build_node(after) if raw is None else _encode(raw, before, after)
        if _parse_table(encoded, logical) != after:
            raise ValueError(f"stage table roundtrip mismatch: {logical}")
        if encoded == raw or (raw is None and not after):
            self.client.pop(logical, None)
        else:
            self.client[logical] = encoded
        self.trees[logical] = freeze_tree(after)
        self.changes.extend({"table": logical, "path": list(edit.path), "old": edit.before, "new": edit.after}
                            for edit in edits)


def allocate_stage(state, requested, reservations):
    if requested is not None:
        safe_id(f"stage:{requested}")
    quests = set(reservations["quests"])
    rewards = set(reservations["rewards"])
    for kind, path in {**s.QUEST_TABLES, "advent": AQ}.items():
        for key, text in s.iter_leaves(state.readonly_table(path)):
            if kind == "practice":
                quests.add(key[-1])
            else:
                quests.update(s.cell(row, 0) for row in s.parse_rows(text))
    for path in QUEST_MIRRORS:
        quests.update(state.server(path, required=False))
    for path in REWARD_FILES:
        rewards.update(state.server(path, required=False))
    for path in (s.SCORE_REWARD, s.RARE_SCORE_REWARD):
        rewards.update(state.readonly_table(path))

    encounter = {kind: state.readonly_table(path) for kind, path in ENCOUNTER_TABLES.items()}
    bosses = set()
    for path in BOSS_TABLES:
        table = state.readonly_table(path)
        if path == WATCH:
            for kind in table.values():
                if isinstance(kind, dict):
                    bosses.update(kind)
        else:
            bosses.update(table)

    candidates = (requested,) if requested is not None else map(str, range(1, 1_000_000_000))
    for quest in candidates:
        ids = allocation(quest)
        occupied = [kind for kind, table in encounter.items() if ids[kind] in table]
        if quest in quests:
            occupied.append("quest")
        if ids["reward"] in rewards:
            occupied.append("reward")
        if ids["boss"] in bosses:
            occupied.append("boss")
        # Read only the accepted/explicit candidate's negative resource preimage.
        # Skipped occupied resource paths do not become dependencies of replay.
        if not occupied and state.raw(ids["terrain"]) is not None:
            occupied.append("terrain")
            if requested is None:
                state.original.pop(ids["terrain"], None)
        if not occupied:
            return ids
        if requested is not None:
            raise ValueError(f"stage ID collision {quest}: {', '.join(occupied)}")
    raise ValueError("no free stage ID")


@dataclass(frozen=True)
class TableEdit:
    logical: str
    path: tuple[str, ...]
    before: str | None
    after: str | None


@dataclass(frozen=True)
class ResourceEdit:
    logical: str
    before_sha256: str | None
    after: bytes


@dataclass(frozen=True)
class ServerEdit:
    target: str
    key: str
    before_sha256: str | None
    after: object
    delete: bool = False


@dataclass(frozen=True)
class StageDelta:
    tables: tuple[TableEdit, ...] = ()
    resources: tuple[ResourceEdit, ...] = ()
    servers: tuple[ServerEdit, ...] = ()
    checks: tuple[dict, ...] = ()


@dataclass(frozen=True)
class StageInputs:
    """Read-only candidate access. A compiler returns edits instead of mutating its inputs."""
    raw: Callable[[str], bytes | None]
    table: Callable[[str], dict]
    server: Callable[..., dict]
    checks: tuple[dict, ...] = ()


def server_key_sha256(document, key):
    if key not in document:
        return None
    value = json.dumps(document[key], ensure_ascii=False, sort_keys=True, allow_nan=False,
                       separators=(",", ":"))
    return digest(value.encode("utf-8"))


def _ordered(edits, key):
    ordered = sorted(edits, key=key)
    keys = [key(edit) for edit in ordered]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate target in stage delta")
    return ordered


def _preimage(target, actual, expected):
    if actual != expected:
        raise ValueError(f"stage delta preimage mismatch: {target}")


def merge_delta(state, ids, delta):
    """Check the entire delta against the current replay step before merging it."""
    if not isinstance(delta, StageDelta):
        raise ValueError("stage compiler must return StageDelta")
    if any(check["blocking"] for check in delta.checks):
        return
    tables = _ordered(delta.tables, lambda edit: (edit.logical, edit.path))
    resources = _ordered(delta.resources, lambda edit: edit.logical)
    servers = _ordered(delta.servers, lambda edit: (edit.target, edit.key))
    table_paths = {edit.logical for edit in tables}
    for edit, following in zip(tables, tables[1:]):
        if following.logical == edit.logical and following.path[:len(edit.path)] == edit.path:
            raise ValueError(f"overlapping stage table targets: {edit.logical}/{'/'.join(edit.path)}")
    for edit in tables:
        label = f"{edit.logical}/{'/'.join(edit.path)}"
        if (relative_path(edit.logical) != edit.logical or not edit.logical.startswith("master/")
                or not edit.logical.endswith(".orderedmap") or not edit.path
                or any(not part for part in edit.path)):
            raise ValueError(f"invalid stage table target: {label}")
        tree = state.readonly_table(edit.logical)
        actual = leaf(tree, edit.path)
        if any((parent := leaf(tree, edit.path[:i])) is not None and not isinstance(parent, dict)
               for i in range(1, len(edit.path))):
            raise ValueError(f"stage table path traverses a leaf: {label}")
        if isinstance(actual, dict) or (edit.after is not None and not isinstance(edit.after, str)):
            raise ValueError(f"stage table target must be a leaf: {label}")
        _preimage(label, actual, edit.before)
    for edit in resources:
        logical = edit.logical
        if (relative_path(logical) != logical or logical in table_paths or not logical.startswith("battle/")
                or logical.endswith(".orderedmap") or not isinstance(edit.after, bytes)):
            raise ValueError(f"invalid stage resource target: {logical}")
        if logical != ids["terrain"] and f"/{ids['resourceNamespace']}" not in logical:
            raise ValueError(f"stage resource target is outside its private namespace: {logical}")
        _preimage(logical, digest(state.raw(logical)), edit.before_sha256)
        if state.original[logical] is not None:
            raise ValueError(f"stage resource collision: {logical}")
    for edit in servers:
        target = edit.target
        if (relative_path(target) != target or not target.startswith("assets/") or not target.endswith(".json")
                or not isinstance(edit.key, str) or not edit.key):
            raise ValueError(f"invalid stage server target: {target}/{edit.key}")
        document = state.server(target, required=False)
        if not isinstance(document, dict):
            raise ValueError(f"stage server delta requires an object: {target}")
        _preimage(f"{target}/{edit.key}", server_key_sha256(document, edit.key), edit.before_sha256)
        if not edit.delete:
            json.dumps(edit.after, allow_nan=False)

    changed_tables = defaultdict(list)
    for edit in tables:
        if edit.before != edit.after:
            changed_tables[edit.logical].append(edit)
    for logical, edits in changed_tables.items():
        state.apply_table_edits(logical, edits)
    for edit in resources:
        state.set_raw(edit.logical, edit.after, new=edit.before_sha256 is None)
    for edit in servers:
        if edit.delete:
            if edit.before_sha256 is not None:
                state.delete_server_keys(edit.target, [edit.key])
        else:
            raw = state.servers.get(edit.target)
            state.set_server_keys(edit.target, {edit.key: edit.after}, required=False)
            if raw is None and state.servers[edit.target] == state.server_original[edit.target]:
                del state.servers[edit.target]
