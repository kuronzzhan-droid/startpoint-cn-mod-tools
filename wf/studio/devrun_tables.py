"""Merged master tables and collision evidence in P3's probe order."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import json
import struct
import zlib

from wf.deliver.changeset import relative_path
from wf.boss.edit_state import parse_native_node

from .drafts import DraftError


_SUFFIX = ".orderedmap"


def _probe_group(stem, exact):
    return tuple(dict.fromkeys(path + _SUFFIX for path in
                               (stem + "_bundled", stem + "_iosbundled", stem, exact)))


def master_groups(logical):
    stem = relative_path(logical).removesuffix(_SUFFIX)
    main = stem.removesuffix("_iosbundled").removesuffix("_bundled")
    if main.startswith("master/"):
        return (_probe_group(main, stem),)
    return (_probe_group("master/" + main, "master/" + stem), _probe_group(main, stem))


@dataclass
class UnityMaster:
    rows: dict
    owners: dict
    leaf: str | None = None

    def occupied(self, key):
        return tuple(self.owners.get(str(key), ()))


def _add_missing(rows, extra):
    for key, value in extra.items():
        if key not in rows:
            rows[key] = value
        elif isinstance(rows[key], dict) and isinstance(value, dict):
            _add_missing(rows[key], value)


def _decode(raw, logical):
    try:
        return deepcopy(parse_native_node(raw, logical))
    except (ValueError, TypeError, struct.error, zlib.error) as exc:
        raise DraftError(f"Unity 基底表无法解码：{logical}：{exc}") from exc


class UnityTables:
    def __init__(self, base):
        self.base = base

    def read(self, logical, *, compat_name=None) -> UnityMaster | None:
        for group in master_groups(logical):
            merged = UnityMaster({}, {})
            found = False
            for path in group:
                raw = self.base.read(path)
                if raw is None:
                    continue
                found = True
                part = _decode(raw, path)
                if isinstance(part, dict):
                    merged.rows.update(part)
                    for key in part:
                        merged.owners.setdefault(key, []).append(path)
                elif merged.leaf is None:
                    merged.leaf = part
            main = group[2]
            corridor = self.base.corridor_asset(main)
            if corridor is not None:
                part = _decode(corridor.raw, main)
                if not isinstance(part, dict):
                    raise DraftError(f"Unity 回廊补表需要 orderedmap：{main}")
                found = True
                _add_missing(merged.rows, part)
                for key in part:
                    merged.owners.setdefault(key, []).append("sr005:" + main)
            if found:
                return merged
        path = self._compat_path(compat_name)
        if path:
            raw = self.base.read(path)
            if raw is not None:
                part = json.loads(raw)
                if isinstance(part, dict):
                    return UnityMaster(part, {key: [path] for key in part})
        return None

    def _compat_path(self, compat_name):
        if compat_name:
            index = self.base.read("compat/masters/index.json")
            entry = json.loads(index).get(compat_name, {}) if index is not None else {}
            if path := entry.get("file"):
                return "compat/masters/" + relative_path(path)
        return None

    def snapshot(self, logical, *, compat_name=None):
        """Bind probe files (including missing variants) and SR-005 table inputs."""
        paths = set()
        for group in master_groups(logical):
            paths.update((*group, "sr005:" + group[2]))
        if compat_name:
            paths.add("compat/masters/index.json")
            if path := self._compat_path(compat_name):
                paths.add(path)
        return self.base.snapshot(paths)
