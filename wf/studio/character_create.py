"""Identity-only preview, save and discard for a newly authored character."""
from __future__ import annotations

from .clone_ids import character_claims, character_collisions
from .drafts import DraftError, new_changeset, now, validate
from .ids import canonical


def _current(store, cid, expected_revision):
    if type(expected_revision) is not int or expected_revision < 1:
        raise DraftError("正式角色草稿需要有效的预期修订号")
    if not store.directory(cid).resolve().is_relative_to(store.root.resolve()):
        raise DraftError("正式角色草稿路径越界")
    current = store.load(cid)
    if not current or "characterCreate" not in current:
        raise DraftError(f"正式角色草稿不存在：{cid}")
    validate(current)
    if current["characterId"] != cid or current["revision"] != expected_revision:
        raise DraftError(f"正式角色草稿修订已变化：{cid}，请重新打开草稿")
    return current


def _plan(ops, request, expected_revision, server_dir, prepare=None):
    validate(request, "characterCreateRequest")
    cid, code = request["characterId"], request["code"]
    canonical("mana_node", cid)  # Also bounds the derived native node IDs.
    canonical("action_skill", code)
    store, source = ops.store, ops.source
    directory = store.directory(cid)
    if not directory.resolve().is_relative_to(store.root.resolve()):
        raise DraftError("正式角色草稿路径越界")
    current = _current(store, cid, expected_revision) if expected_revision is not None else None
    draft = current if current is not None else new_changeset(cid, code, source.version)
    if draft["code"] != code or draft["baseView"] != source.version:
        raise DraftError("正式角色草稿 code 或基线版本不一致")

    before = draft.get("characterCreate")
    private = {
        key: sorted(request.get(key, (before or {}).get(key, [])))
        for key in ("stringIds", "assetPaths")
    }
    draft["characterCreate"] = private
    if private != before:
        draft["revision"] += 1
        draft["updatedAt"] = now()

    if prepare is not None:
        prepare(draft)
    claims = character_claims(draft)
    reasons = character_collisions(source, store, claims, server_dir=server_dir,
                                   exclude=directory if current is not None else None)
    if current is None and directory.exists():
        reasons.append(f"目标草稿目录已存在：{cid}")
    result = {"available": not reasons, "reasons": reasons, "identity": claims,
              "revision": expected_revision, "viewVersion": source.version,
              "serverChecked": server_dir is not None, "reserved": False}
    return draft, result


def preview(ops, request, *, expected_revision=None, server_dir=None):
    """Check a proposed identity without opening a write transaction."""
    return _plan(ops, request, expected_revision, server_dir)[1]


def save(ops, request, *, expected_revision=None, server_dir=None, prepare=None):
    """Reserve the identity and mark the checked revision saved in a single write."""
    with ops.store.transaction():
        draft, result = _plan(ops, request, expected_revision, server_dir, prepare)
        if not result["available"]:
            raise DraftError("；".join(result["reasons"]))
        return ops.store._save_checked(draft["characterId"], draft)


def discard(ops, cid, *, expected_revision):
    """Explicitly abandon a revision and release the identity with the draft."""
    canonical("mana_node", cid)
    with ops.store.transaction():
        _current(ops.store, cid, expected_revision)
        ops.store.discard_all(cid)
