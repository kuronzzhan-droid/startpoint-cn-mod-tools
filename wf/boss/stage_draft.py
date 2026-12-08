"""Allocation and assertion-first compilation for an independent stage draft."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import json
from typing import Callable

import wf_quest_lib as codec
from wf.deliver.changeset import relative_path
from wf.text.edit import _encode

from . import schema as s
from .behavior_identity import STATES, WATCH
from .edit_state import BossEditState, BossInputDrift, digest, freeze_tree, leaf, parse_native_node, put
from .identity import safe_id
from .scene_types import AQ
from .stage_numbering import LIMITS, next_id, numeric_keys, start_segment
from .template import REWARD_FILES

ENCOUNTER_TABLES = {"fieldData": s.FIELD_DATA, "field": s.FIELD, "zone": s.ZONE}
BOSS_TABLES = (s.GENERAL_BOSS, s.STANDARD_BOSS, STATES, WATCH,
               "master/battle/boss/general_boss_variable.orderedmap")
QUEST_MIRRORS = tuple(f"assets/{name}.json" for name in (
    "boss_battle_quest", "boss_battle_quest_cnmod", "hard_multi_event_quest",
    "practice_quest", "advent_event_quest",
))


def allocation(quest, reward=None):
    stem = f"studio_stage_{quest}"
    return {"quest": quest, "fieldData": f"{stem}_field_data", "field": f"{stem}_field",
            "zone": f"{stem}_zone", "boss": f"{stem}_boss", "reward": reward or quest,
            "terrain": f"battle/terrain/studio/stage_{quest}.amf3.deflate",
            "resourceNamespace": f"studio/stage_{quest}/"}


def stage_base(source):
    """K01 supplies the versioned effective Unity view; tests supply the same protocol."""
    base = getattr(source, "stage_base", None)
    if base is None:
        raise ValueError("副本草稿需要 K01 提供有效 Unity 基底")
    return base


class StageState(BossEditState):
    def __init__(self, source, *, server_dir=None, capture_base_inputs=False):
        super().__init__(source, server_dir=server_dir)
        self.effective_inputs = {} if capture_base_inputs else None

    def effective_table(self, logical):
        if self.effective_inputs is not None:
            for path, match in self.base.tables.snapshot(logical).items():
                if self.effective_inputs.setdefault(path, match) != match:
                    raise BossInputDrift(path)
        return self.base.tables.read(logical)

    def raw(self, logical):
        raw = super().raw(logical)
        # A missing resource is an asserted preimage, including for read-only inputs.
        self.original.setdefault(logical, raw)
        return raw

    def readonly_table(self, logical):
        if logical not in self.trees:
            raw = self.raw(logical)
            tree = {} if raw is None else parse_native_node(raw, logical)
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
        before = {} if raw is None else parse_native_node(raw, logical)
        encoded = codec.build_node(after) if raw is None else _encode(raw, before, after)
        if parse_native_node(encoded, logical) != after:
            raise ValueError(f"stage table roundtrip mismatch: {logical}")
        if encoded == raw or (raw is None and not after):
            self.client.pop(logical, None)
        else:
            self.client[logical] = encoded
        self.trees[logical] = freeze_tree(after)
        self.changes.extend({"table": logical, "path": list(edit.path), "old": edit.before, "new": edit.after}
                            for edit in edits)


def allocate_stage(state, requested, reservations, *, reward=None, segments=None, creating=False):
    if requested is not None:
        safe_id(f"stage:{requested}")
    if reward is not None and (not numeric_keys([reward]) or not 1 <= int(reward) <= LIMITS["reward"]):
        raise ValueError("invalid stage reward ID")

    def tables(logical):
        raw = state.readonly_table(logical)
        reader = getattr(state.base, "tables", None)
        effective = state.effective_table(logical) if reader is not None and (creating or reward is not None) else None
        return (raw, effective.rows) if effective is not None else (raw,)

    quests, rewards = set(), set()
    for kind, path in {**s.QUEST_TABLES, "advent": AQ}.items():
        for tree in tables(path):
            for key, text in s.iter_leaves(tree):
                if kind == "practice":
                    quests.add(key[-1])
                else:
                    quests.update(s.cell(row, 0) for row in s.parse_rows(text))
    for path in QUEST_MIRRORS:
        quests.update(state.server(path, required=False))
    for path in REWARD_FILES:
        rewards.update(state.server(path, required=False))
    for path in (s.SCORE_REWARD, s.RARE_SCORE_REWARD):
        for tree in tables(path):
            rewards.update(tree)

    encounter = {kind: set().union(*tables(path)) for kind, path in ENCOUNTER_TABLES.items()}
    bosses = set()
    for path in BOSS_TABLES:
        for table in tables(path):
            if path == WATCH:
                for kind in table.values():
                    if isinstance(kind, dict):
                        bosses.update(kind)
            else:
                bosses.update(table)

    def collisions(ids):
        occupied = [kind for kind, table in encounter.items() if ids[kind] in table]
        if ids["quest"] in quests or ids["quest"] in reservations["quests"]:
            occupied.append("quest")
        if ids["reward"] in rewards or ids["reward"] in reservations["rewards"]:
            occupied.append("reward")
        if ids["boss"] in bosses:
            occupied.append("boss")
        # Read only the accepted/explicit candidate's negative resource preimage.
        # Skipped occupied resource paths do not become dependencies of replay.
        if not occupied and state.raw(ids["terrain"]) is not None:
            occupied.append("terrain")
        return occupied

    if not creating:
        ids = allocation(requested, reward)
        if occupied := collisions(ids):
            raise ValueError(f"stage ID collision {requested}: {', '.join(occupied)}")
        return ids, None

    base_ids = {"quest": numeric_keys(quests), "reward": numeric_keys(rewards)}
    reserved_ids = {kind: numeric_keys(reservations[kind + "s"]) for kind in LIMITS}
    if segments is None:
        segments = {kind: start_segment(base_ids[kind], limit, reserved_ids[kind])
                    for kind, limit in LIMITS.items()}
    segments = {kind: segment.copy() for kind, segment in segments.items()}
    used = {kind: sorted(base_ids[kind] | reserved_ids[kind]) for kind in LIMITS}
    reward = str(next_id(segments["reward"], used["reward"]))
    if requested is not None and (occupied := collisions(allocation(requested, reward))):
        raise ValueError(f"stage ID collision {requested}: {', '.join(occupied)}")
    while True:
        quest = str(next_id(segments["quest"], used["quest"]))
        if requested is not None and requested != quest:
            raise ValueError(f"stage allocation must use the next available quest ID: {quest}")
        ids = allocation(quest, reward)
        segments["quest"]["next"] = int(quest) + 1
        if not collisions(ids):
            segments["reward"]["next"] = int(reward) + 1
            return ids, segments
        state.original.pop(ids["terrain"], None)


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
    occupied: Callable[[str, str], bool] | None = None
    reserved_products: frozenset[str] = frozenset()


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
