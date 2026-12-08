"""CLI and HTTP adapters for formal clone / scratch promotion."""
from __future__ import annotations

import re
from types import SimpleNamespace

from .character_clone import clone, clone_change, ops_for
from .drafts import DraftError, now, sha256, status


def promote(ops, sid, *, to, code=None, server_dir=None):
    from .scratch import bind, ELEMENTS
    scratch = ops.store.load(sid)
    if not sid.startswith("scratch-") or not scratch or "scratch" not in scratch:
        raise DraftError(f"不是 scratch 草稿：{sid}")
    meta = scratch["scratch"]
    if meta.get("boundTo"):
        raise DraftError("scratch 已经绑定或升级")
    if scratch["baseView"] != ops.source.version:
        raise DraftError("scratch 基线与当前视图不同")
    base = meta["base"].get("characterId")
    if not base:
        raise DraftError("scratch 母本只有像素代码，没有可克隆的角色 ID")
    request = {"from": base, "to": str(to), "code": code or scratch["code"].removeprefix("scratch_"),
               "name": meta["name"], "element": ELEMENTS.index(meta["element"])}
    with ops.store._lock:
        result = clone(ops, request, server_dir=server_dir)
        try:
            if scratch["changes"]:
                result["promotion"] = bind(ops_for(ops, str(to)), sid, {"characterId": str(to)})
            else:
                meta = {**meta, "boundTo": {"characterId": str(to), "code": request["code"], "at": now(),
                                          "changes": [clone_change(result["changeset"])["id"]]}}
                ops.store.update_scratch(sid, meta)
            result["changeset"] = ops.store.load(str(to))
            result["scratch"] = sid
            return result
        except Exception:
            ops.store.discard_all(str(to))
            ops.store.restore(sid, scratch)
            raise


def add_character_commands(sub):
    p = sub.add_parser("character", help="正式角色草稿")
    actions = p.add_subparsers(dest="character_command", required=True)
    c = actions.add_parser("clone", help="从母本克隆新 ID")
    c.add_argument("--from", dest="template", required=True)
    c.add_argument("--to", dest="character_id", required=True)
    c.add_argument("--code", required=True)
    c.add_argument("--skill", choices=("copy", "reuse"), default="copy")
    c.add_argument("--element", type=int, choices=range(6))
    c.add_argument("--name")
    c.add_argument("--preview", action="store_true", help="只检查与预览，不写草稿")
    p = sub.add_parser("scratch-promote", help="将 scratch 像素草稿升级为新 ID 正式角色")
    p.add_argument("scratch")
    p.add_argument("--to", dest="character_id", required=True)
    p.add_argument("--code")


def run_character_command(args, ops):
    if args.command == "scratch-promote":
        return promote(ops, args.scratch, to=args.character_id, code=args.code,
                       server_dir=getattr(args, "server_dir", None))
    request = {"from": args.template, "to": args.character_id, "code": args.code, "skill": args.skill}
    for key in ("element", "name"):
        if getattr(args, key, None) is not None:
            request[key] = getattr(args, key)
    return clone(ops, request, server_dir=getattr(args, "server_dir", None),
                 preview=getattr(args, "preview", False))


class CharacterRoutes:
    def __init__(self, app, server_dir=None):
        self.app, self.server_dir = app, server_dir

    def clone(self, query, body):
        from .server import json_response
        from .clone_checks import response_checks
        from wf.rules.catalog import result
        try:
            document = clone(self.app.ops, body, server_dir=self.server_dir,
                             preview=(query.get("preview") or ["false"])[0] == "true")
            return json_response({**document, "checks": response_checks(document)})
        except (ValueError, KeyError, OSError, TypeError) as exc:
            return json_response({"ok": False, "error": str(exc), "subjectKind": "character",
                "characterId": body.get("to") if isinstance(body, dict) else None,
                "checks": [result("character.inputs", "问题", str(exc), blocking=True)],
                "runtime": "未执行"}, 400)

    def promote(self, query, body, sid):
        from .server import json_response
        if set(body) - {"to", "code"} or "to" not in body:
            raise DraftError("升级请求只接受 to（必填）与 code")
        return json_response(promote(self.app.ops, sid, server_dir=self.server_dir, **body))

    def _authoring_response(self, fn):
        from .server import json_response
        from .character_awake_server import AwakeServerRequest

        try:
            return json_response(fn())
        except AwakeServerRequest as exc:
            return json_response({"ok": False, "error": str(exc), "serverRequest": exc.as_dict()}, 400)
        except (KeyError, OSError, TypeError, ValueError) as exc:
            raise DraftError(str(exc)) from exc

    def create(self, query, body):
        from . import character_create
        from .character_authoring import save_character
        from .character_authoring_base import open_character_base

        request = dict(body)
        revision = request.pop("expectedRevision", None)
        inputs = request.pop("inputs", None)
        allow_incomplete = request.pop("allowIncomplete", False)
        if type(allow_incomplete) is not bool:
            raise DraftError("allowIncomplete must be a boolean")
        preview = query.get("preview") == ["true"]

        def run():
            store = self.app.ops.store
            if preview:
                if inputs is not None or allow_incomplete:
                    raise DraftError("Identity preview accepts identity fields only. Use replay for candidate validation.")
                with open_character_base(self.app.source) as base:
                    return character_create.preview(SimpleNamespace(source=base.source, store=store),
                        request, expected_revision=revision, server_dir=self.server_dir)
            draft = save_character(self.app.source, store, request, inputs=inputs,
                                   revision=revision, server_dir=self.server_dir, allow_incomplete=allow_incomplete)
            return {"characterId": draft["characterId"], "changeset": draft, "status": status(draft)}

        return self._authoring_response(run)

    def structure_templates(self, query):
        from wf_wiki_catalog import GENDERS, RACES, ROLES, TYPES
        from .character_authoring_base import open_character_base
        from .characters import list_characters
        from .character_authoring_catalog import growth_caps, mana_paths

        def run():
            with open_character_base(self.app.source) as base:
                choices = list_characters(base.source, with_origin=False)
                effective = base.source.table("character")
                templates = []
                for entry in choices:
                    native = effective.get(entry["id"])
                    if (native and len(row := native[0]) == 37 and row[2] in {"1", "2", "3", "4", "5"}
                            and row[3] in {"0", "1", "2", "3", "4", "5"}):
                        templates.append({"id": entry["id"], "name": entry["name"], "code": row[0],
                                          "rarity": int(row[2]), "element": int(row[3])})
                return {"templates": templates, "genders": GENDERS, "races": RACES,
                        "stances": ROLES, "types": TYPES, "growthCaps": growth_caps(base.source),
                        "manaPaths": mana_paths(base.source)}

        return self._authoring_response(run)

    def growth_preview(self, query, body):
        from .character_authoring import _base_values, _fields
        from .character_authoring_base import open_character_base
        from .clone_tables import T
        from .drafts import validate
        from wf_mod_tool import decode_status_row

        def run():
            _fields(body, "growth preview", ("characterId", "code", "base"))
            identity = {key: body[key] for key in ("characterId", "code")}
            validate(identity, "characterCreateRequest")
            with open_character_base(self.app.source) as base:
                _, changes = _base_values(base, identity, self.server_dir, body["base"])
                rows = decode_status_row(changes[T.STATUS][body["characterId"]])
            return {"levels": [[int(level), hp, atk] for level, hp, atk in rows]}

        return self._authoring_response(run)

    def reopen(self, query, cid):
        from .server import json_response

        draft = self.app.ops.store.load(cid)
        if not draft or "characterCreate" not in draft:
            raise DraftError(f"Formal character draft does not exist: {cid}")
        return json_response({"characterId": cid, "changeset": draft, "status": status(draft)})

    def replay(self, query, body, cid):
        from .character_create import _current
        from .deliver_bridge import compile_draft

        def run():
            if set(body) != {"expectedRevision"}:
                raise DraftError("Replay requires expectedRevision")
            store = self.app.ops.store
            draft = _current(store, cid, body["expectedRevision"])
            members, servers, server_before, changes, checks = compile_draft(
                self.app.source, store, draft, server_dir=self.server_dir)
            return {"characterId": cid, "revision": draft["revision"], "viewVersion": draft["baseView"],
                    "members": [{"root": root, "logicalPath": logical, "sha256": sha256(raw)}
                                for (root, logical), raw in sorted(members.items())],
                    "servers": [{"target": target, "sha256": sha256(raw), "beforeSha256": server_before[target]}
                                for target, raw in sorted(servers.items())],
                    "changes": changes, "checks": checks, "runtime": "未执行"}

        return self._authoring_response(run)

    def discard(self, query, body, cid):
        from .character_create import discard

        def run():
            if set(body) != {"expectedRevision"}:
                raise DraftError("Discard requires expectedRevision")
            discard(self.app.ops, cid, expected_revision=body["expectedRevision"])
            return {"characterId": cid, "discarded": True}

        return self._authoring_response(run)

    def upload_portrait(self, query, body, cid, form):
        from .character_authoring_media import upload_portrait
        from .operations import b64

        return self._authoring_response(lambda: upload_portrait(self.app.ops.store, cid, form,
            b64(body.get("png", ""), "PNG"), revision=body.get("expectedRevision")))

    def import_pixels(self, query, body, cid):
        from .character_authoring_media import import_pixels

        return self._authoring_response(lambda: import_pixels(self.app.source, self.app.ops.store, cid,
            body.get("families"), revision=body.get("expectedRevision"), server_dir=self.server_dir))

    def routes(self):
        from .scratch import SCRATCH_ID
        wiki_id = rf"(?P<cid>\d+|{SCRATCH_ID.pattern.removeprefix('^').removesuffix('$')})"
        formal = r"^/api/studio/characters/create"
        subject = formal + r"/(?P<cid>\d+)"
        return [("POST", re.compile(formal + "$"), self.create),
                ("GET", re.compile(formal + "/templates$"), self.structure_templates),
                ("POST", re.compile(formal + "/growth$"), self.growth_preview),
                ("GET", re.compile(subject + "$"), self.reopen),
                ("POST", re.compile(subject + "/replay$"), self.replay),
                ("POST", re.compile(subject + "/discard$"), self.discard),
                ("POST", re.compile(subject + r"/portraits/(?P<form>[01])$"), self.upload_portrait),
                ("POST", re.compile(subject + "/pixels$"), self.import_pixels),
                ("POST", re.compile(r"^/api/drafts/(?P<cid>\d+)/speech$"), self.speech),
                ("GET", re.compile(rf"^/api/drafts/{wiki_id}/wiki-image$"), self.wiki_image),
                ("GET", re.compile(rf"^/api/drafts/{wiki_id}/wiki-card$"), self.wiki_card),
                ("POST", re.compile(r"^/api/studio/characters/clone$"), self.clone),
                ("POST", re.compile(r"^/api/studio/characters/(?P<sid>scratch-[a-z0-9-]+)/promote$"), self.promote)]

    def speech(self, query, body, cid):
        from .server import json_response
        from .speech import append
        draft = self.app.ops.store.load(cid)
        if draft and "characterAuthoring" in draft:
            from .character_authoring_base import open_character_base
            from .operations import DraftOps

            def run():
                with open_character_base(self.app.source) as base:
                    return append(DraftOps(base.source, store=self.app.ops.store), cid, body)

            return self._authoring_response(run)
        return json_response(append(self.app.ops, cid, body))

    def wiki_card(self, query, cid):
        from .server import json_response
        from .wiki_preview import preview
        value = preview(self.app.ops, cid, server_dir=self.server_dir)
        if query.get("compact") == ["1"]:
            from .response_projection import wiki_card
            value = wiki_card(value)
        return json_response(value)

    def wiki_image(self, query, cid):
        from .server import Response
        from .wiki_preview import image
        return Response(200, image(self.app.ops, cid, (query.get("path") or [""])[0]), "image/png",
                        "no-store")
