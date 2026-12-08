"""HTTP routes for Unity DevRun and local release inputs."""
from __future__ import annotations

import re

from .devrun import DevRunConfigError, DevRunService
from .devrun_candidate import DevRunInputError
from .drafts import DraftError


def _binding(body):
    revision = body.get("revision")
    if revision is not None and (type(revision) is not int or revision < 0):
        raise DraftError("revision 必须是非负整数")
    draft_hash = body.get("draftHash")
    if draft_hash is not None and (not isinstance(draft_hash, str)
                                   or not re.fullmatch(r"[0-9a-f]{64}", draft_hash)):
        raise DraftError("draftHash 必须是 SHA-256")
    return {"revision": revision, "draft_hash": draft_hash}


def _query_revision(query):
    revision = (query.get("revision") or [None])[0]
    if revision is None:
        return None
    if not re.fullmatch(r"[0-9]{1,16}", revision):
        raise DraftError("revision 必须是非负整数")
    return int(revision)



class DevRunRoutes:
    def __init__(self, app, *, service: DevRunService | None = None):
        self.app = app
        self.service = service or DevRunService(app)

    def _run(self, fn):
        from .server import json_response
        try:
            return json_response(fn())
        except DevRunConfigError as exc:
            return json_response(exc.payload(), exc.status)
        except DevRunInputError as exc:
            return json_response(exc.payload(), 400)

    def status(self, query):
        from .server import json_response
        return json_response(self.service.status())

    def presets(self, query):
        character_id = (query.get("characterId") or [None])[0]
        element = (query.get("element") or [None])[0]
        return self._run(lambda: self.service.presets(character_id=character_id, element=element,
                                                      revision=_query_revision(query)))

    def last_simulate(self, query):
        from .server import json_response
        kind = (query.get("kind") or ["boss"])[0]
        subject_id = (query.get("id") or [""])[0]
        if not subject_id:
            return json_response({"last": None})
        return json_response({"last": self.service.last_simulate(kind, subject_id, (query.get('category') or [''])[0],
                                                                    (query.get('questId') or [''])[0])})

    def _subject(self, body: dict) -> tuple[str, str]:
        kind = str(body.get("kind") or "character").strip()
        subject_id = str(body.get("id") or body.get("characterId") or body.get("quest") or "").strip()
        if not subject_id:
            raise DraftError("缺少草稿标识 id")
        return kind, subject_id

    def validate(self, query, body):
        kind, subject_id = self._subject(body)
        tables = body.get("tables")
        if tables is not None and not isinstance(tables, list):
            raise DraftError("tables 必须是数组")
        return self._run(lambda: self.service.validate(
            kind,
            subject_id,
            all_tables=bool(body.get("allTables") or body.get("all_tables")),
            tables=tables,
            no_l2=bool(body.get("noL2") or body.get("no_l2")),
            no_l3=bool(body.get("noL3") or body.get("no_l3")),
            force=body.get("force") is True,
            **_binding(body),
        ))

    def simulate(self, query, body):
        kind, subject_id = self._subject(body)
        spec = body.get("spec")
        seeds = body.get("seeds", 3)
        seed_list = body.get("seedList") or body.get("seed_list")
        if seed_list is not None and not isinstance(seed_list, list):
            raise DraftError("seedList 必须是数组")
        baseline_dir = body.get("baselineDir", body.get("baseline_dir", "default"))
        if baseline_dir is None:
            baseline_dir = "default"
        if not isinstance(baseline_dir, str):
            raise DraftError("baselineDir 必须是字符串")
        request_id = body.get("requestId") or body.get("request_id")
        baseline_hash = body.get("baselineDraftHash")
        if baseline_hash is not None and (not isinstance(baseline_hash, str)
                                          or not re.fullmatch(r"[0-9a-f]{64}", baseline_hash)):
            raise DraftError("baselineDraftHash 必须是 SHA-256")
        baseline_character = body.get("baselineCharacterId")
        if baseline_character is not None and not re.fullmatch(r"[1-9][0-9]{0,9}", str(baseline_character)):
            raise DraftError("baselineCharacterId 必须是现有角色 ID")
        return self._run(lambda: self.service.simulate(
            kind,
            subject_id,
            spec=spec,
            seeds=seeds,
            seed_list=seed_list,
            baseline_dir=baseline_dir,
            request_id=str(request_id) if request_id else None,
            baseline_quest=body.get("baselineQuest"),
            baseline_hash=baseline_hash,
            baseline_character=str(baseline_character) if baseline_character is not None else None,
            **_binding(body),
        ))

    def battle(self, query, body):
        kind, subject_id = self._subject(body)
        spec = body.get("spec")
        request_id = body.get("requestId")
        if request_id is not None and (not isinstance(request_id, str)
                                       or not re.fullmatch(r"job-[a-f0-9-]{8,40}", request_id)):
            raise DraftError("无效的试战任务标识")
        return self._run(lambda: self.service.start_battle(kind, subject_id, spec=spec, request_id=request_id, **_binding(body)))

    def export(self, query, body):
        from .devrun_export import export_draft
        kind, subject_id = self._subject(body)
        try:
            return self._run(lambda: export_draft(
                self.app, self.service.config(), kind, subject_id, **_binding(body)))
        except (ValueError, OSError) as exc:
            raise DraftError(str(exc)) from exc

    def open_export(self, query, body):
        from .devrun_export import open_export_directory
        try:
            return self._run(lambda: open_export_directory(body.get("exportId")))
        except OSError as exc:
            raise DraftError(f"打开输出目录失败：{exc}") from exc

    def job(self, query, job_id: str):
        from .server import error, json_response
        snapshot = self.service.get_job(job_id)
        if snapshot is None:
            return error(404, f"未找到试战任务：{job_id}")
        return json_response(snapshot)

    def cancel(self, query, body, job_id: str):
        from .server import json_response
        return json_response(self.service.cancel_job(job_id))

    def routes(self):
        return [
            ("GET", re.compile(r"^/api/devrun/status$"), self.status),
            ("GET", re.compile(r"^/api/devrun/presets$"), self.presets),
            ("GET", re.compile(r"^/api/devrun/last-simulate$"), self.last_simulate),
            ("POST", re.compile(r"^/api/devrun/validate$"), self.validate),
            ("POST", re.compile(r"^/api/devrun/simulate$"), self.simulate),
            ("POST", re.compile(r"^/api/devrun/battle$"), self.battle),
            ("POST", re.compile(r"^/api/devrun/export$"), self.export),
            ("POST", re.compile(r"^/api/devrun/export/open$"), self.open_export),
            ("GET", re.compile(r"^/api/devrun/jobs/(?P<job_id>[A-Za-z0-9_-]+)$"), self.job),
            ("POST", re.compile(r"^/api/devrun/jobs/(?P<job_id>[A-Za-z0-9_-]+)/cancel$"), self.cancel),
        ]
