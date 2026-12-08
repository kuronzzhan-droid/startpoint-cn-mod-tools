"""Keep effective Unity reads separate from delivery table preimages."""
from contextlib import contextmanager

import wf_quest_lib as codec
from wf.balance.rows import join_leaf, split_leaf
from wf.text.edit import _encode

from .clone_tables import insert, rows
from .drafts import DraftError, sha256
from .source import StudioSource


class CharacterBase:
    def __init__(self, base, source):
        self.base = base
        self.official = source
        self.effective_version = source.version
        self.inputs = {}
        self.source = AuthoringSource(self, official_root=getattr(source, "official_root", None))
        self._targets = {}

    def target(self, logical):
        if logical not in self._targets:
            raw = self.base.read(logical)
            self._targets[logical] = raw
            self.inputs["target/" + logical] = sha256(raw) if raw is not None else None
        return self._targets[logical]

    def read_raw(self, logical):
        if logical.endswith(".orderedmap"):
            table = self.base.tables.read(logical)
            current = self.target(logical)
            value = None if table is None else (table.rows if table.leaf is None or table.rows else table.leaf)
            raw = (current if current is not None and codec.parse_node(current) == value else
                   codec.build_node(value) if value is not None else None)
        else:
            raw = self.target(logical)
        self.inputs["effective/" + logical] = sha256(raw) if raw is not None else None
        if raw is None:
            raise FileNotFoundError(logical)
        return raw, "unity"

    def read_root(self, root, logical):
        # K01 follows Player resolution, including platform PNG fallbacks.
        return self.source.raw(logical)


class AuthoringSource(StudioSource):
    def read_root(self, root, logical):
        return self.view.read_root(root, logical)


@contextmanager
def open_character_base(source, unity_base=None):
    from .devrun import load_devrun_config
    from .devrun_base import open_unity_base

    if unity_base is not None:
        if unity_base.version not in (None, source.version):
            raise DraftError("Character authoring Unity base version differs from baseView")
        yield CharacterBase(unity_base, source)
        return
    with open_unity_base(load_devrun_config(), version=source.version) as unity:
        with open_character_base(source, unity) as base:
            yield base


def require_input_hashes(actual, expected):
    for name in sorted(actual.keys() & expected.keys()):
        if actual[name] != expected[name]:
            raise DraftError(f"Character authoring base changed: {name} ({expected[name]} → {actual[name]})")


def _merge_leaf(before, current, after, location):
    if after == before:
        return current
    if current == before or current == after:
        return after
    if isinstance(before, dict) and isinstance(current, dict) and isinstance(after, dict):
        merged = dict(current)
        for key in before.keys() | after.keys():
            new = _merge_leaf(before.get(key), current.get(key), after.get(key), f"{location}/{key}")
            if new is None:
                merged.pop(key, None)
            else:
                merged[key] = new
        return merged
    if all(isinstance(value, str) for value in (before, current, after)):
        old_rows, live_rows, new_rows = (split_leaf(value, location) for value in (before, current, after))
        if len(old_rows) == len(live_rows) == len(new_rows):
            for i, (old, live, new) in enumerate(zip(old_rows, live_rows, new_rows), 1):
                if len(old) != len(live) or len(old) != len(new):
                    break
                for col, (expected, present, value) in enumerate(zip(old, live, new)):
                    live[col] = _merge_cell(expected, present, value, f"{location}/row {i}/c{col}")
            else:
                return join_leaf(current, live_rows)
    raise DraftError(f"{location}: conflicting table edits")


def _merge_cell(before, current, after, location):
    if after == before:
        return current
    if current == before or current == after:
        return after
    raise DraftError(f"{location}: expected {before!r}, found {current!r}, requested {after!r}")


class CandidateTables:
    """Stage key-level additions and compose column edits against their own preimages."""

    def __init__(self, base):
        self.base = base
        self.tables = {}

    def raw(self, logical):
        if logical in self.tables:
            return self.tables[logical]
        return self.base.source.raw(logical)

    def selected(self, logicals):
        return {logical: self.raw(logical) for logical in logicals}

    def add(self, additions):
        for logical, entries in additions.items():
            self.tables[logical] = insert(self.raw(logical) or codec.build_node({}), entries, logical)

    def merge(self, logical, before, edited):
        current = self.raw(logical)
        if current == before:
            self.tables[logical] = edited
        else:
            current_values = codec.parse_node(current)
            merged = _merge_leaf(codec.parse_node(before), current_values, codec.parse_node(edited), logical)
            self.tables[logical] = _encode(current, current_values, merged)

    def members(self):
        result = {}
        for logical, current in self.tables.items():
            before = self.base.source.raw(logical)
            original = rows(before, logical) if before is not None else {}
            final = rows(current, logical)
            # Existing rows belong to the base. Use its exact target bytes and
            # carry only the newly authored leaves into the replacement file.
            if any(final.get(key) != raw for key, raw in original.items()):
                raise DraftError(f"{logical}: formal character draft changed an existing base key")
            additions = {key: raw for key, raw in final.items() if key not in original}
            if additions:
                target = self.base.target(logical) or codec.build_node({})
                result["common", logical] = insert(target, additions, logical)
        return result
