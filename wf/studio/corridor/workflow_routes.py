"""Revision-bound Corridor adapter for the shared DevRun cards."""
import re

from . import release
from .simulation_routes import SimulationRoutes
from .store import ConflictError, StoreError


class WorkflowRoutes:
    def __init__(self, service, *, battle=None):
        self.service = service
        self.battle = battle
        inputs = service.workflow_inputs
        self.runs = SimulationRoutes(service.workspace, inputs.simulation if inputs else None)

    def capability(self, query):
        if self.battle is None:
            return {"available": False, "reason": "等待 C11 回廊战斗票据能力报告"}
        return self.battle.capability()

    def _workspace(self, body, keys=()):
        if set(body) - {"revision", *keys} or type(body.get("revision")) is not int or body["revision"] < 0:
            raise StoreError("请提供非负整数 revision 和本接口支持的字段")
        ws = self.service.workspace()
        if ws["revision"] != body["revision"]:
            raise ConflictError("草稿修订已变化，请刷新后重试")
        return ws

    def validate(self, query, body):
        with self.service.store.lock:
            return self.service.validation(self._workspace(body))

    def export(self, query, body):
        with self.service.store.lock:
            ws = self._workspace(body, ("inputDigest",))
            report = self.service.validation(ws)
            if body.get("inputDigest") != report["input_digest"]:
                raise ConflictError("草稿校验已失效，请重新校验并导出")
            base = self.service.base_workspace()
        inputs = self.service.workflow_inputs
        return release.export_unity(ws, self.service.rule_target, revision=ws["revision"], validation=report,
                                    base_workspace=base, bundles=inputs.bundles if inputs else None,
                                    **(inputs.export_options if inputs else {}))

    def start_battle(self, query, body):
        from ..server import error, json_response
        ws = self._workspace(body, ("jobId", "seed", "ticketSha256"))
        capability = self.capability(query)
        if capability.get("available") is not True:
            return error(409, capability.get("reason") or "回廊战斗票据能力未通过")
        if (not isinstance(body.get("jobId"), str) or type(body.get("seed")) is not int or
                not isinstance(body.get("ticketSha256"), str)):
            raise StoreError("请先选择本修订跑局生成的草稿战斗节点")
        ticket = self.runs.draft_ticket(body["jobId"], ws["revision"], body["seed"], body["ticketSha256"])
        if ticket is None:
            return error(409, "该票据与当前草稿修订、种子或跑局结果不符")
        return json_response(self.battle.start(workspace=ws, ticket=ticket, capability=capability), 202)

    def battle_job(self, query, job_id):
        from ..server import error
        job = self.battle.get_job(job_id) if self.battle else None
        return job if job is not None else error(404, "未找到回廊试战任务")

    def cancel_battle(self, query, body, job_id):
        from ..server import error
        job = self.battle.cancel_job(job_id) if self.battle else None
        return job if job is not None else error(404, "未找到回廊试战任务")

    def routes(self):
        prefix = r"^/api/corridor/devrun"
        job = r"/jobs/(?P<job_id>[A-Za-z0-9_-]+)"
        return self.runs.routes() + [
            ("GET", re.compile(prefix + r"/status$"), self.capability),
            ("POST", re.compile(prefix + r"/validate$"), self.validate),
            ("POST", re.compile(prefix + r"/export$"), self.export),
            ("POST", re.compile(prefix + r"/battle$"), self.start_battle),
            ("GET", re.compile(prefix + job + r"$"), self.battle_job),
            ("POST", re.compile(prefix + job + r"/cancel$"), self.cancel_battle),
        ]
