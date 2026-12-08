"""Candidate identity and K01 source binding shared by DevRun and P5."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
import json
from pathlib import Path
from typing import TYPE_CHECKING

from wf.deliver.changeset import relative_path, sha256

from .drafts import DraftError

if TYPE_CHECKING:
    from .devrun_base import BaseMatch


class DevRunInputError(DraftError):
    def __init__(self, message, *, logical=None, path=(), code="devrun_candidate_invalid"):
        self.message = message
        self.logical, self.path, self.code = logical, list(path), code
        location = "/".join([part for part in (logical, *map(str, path)) if part])
        super().__init__(f"{message}：{location}" if location and location not in message else message)

    def payload(self):
        return {"error": str(self), "code": self.code, "logical": self.logical, "keyPath": self.path}


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def manifest_hash(value):
    return sha256(canonical_json(value).encode("utf-8"))


@dataclass
class CompiledDevDraft:
    kind: str
    subject_id: str
    name: str
    revision: int | None
    members: dict[str, bytes]
    servers: dict[str, bytes]
    server_before: dict[str, str | None]
    member_before: dict[str, str] = field(default_factory=dict)
    base_version: str = ""
    base_inputs: dict[str, BaseMatch | None] = field(default_factory=dict)
    unity_preimages: dict[str, tuple[BaseMatch, ...]] = field(default_factory=dict)
    entry: dict | None = None
    server_inputs: dict[str, str | None] = field(default_factory=dict)
    trial: dict | None = None

    trial: dict | None = None

    def manifest(self):
        from .devrun_base import snapshot_digest

        return {
            "kind": self.kind, "subjectId": self.subject_id, "draft": self.name,
            "revision": self.revision, "version": self.base_version,
            "baseInputs": {path: asdict(match) if match else None
                           for path, match in self.base_inputs.items()},
            "baseSnapshotSha256": snapshot_digest(self.base_inputs),
            "unityPreimages": {path: [asdict(match) for match in matches]
                               for path, matches in self.unity_preimages.items()},
            "members": {path: sha256(raw) for path, raw in self.members.items()},
            "memberBefore": self.member_before,
            "servers": {path: sha256(raw) for path, raw in self.servers.items()},
            "serverBefore": self.server_before,
            **({"trial": self.trial} if self.trial is not None else {}),
            **({"entry": self.entry} if self.entry is not None else {}),
            **({"serverInputs": self.server_inputs} if self.server_inputs else {}),
        }

    @property
    def draft_hash(self):
        return manifest_hash(self.manifest())

    def binding(self):
        return {"revision": self.revision, "draftHash": self.draft_hash,
                "baseSnapshotSha256": self.manifest()["baseSnapshotSha256"],
                **({"entry": deepcopy(self.entry)} if self.entry is not None else {})}

    def entry_path(self, logical):
        if not self.entry:
            return []
        if logical == self.entry["logical"]:
            return self.entry["path"]
        table = self.entry["logical"].rsplit("/", 1)[-1].removesuffix(".orderedmap")
        return [str(self.entry["questId"])] if logical == f"assets/{table}.json" else []

    def require_binding(self, revision=None, draft_hash=None):
        if ((revision is not None and revision != self.revision)
                or (draft_hash is not None and draft_hash != self.draft_hash)):
            raise DraftError("草稿已更新或基底已变化，请重新读取并校验当前候选")


def has_unity_base(config):
    return any((config.repo, config.unity_tree, config.store_dir,
                config.unity_gate and config.unity_gate.is_file()))


def bind_candidate(draft, base):
    """Check the compiler's declared preimages and capture output-path sources."""
    _require_snapshot(draft, base)
    inputs = base.snapshot(draft.members)
    inputs.update(draft.base_inputs)
    preimages = {path: tuple(base.matches(path)) for path in draft.members}
    return replace(draft, base_inputs=inputs, unity_preimages=preimages)


def _require_snapshot(draft, base):
    try:
        base.require_snapshot(draft.base_inputs)
    except DevRunInputError as exc:
        raise DevRunInputError(exc.message, logical=exc.logical, path=draft.entry_path(exc.logical),
                               code=exc.code) from exc


def require_client_base(draft, base):
    _require_snapshot(draft, base)
    for path, matches in draft.unity_preimages.items():
        if tuple(base.matches(path)) != matches:
            raise DevRunInputError("Unity 基底发布前像已变化", logical=path,
                                   path=draft.entry_path(path), code="devrun_base_drift")


def require_current_base(draft, config, *, server_dir=None):
    for target, expected in draft.server_inputs.items():
        root = Path(server_dir).resolve()
        path = (root / relative_path(target)).resolve()
        raw = path.read_bytes() if path.is_relative_to(root) and path.is_file() else None
        if not path.is_relative_to(root) or (sha256(raw) if raw is not None else None) != expected:
            raise DevRunInputError("服务端镜像前像已变化", logical=target,
                                   path=draft.entry_path(target), code="devrun_base_drift")
    if not draft.base_inputs:
        return
    from .devrun_base import open_unity_base

    with open_unity_base(config, version=draft.base_version) as base:
        require_client_base(draft, base)
