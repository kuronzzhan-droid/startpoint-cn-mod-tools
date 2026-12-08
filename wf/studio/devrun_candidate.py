"""Candidate identity and K01 source binding shared by DevRun and P5."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
import json
from typing import TYPE_CHECKING

from wf.deliver.changeset import sha256

from .drafts import DraftError

if TYPE_CHECKING:
    from .devrun_base import BaseMatch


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
        }

    @property
    def draft_hash(self):
        return manifest_hash(self.manifest())

    def binding(self):
        return {"revision": self.revision, "draftHash": self.draft_hash,
                "baseSnapshotSha256": self.manifest()["baseSnapshotSha256"]}

    def require_binding(self, revision=None, draft_hash=None):
        if ((revision is not None and revision != self.revision)
                or (draft_hash is not None and draft_hash != self.draft_hash)):
            raise DraftError("草稿已更新或基底已变化，请重新读取并校验当前候选")


def has_unity_base(config):
    return any((config.repo, config.unity_tree, config.store_dir,
                config.unity_gate and config.unity_gate.is_file()))


def bind_candidate(draft, base):
    """Check the compiler's declared preimages and capture output-path sources."""
    base.require_snapshot(draft.base_inputs)
    inputs = base.snapshot(draft.members)
    inputs.update(draft.base_inputs)
    preimages = {path: tuple(base.matches(path)) for path in draft.members}
    return replace(draft, base_inputs=inputs, unity_preimages=preimages)


def require_current_base(draft, config):
    if not draft.base_inputs:
        return
    from .devrun_base import open_unity_base

    with open_unity_base(config, version=draft.base_version) as base:
        base.require_snapshot(draft.base_inputs)
        for path, matches in draft.unity_preimages.items():
            if tuple(base.matches(path)) != matches:
                raise DraftError(f"Unity 基底发布前像已变化：{path}")
