"""Materialize generated overlays without traversing directory reparse points."""
from __future__ import annotations

import json
import os
from pathlib import Path
import stat
import tempfile

from .drafts import DraftError


def atomic_write(path: Path, content: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fp:
        temporary = Path(fp.name)
        try:
            fp.write(content)
            fp.close()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def overlay_path(root: Path, rel: str) -> Path:
    relative = Path(rel)
    if not relative.parts or ".." in relative.parts or relative.anchor:
        raise DraftError(f"逻辑路径越界：{rel}")
    path = root
    for part in relative.parts:
        path /= part
        try:
            info = path.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise DraftError(f"开发数据路径含联接或重解析点：{rel}")
    if not path.parent.resolve().is_relative_to(root.resolve()):
        raise DraftError(f"逻辑路径越界：{rel}")
    return path


def write_overlay(root: Path, desired: dict[str, bytes], *, manifest: Path | None = None):
    """The journal retains ownership of generated files even after interrupted writes."""
    previous = set()
    if manifest is not None and manifest.exists():
        previous = set(json.loads(manifest.read_text(encoding="utf-8")))
    destinations = {rel: overlay_path(root, rel) for rel in sorted(desired)}
    if manifest is not None:
        atomic_write(manifest, json.dumps(sorted(previous | desired.keys())).encode("utf-8"))
    written, unchanged, deleted = [], [], []
    for rel, dest in destinations.items():
        raw = desired[rel]
        if dest.is_file() and dest.read_bytes() == raw:
            unchanged.append(rel)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(dest, raw)
        written.append(rel)
    retained = set(desired)
    for rel in sorted(previous - desired.keys()):
        try:
            stale = overlay_path(root, rel)
        except DraftError:
            retained.add(rel)
            continue
        if stale.is_file():
            stale.unlink()
            deleted.append(rel)
    if manifest is not None:
        atomic_write(manifest, json.dumps(sorted(retained)).encode("utf-8"))
    return written, unchanged, deleted
