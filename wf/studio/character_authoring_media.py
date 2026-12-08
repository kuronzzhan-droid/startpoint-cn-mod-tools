"""Bind formal portrait and pixel inputs to the revision that compiles them."""
from pathlib import Path
from types import SimpleNamespace

from . import character_create
from .deliver_media import compile_media
from .deliver_portrait import compile_new_portraits
from .drafts import DraftError, new_change_id, now, sha256, status, validate
from .icon_alpha import cached_masks
from .operations import DraftOps, b64
from .pixel_precheck import precheck_new_character
from .pixel_workshop import family_paths
from .portrait import PortraitService, decode_png, default_template
from .scratch import png_standard


def _portrait_path(form, digest):
    if form not in ("0", "1") or not isinstance(digest, str) or len(digest) != 64 or any(
        char not in "0123456789abcdef" for char in digest
    ):
        raise DraftError("portraits: expected form 0/1 and a SHA-256")
    return f"sources/portrait_{form}_{digest}.png"


class _PortraitInputs:
    def __init__(self, store, hashes=None):
        self.store = store
        self.hashes = hashes
        self.uploads = {}

    def write_file(self, cid, relative, data):
        self.uploads[relative] = data

    def read_file(self, cid, relative):
        form = Path(relative).stem.removeprefix("portrait_")
        if form not in self.hashes:
            raise DraftError(f"portraits/{form}: missing uploaded source")
        digest = self.hashes[form]
        raw = self.store.read_file(cid, _portrait_path(form, digest))
        if raw is None or sha256(raw) != digest:
            raise DraftError(f"portraits/{form}: uploaded source SHA-256 differs")
        return raw


def upload_portrait(store, cid, form, raw, *, revision):
    with store.transaction():
        character_create._current(store, cid, revision)
        if form not in ("0", "1"):
            raise DraftError("portraits: expected form 0 or 1")
        upload = _PortraitInputs(store)
        metadata = PortraitService(None, None, upload).upload_source(cid, form, raw)
        trimmed = upload.uploads[metadata.pop("file")]
        digest = sha256(trimmed)
        store.write_file(cid, _portrait_path(form, digest), trimmed)
        return {**metadata, "sha256": digest, "revision": revision,
                "template": default_template(decode_png(trimmed), None)}


def import_pixels(source, store, cid, families, *, revision, server_dir, unity_base=None):
    from .character_authoring import _input, _identity_guard
    from .character_authoring_base import open_character_base

    if not isinstance(families, dict) or any(not isinstance(raws, list) for raws in families.values()):
        raise DraftError("pixel: expected family lists of four base64 resources")
    inputs = {family: [b64(raw, "pixel") for raw in raws] for family, raws in families.items()}
    with open_character_base(source, unity_base) as base, store.transaction():
        draft = character_create._current(store, cid, revision)
        code = draft["code"]
        rarity = _input(draft).get("base", {}).get("identity", {}).get("rarity")
        if type(rarity) is not int or not 1 <= rarity <= 5:
            raise DraftError("pixel: save the character rarity first")
        if rarity >= 4 and "special" not in inputs:
            raise DraftError("pixel/special: 4★+ requires both families")
        result = precheck_new_character(code, inputs)
        _require_ready(result)

        staged, changes = {}, []
        ops = DraftOps(base.source, store=store, assets=SimpleNamespace(locate=lambda logical: None))
        for item in result["families"]:
            family = item["family"]
            change_id = new_change_id()
            make = ops._file_maker(cid, staged.__setitem__, directory=f"files/{change_id}")
            paths = family_paths(code, family)
            files = [make(paths[0], "common", png_standard(item["stored"][0]), "png", approximate=False)]
            files.extend(make(path, "common", raw, "amf3-deflate", approximate=False)
                         for path, raw in zip(paths[1:], item["stored"][1:]))
            changes.append({"id": change_id, "kind": "pixel_family", "title": f"像素整族 {family}",
                "createdAt": now(), "target": {"family": family},
                "params": {"mode": "import", "source": {"code": item["sourceCode"]}},
                "files": files, "pending": [], "checks": item["checks"]})
        _identity_guard(base, store, {**draft, "changes": [*draft["changes"], *changes]}, server_dir)
        for change in changes:
            validate(change, "change")
        written = []
        try:
            for relative, raw in staged.items():
                written.append(store.write_file(cid, relative, raw))
            draft, dropped = store.put_changes(cid, code, draft["baseView"], changes)
        except OSError:
            for path in written:
                path.unlink(missing_ok=True)
            raise
        store.prune(cid, dropped)
        return {"changes": changes, "changeset": draft, "status": status(draft)}


def _require_ready(result):
    if not result["ready"]:
        missing = {item["family"]: item["missingActions"] for item in result["families"] if item["missingActions"]}
        raise DraftError(f"pixel: missing actions {missing}")


def compile_portrait_inputs(base, store, draft, config):
    from .character_authoring import _fields

    _fields(config, "portraits", ("layoutCode", "templates", "sources"))
    hashes = _fields(config["sources"], "portraits/sources", ("0", "1"))
    mask_file = store.root / "_cache" / "official-shape-masks.npz"
    masks = cached_masks(store)
    if masks:
        base.inputs["portraits/masks"] = sha256(mask_file.read_bytes())
    return compile_new_portraits(PortraitService(base.source, None, _PortraitInputs(store, hashes)),
        cid=draft["characterId"], code=draft["code"], templates=config["templates"], masks=masks,
        layout_code=config["layoutCode"])


def compile_authoring_media(base, store, draft, tables):
    from .character_authoring import _input

    cid, code = draft["characterId"], draft["code"]
    inputs = _input(draft)
    result = compile_media(base.source, store, draft)
    used_pixels = any(change["kind"] in {"pixel_action", "pixel_family"} for change in draft["changes"])
    if used_pixels:
        families = {}
        for name in ("pixelart", "special"):
            paths = family_paths(code, name)
            if all(("common", path) in result.members for path in paths):
                families[name] = [result.members["common", path] for path in paths]
        if inputs["base"]["identity"]["rarity"] >= 4 and "special" not in families:
            raise DraftError("pixel/special: 4★+ requires both families")
        _require_ready(precheck_new_character(code, families))

    if "portraits" in inputs:
        portrait = compile_portrait_inputs(base, store, draft, inputs["portraits"])
        for key, raw in portrait.members.items():
            if key[1].endswith(".orderedmap"):
                before = base.source.raw(key[1])
                tables.merge(key[1], before, raw)
            elif key in result.members:
                raise DraftError(f"{key[0]}/{key[1]}: conflicting portrait member")
            else:
                result.members[key] = raw
        result.assertions.extend(portrait.assertions)
        result.checks.extend(portrait.checks)

    for key in list(result.members):
        if key[1].endswith(".orderedmap"):
            before = base.source.raw(key[1])
            tables.merge(key[1], before, result.members.pop(key))
    return result
