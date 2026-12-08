"""Boss HTTP surface; the host/origin/token guard remains in server.Handler."""
from __future__ import annotations

import re
from contextlib import contextmanager
from types import SimpleNamespace

from wf.boss.identity import safe_id

from .boss import BossEditor, BossDraftStore, stage_source
from .boss_catalog import (draft_summary, enrich_listing, options, template_sources, terrain_preview,
                           weapon_icons)
from .deliver_routes import DeliverRoutes, DELIVERIES


ICON_PATH = re.compile(r"^item/[A-Za-z0-9_./-]+$")


class BossDeliveries(DeliverRoutes):
    kind = "boss"
    name_pattern = re.compile(r"^(?:[0-9]{1,9}|(?:boss_battle|hard_multi|practice|stage)_[0-9_]+)-[0-9.]+-to-[0-9.]+-[0-9]{8}-[0-9]{6}$")

    def output_identity(self, cid):
        self.app.ops.store.directory(cid)
        return safe_id(cid)

    def draft_id(self, subject):
        from wf.boss.identity import from_directory
        return from_directory(subject)

    def baseline_options(self):
        options = super().baseline_options()
        view = self.app.source.view
        if hasattr(view, "verify") and hasattr(view, "manifest"):
            options.update(baseline_view=view, base_store=view.store)
        return options

    def routes(self):
        return [(verb, re.compile(pattern.pattern.replace("/api/drafts/", "/api/boss/drafts/")
                                 .replace("/api/deliveries", "/api/boss/deliveries")
                                 .replace(r"(?P<cid>\d+)", r"(?P<cid>[^/]+)")), handler)
                for verb, pattern, handler in super().routes()]


class BossRoutes:
    def __init__(self, app, server_dir=None, default_provides=None):
        self.app = app
        self.store = BossDraftStore(app.ops.store.root / "boss")
        self.editor = BossEditor(app.source, store=self.store, server_dir=server_dir)
        proxy = SimpleNamespace(source=app.source, ops=SimpleNamespace(store=self.store),
                                screenshots=getattr(app, "screenshots", None))
        self.deliveries = BossDeliveries(proxy, server_dir, root=DELIVERIES / "boss",
                                        default_provides=default_provides)

    @contextmanager
    def _editor(self, quest, operation=None):
        if quest.startswith("stage:") or operation == "create_stage":
            with stage_source(self.app.source) as source:
                yield BossEditor(source, store=self.store, server_dir=self.editor.server_dir)
        else:
            yield self.editor

    def _read_only(self, build):
        from wf.boss.reader import BossReader
        from .server import json_response
        from .drafts import DraftError
        try:
            return json_response(build(BossReader(self.app.source)))
        except (ValueError, KeyError, OSError, TypeError) as exc:
            raise DraftError(str(exc)) from exc

    def listing(self, query):
        return self._read_only(lambda reader: enrich_listing(reader, reader.list()))

    def templates(self, query):
        return self._read_only(template_sources)

    def options(self, query):
        return self._read_only(options)

    def terrain(self, query):
        return self._read_only(lambda reader: terrain_preview(reader, (query.get("path") or [""])[0]))

    def icons(self, query):
        return self._read_only(weapon_icons)

    def icon(self, query):
        from .server import Response, error
        logical = (query.get("path") or [""])[0].strip()
        if not ICON_PATH.match(logical) or ".." in logical.split("/"):
            return error(400, "只允许读取 item/ 下的图标")
        import wf_assets
        from wf.boss.reader import BossReader
        # Same resolution as the weapon/shop icon gate (state.raw of the logical PNG).
        logical = logical if logical.endswith(".png") else logical + ".png"
        raw = BossReader(self.app.source).raw(logical)
        if raw is not None:
            return Response(200, wf_assets.png_decode(raw), "image/png")
        try:  # official images live under the store's resolution roots (medium / android)
            found = self.app.assets.file(logical)
        except (AttributeError, OSError, ValueError):
            found = None
        if found is None:
            return error(404, "当前视图中没有这个图标")
        return Response(200, found[0], found[1])

    def show(self, query, quest):
        from .server import json_response
        with self._editor(quest) as editor:
            return json_response(editor.read(quest))

    def section(self, query, quest, section):
        from .server import json_response
        with self._editor(quest) as editor:
            return json_response(editor.inspect(quest, section))

    def timeline_summary(self, query, quest):
        from .server import json_response
        result = self.editor.inspect(quest, "timeline-summary")
        data = result["data"]
        path = (query.get("path") or [None])[0]
        enemy = (query.get("enemyCode") or [None])[0]
        slot = (query.get("slot") or [None])[0]
        if path is not None or enemy is not None or slot is not None:
            moves = [move for move in data["moves"] if enemy is None or move.get("enemyCode") == enemy]
            matching = [move for move in moves if path is None or move.get("name") == path
                        or move.get("name", "").endswith("/" + path)]
            if not matching and slot is not None:
                matching = [move for move in moves if str(move.get("slot")) == slot]
            elif path is None and slot is not None:
                matching = [move for move in matching if str(move.get("slot")) == slot]
            data = {**data, "moves": matching}
        return json_response({**data, "questId": result["questId"], "checks": result["checks"]})

    def drafts(self, query):
        from .server import json_response
        entries = [draft_summary(entry, self.store.load(entry["characterId"])) for entry in self.store.characters()]
        return json_response({"drafts": entries, "subjectKind": "boss"})

    def draft(self, query, quest):
        """Same shape as a character draft view (保存 / 生成 / 导出 actions)."""
        from .drafts import DraftError, status
        from .operations import ACTIONS
        from .server import json_response
        try:
            identity = self.editor.canonical(quest)
        except ValueError as exc:
            raise DraftError(str(exc)) from exc
        changeset = self.store.load(identity)
        return json_response({"characterId": identity, "questId": identity, "subjectKind": "boss",
                              "changeset": changeset, "status": status(changeset), "actions": ACTIONS})

    def edit(self, query, body, quest="new"):
        from .server import json_response
        preview = (query.get("preview") or ["false"])[0] == "true"
        with self._editor(quest, body.get("operation")) as editor:
            result = editor.preview(quest, body) if preview else editor.apply(quest, body)
        return json_response(result, 200 if result.get("ok", True) else 400)

    def save(self, query, body, quest):
        from .drafts import status
        from .server import json_response
        with self._editor(quest) as editor:
            draft = editor.save(quest, body.get("expectedRevision"))
        return json_response({"status": status(draft)})

    def revert(self, query, body, quest, change):
        from .drafts import status
        from .server import json_response
        with self.store.write_transaction():
            if quest.startswith("stage:"):
                from .boss import _check_revision
                _check_revision(self.store.load(quest), body.get("expectedRevision"))
            return json_response({"status": status(self.store.revert(quest, change))})

    def routes(self):
        return [
            ("GET", re.compile(r"^/api/boss$"), self.listing),
            ("GET", re.compile(r"^/api/boss/drafts$"), self.drafts),
            ("GET", re.compile(r"^/api/boss/templates$"), self.templates),
            ("GET", re.compile(r"^/api/boss/options$"), self.options),
            ("GET", re.compile(r"^/api/boss/drafts/(?P<quest>[^/]+)$"), self.draft),
            ("GET", re.compile(r"^/api/boss/terrain-preview$"), self.terrain),
            ("GET", re.compile(r"^/api/boss/weapon-icons$"), self.icons),
            ("GET", re.compile(r"^/api/boss/icon\.png$"), self.icon),
            *self.deliveries.routes(),
            ("GET", re.compile(r"^/api/boss/(?P<quest>[^/]+)/timeline-summary$"), self.timeline_summary),
            ("GET", re.compile(r"^/api/boss/(?P<quest>[^/]+)/(?P<section>terrain|shops|weapons|behavior|timeline|encounter|activity)$"), self.section),
            ("GET", re.compile(r"^/api/boss/(?P<quest>[^/]+)$"), self.show),
            ("POST", re.compile(r"^/api/boss/drafts$"), self.edit),
            ("POST", re.compile(r"^/api/boss/drafts/(?P<quest>[^/]+)$"), self.edit),
            ("POST", re.compile(r"^/api/boss/drafts/(?P<quest>[^/]+)/save$"), self.save),
            ("POST", re.compile(r"^/api/boss/drafts/(?P<quest>[^/]+)/changes/(?P<change>c-[0-9a-f]{12})/revert$"), self.revert),
        ]
