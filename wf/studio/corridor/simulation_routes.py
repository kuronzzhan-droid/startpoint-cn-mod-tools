"""C13 registration surface for the offline Corridor run jobs."""
from copy import deepcopy
from dataclasses import dataclass, field
import re
import threading
from uuid import uuid4

from .runner.inputs import InputError
from .simulation_process import RunProcess, SimulationCancelled
from .simulation_request import normalize
from .source_map import RuleSourceError


@dataclass
class SimulationJob:
    id: str
    revision: int
    process: RunProcess = field(default_factory=RunProcess)
    status: str = "queued"
    result: dict | None = None
    cached: bool = False
    error: dict | None = None

    def snapshot(self):
        return {key: getattr(self, key) for key in ("id", "revision", "status", "result", "cached", "error")}


class SimulationRoutes:
    def __init__(self, workspace, simulation):
        self.workspace = workspace
        self.simulation = simulation
        self.jobs = {}
        self._lock = threading.Lock()

    def status(self, query):
        from ..server import json_response
        modes = ["script"]
        if self.simulation and self.simulation.battle_evidence is not None:
            modes.append("real")
        with self._lock:
            job_id = next(reversed(self.jobs), None)
        return json_response({"available": self.simulation is not None, "battle_modes": modes, "job_id": job_id})

    def start(self, query, body):
        from ..server import json_response
        if self.simulation is None:
            return json_response({"error": "跑局尚未接入审定规则目标", "code": "SIMULATION_UNAVAILABLE"}, 409)
        try:
            request = normalize(body)
            workspace = self.workspace()
        except InputError as error:
            return json_response({"error": str(error), **error.as_dict()}, 400)
        if workspace["revision"] != request["revision"]:
            return json_response({"error": "草稿修订已变化，请刷新后重试", "code": "STALE_REVISION",
                                  "revision": workspace["revision"]}, 409)
        with self._lock:
            if any(job.status in ("queued", "running", "cancelling") for job in self.jobs.values()):
                return json_response({"error": "已有跑局任务在执行", "code": "SIMULATION_BUSY"}, 409)
            if len(self.jobs) >= 8:
                del self.jobs[next(iter(self.jobs))]
            job = SimulationJob(uuid4().hex, request["revision"])
            self.jobs[job.id] = job
            snapshot = job.snapshot()
        threading.Thread(target=self._run, args=(job, workspace, request), daemon=True).start()
        return json_response(snapshot, 202)

    def _run(self, job, workspace, request):
        with self._lock:
            if job.process.cancelled.is_set():
                job.status = "cancelled"
                return
            job.status = "running"
        report, cached, error, status = None, False, None, "completed"
        try:
            report, cached = self.simulation.run(workspace, request, process=job.process)
        except SimulationCancelled:
            status = "cancelled"
        except InputError as exc:
            status, error = "failed", exc.as_dict()
        except RuleSourceError as exc:
            status, error = "failed", {"code": exc.code, "path": exc.pointer, "message": str(exc)}
        except Exception as exc:
            status, error = "failed", {"code": "SIMULATION_FAILED", "message": str(exc)}
        with self._lock:
            if job.process.cancelled.is_set():
                job.status = "cancelled"
            else:
                job.result, job.cached, job.error, job.status = report, cached, error, status

    def job(self, query, job_id):
        from ..server import error, json_response
        with self._lock:
            item = self.jobs.get(job_id)
            return json_response(item.snapshot()) if item else error(404, "未找到跑局任务")

    def draft_ticket(self, job_id, revision, seed, sha256):
        with self._lock:
            job = self.jobs.get(job_id)
            if job is None or job.revision != revision or job.status != "completed" or not job.result:
                return None
            for pair in job.result["pairs"]:
                if pair["seed"] == seed:
                    return next((deepcopy(ticket) for ticket in pair["draft"]["battles"] if ticket["sha256"] == sha256), None)
        return None

    def cancel(self, query, body, job_id):
        from ..server import error, json_response
        with self._lock:
            item = self.jobs.get(job_id)
            if item is None:
                return error(404, "未找到跑局任务")
            if item.status in ("queued", "running"):
                item.status = "cancelling"
                item.process.cancel()
            return json_response(item.snapshot())

    def routes(self):
        return [
            ("GET", re.compile(r"^/api/corridor/simulate-run/status$"), self.status),
            ("POST", re.compile(r"^/api/corridor/simulate-run$"), self.start),
            ("GET", re.compile(r"^/api/corridor/simulate-run/jobs/(?P<job_id>[a-f0-9]{32})$"), self.job),
            ("POST", re.compile(r"^/api/corridor/simulate-run/jobs/(?P<job_id>[a-f0-9]{32})/cancel$"), self.cancel),
        ]
