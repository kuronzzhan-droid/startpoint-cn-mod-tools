"""Unity DevRun backend: fast dev-data overlay, headless wfcheck, and gated PC Player launch.

Zero packaging, zero build_delivery, zero APK collision checks: compiled draft members are
diff-synced directly into ``work/dev-data/<draft_name>/<logical_path>`` and passed via
``--dev-data-dir`` / ``--pl-dev-data-dir``.
"""
from __future__ import annotations

import copy
import datetime as _dt
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import threading
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from wf import paths
from wf.deliver.changeset import member_name, relative_path
from wf.paths import REPOSITORY

from .deliver_bridge import compile_draft
from .drafts import DraftError
from .devrun_gate import UnityGateAdapter
from .devrun_overlay import overlay_path, write_overlay
from .devrun_process import Cancelled, ProcessTree
from .devrun_wfcheck import CACHE_ROOT, exclusive_cache, inputs_fingerprint

DEFAULT_DEV_DATA_ROOT = REPOSITORY / "work" / "dev-data"
DEFAULT_DEV_ROOT = REPOSITORY / "work" / "dev-root"
PLAYER_UPGRADE_HINT = "需要包含开发通道的 PC 客户端（c34 之后）"
DEFAULT_PRACTICE_QUEST = {"quest_category": 15, "quest_id": 1, "name": "练习木桩", "kind": "practice"}
DEFAULT_EQUIPMENTS = (1010001, 1060001, 1080001)

_SAFE_DRAFT_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
_CACHE_MAX = 128
_JOBS_MAX = 64


class DevRunConfigError(DraftError):
    """Structured error returned when devrun configuration is missing or invalid."""

    def __init__(self, message: str, *, code: str, config_key: str, path: str | None = None,
                 status: int = 400):
        super().__init__(message)
        self.code = code
        self.config_key = config_key
        self.path = path
        self.status = status

    def payload(self) -> dict[str, Any]:
        return {
            "error": str(self),
            "code": self.code,
            "configKey": self.config_key,
            "path": self.path,
        }


@dataclass(frozen=True)
class DevRunConfig:
    wfcheck: Path | None = None
    player_exe: Path | None = None
    unity_gate: Path | None = None
    store_dir: Path | None = None
    repo: Path | None = None
    unity_tree: Path | None = None
    dev_data_root: Path = DEFAULT_DEV_DATA_ROOT
    dev_root: Path = DEFAULT_DEV_ROOT
    player_devchannel: bool = True


@dataclass
class MaterializedDraft:
    kind: str
    subject_id: str
    draft_name: str
    dev_data_dir: Path
    draft_hash: str
    files: list[str]
    written: list[str]
    unchanged: list[str]
    deleted: list[str]
    revision: int | None = None
    updated_at: str | None = None


@dataclass
class CompiledDevDraft:
    kind: str
    subject_id: str
    name: str
    revision: int | None
    members: dict[str, bytes]
    servers: dict[str, bytes]
    server_before: dict[str, str]
    member_before: dict[str, str] = field(default_factory=dict)
    updated_at: str | None = None


def _now_iso() -> str:
    return _dt.datetime.now().astimezone().replace(microsecond=0).isoformat()


def _resolve_optional_path(raw: Any, *, base: Path | None = None) -> Path | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    expanded = Path(os.path.expandvars(text)).expanduser()
    if not expanded.is_absolute():
        expanded = (base or paths.root_path()) / expanded
    return expanded.resolve()


def _discover_unity_gate(player_exe: Path | None, wfcheck: Path | None) -> Path | None:
    """Locate ws/unity_gate.py near configured Unity paths without hardcoding machine paths."""
    for anchor in (player_exe, wfcheck):
        if anchor is None:
            continue
        for parent in (anchor.parent, *anchor.parents):
            for candidate in (parent / "unity_gate.py", parent / "ws" / "unity_gate.py"):
                if candidate.is_file():
                    return candidate.resolve()
    return None


def load_devrun_config() -> DevRunConfig:
    """Read devrun config from environment overrides and profiles/local.json."""
    try:
        data, _ = paths.profile_data()
    except ValueError:
        data = {}
    section = data.get("devrun") if isinstance(data.get("devrun"), dict) else {}
    path_section = data.get("paths") if isinstance(data.get("paths"), dict) else {}

    def pick_path(env_key: str, field: str, path_alias: str | None = None,
                  default: Path | None = None) -> Path | None:
        env_raw = os.environ.get(env_key)
        if env_raw is not None and env_raw.strip():
            return _resolve_optional_path(env_raw)
        raw = section.get(field)
        if raw is None and path_alias:
            raw = path_section.get(path_alias)
        if raw is None:
            return default
        return _resolve_optional_path(raw)

    wfcheck = pick_path("WF_DEVRUN_WFCHECK", "wfcheck", "devrun_wfcheck")
    player_exe = pick_path("WF_DEVRUN_PLAYER_EXE", "player_exe", "devrun_player_exe")
    unity_gate = pick_path("WF_DEVRUN_UNITY_GATE", "unity_gate", "devrun_unity_gate")
    if unity_gate is None:
        unity_gate = _discover_unity_gate(player_exe, wfcheck)
    store_dir = pick_path("WF_DEVRUN_STORE_DIR", "store_dir")
    repo = pick_path("WF_DEVRUN_REPO", "repo")
    unity_tree = pick_path("WF_DEVRUN_UNITY_TREE", "unity_tree")
    dev_data_root = pick_path("WF_DEVRUN_DATA_DIR", "dev_data_root", default=DEFAULT_DEV_DATA_ROOT)
    dev_root = pick_path("WF_DEVRUN_ROOT", "dev_root", default=DEFAULT_DEV_ROOT)
    player_devchannel = section.get("player_devchannel", True) is not False
    return DevRunConfig(
        wfcheck=wfcheck,
        player_exe=player_exe,
        unity_gate=unity_gate,
        store_dir=store_dir,
        repo=repo,
        unity_tree=unity_tree,
        dev_data_root=dev_data_root or DEFAULT_DEV_DATA_ROOT,
        dev_root=dev_root or DEFAULT_DEV_ROOT,
        player_devchannel=player_devchannel,
    )


def is_unity_mode(config: DevRunConfig | None = None) -> bool:
    """True when devrun.player_exe is configured and exists on disk."""
    cfg = config or load_devrun_config()
    return cfg.player_exe is not None and cfg.player_exe.is_file()


def _safe_draft_name(kind: str, subject_id: str) -> str:
    if kind == "character":
        raw = f"character-{subject_id}"
    elif kind == "boss":
        from wf.boss.identity import safe_id
        raw = f"boss-{safe_id(subject_id)}"
    else:
        raise DraftError(f"不支持的草稿类型：{kind}")
    if not _SAFE_DRAFT_NAME.match(raw) or ".." in raw:
        raise DraftError(f"无效的草稿标识：{raw}")
    return raw


def _baseline_bytes(source, root: str, logical: str) -> bytes | None:
    view = getattr(source, "view", None)
    if view is not None and hasattr(view, "read_member"):
        try:
            return view.read_member(member_name(root, logical))[0]
        except (FileNotFoundError, KeyError, ValueError):
            pass
    if root == "common" and hasattr(source, "raw"):
        try:
            return source.raw(logical)
        except (FileNotFoundError, KeyError, ValueError):
            pass
    return None


def _resolve_subject(app, kind: str, subject_id: str):
    if kind == "character":
        cid = str(subject_id).strip()
        app.ops.store.directory(cid)
        return cid, app.ops.store, app.ops.store.load(cid)
    if kind == "boss":
        quest = str(subject_id).strip()
        store = app.boss.store
        changeset = None
        try:
            changeset = store.load(quest)
        except DraftError:
            changeset = None
        canonical = quest
        if changeset is None:
            try:
                from wf.boss.reader import BossReader
                found = BossReader(app.source).find(quest)
                canonical = found["selector"]
                changeset = store.load(canonical)
            except (ValueError, KeyError, DraftError):
                canonical = quest
        store.directory(canonical)
        return canonical, store, changeset
    raise DraftError(f"不支持的草稿类型：{kind}")


def compile_dev_draft(app, kind: str, subject_id: str) -> CompiledDevDraft:
    """Resolve one draft revision for trial runs and local Unity export."""
    canonical_id, store, changeset = _resolve_subject(app, kind, subject_id)
    draft_name = _safe_draft_name(kind, canonical_id)
    desired: dict[str, bytes] = {}
    member_before: dict[str, str] = {}
    servers, server_before = {}, {}
    if changeset and changeset.get("changes"):
        members, servers, server_before, _, _ = compile_draft(
            app.source,
            store,
            changeset,
            server_dir=getattr(app, "server_dir", None),
            client_profile=False,
            provides=None,
        )
        # Prefer "common" over other roots when the same logical path appears more than once.
        ordered = sorted(members.items(), key=lambda item: (0 if item[0][0] == "common" else 1, item[0][1]))
        for (root, logical), raw in ordered:
            before = _baseline_bytes(app.source, root, logical)
            if raw == before:
                continue
            rel = relative_path(logical)
            if root == "production_en":
                rel = f"production_en/{rel}"
            if rel not in desired:
                desired[rel] = raw
                if before is not None:
                    member_before[rel] = hashlib.sha256(before).hexdigest()
    return CompiledDevDraft(kind, canonical_id, draft_name, (changeset or {}).get("revision"),
                            desired, servers, server_before, member_before, (changeset or {}).get("updatedAt"))


def materialize_dev_data(app, kind: str, subject_id: str, *,
                         dev_data_root: Path | None = None) -> MaterializedDraft:
    """Diff-sync changed client files into work/dev-data/<name>."""
    draft = compile_dev_draft(app, kind, subject_id)
    root_dir = (dev_data_root or DEFAULT_DEV_DATA_ROOT).resolve()
    # Legacy output had no ownership journal. Start managed overlays in a clean namespace.
    target_dir = overlay_path(root_dir, f"managed/{draft.name}")
    manifest = overlay_path(root_dir, f"managed/{draft.name}.manifest.json")
    target_dir.mkdir(parents=True, exist_ok=True)
    desired = draft.members
    written, unchanged, deleted = write_overlay(target_dir, desired, manifest=manifest)

    digest = hashlib.sha256()
    digest.update(str(getattr(app.source, "version", "")).encode("utf-8"))
    digest.update(b"\0")
    for rel, raw in sorted(desired.items()):
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(hashlib.sha256(raw).digest())
        digest.update(b"\0")

    return MaterializedDraft(
        kind=kind,
        subject_id=draft.subject_id,
        draft_name=draft.name,
        dev_data_dir=target_dir,
        draft_hash=digest.hexdigest()[:24],
        files=sorted(desired.keys()),
        written=written,
        unchanged=unchanged,
        deleted=deleted,
        revision=draft.revision,
        updated_at=draft.updated_at,
    )


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _parse_json_stdout(stdout: str, stderr: str, rc: int, tool: str, report_fields: tuple[str, ...]) -> dict[str, Any]:
    parsed = None
    if (start := stdout.find("{")) >= 0:
        try:
            parsed = json.loads(stdout[start:])
        except json.JSONDecodeError:
            pass
    if isinstance(parsed, dict):
        if rc in (0, 1) and all(key in parsed for key in report_fields):
            return parsed
        detail = parsed.get("message") or parsed.get("error") or stderr or stdout
    else:
        detail = stderr or stdout or f"退出码 {rc}"
    raise DevRunConfigError(f"{tool} 执行失败（rc={rc}）：{str(detail).strip()[-600:]}",
                            code="devrun_wfcheck_failed", config_key="devrun.wfcheck", status=502)


def _player_command(player_exe: Path, dev_data_dir: Path, spec_path: Path, dev_root: Path) -> list[str]:
    suffix = player_exe.suffix.lower()
    base = [sys.executable, "-B", str(player_exe)] if suffix == ".py" else [str(player_exe)]
    return [
        *base,
        "--pl-dev-data-dir", str(dev_data_dir),
        "--pl-dev-battle", str(spec_path),
        "--pl-test-root", str(dev_root),
        "-logFile", str(spec_path.parent / "player.log"),
        "-screen-fullscreen", "0",
        "-screen-width", "1280",
        "-screen-height", "720",
        "--pl-fps", "60",
    ]


@dataclass
class BattleJob:
    id: str
    kind: str
    subject_id: str
    draft_name: str
    dev_data_dir: Path
    spec_path: Path
    result_path: Path
    dev_root: Path
    player_exe: Path
    status: str = "queued"
    gate: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_now_iso)
    started_at: str | None = None
    finished_at: str | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    exception: str | None = None
    exit_code: int | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    worker: threading.Thread | None = field(default=None, repr=False)

    def snapshot(self) -> dict[str, Any]:
        stage_labels = {
            "queued": self.gate.get("message") or "排队等待名额",
            "starting": "启动中",
            "running": "战斗中",
            "completed": "完成",
            "failed": "失败",
            "cancelled": "已取消",
        }
        return {
            "id": self.id,
            "kind": self.kind,
            "subjectId": self.subject_id,
            "draftName": self.draft_name,
            "status": self.status,
            "stageLabel": stage_labels.get(self.status, self.status),
            "gate": copy.deepcopy(self.gate),
            "devDataDir": str(self.dev_data_dir),
            "specPath": str(self.spec_path),
            "resultPath": str(self.result_path),
            "createdAt": self.created_at,
            "startedAt": self.started_at,
            "finishedAt": self.finished_at,
            "result": copy.deepcopy(self.result),
            "error": self.error,
            "exception": self.exception,
            "exitCode": self.exit_code,
        }


class DevRunService:
    """Per-app coordinator for devrun validate, simulate, and gated PC Player battle jobs."""

    def __init__(self, app, *, config_loader=load_devrun_config, gate_factory=None,
                 battle_timeout: float = 600):
        self.app = app
        self._config_loader = config_loader
        self._gate_factory = gate_factory
        self._battle_timeout = battle_timeout
        self._lock = threading.Lock()
        self._draft_locks: dict[str, threading.Lock] = {}
        self._cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._last_simulate: OrderedDict[tuple, dict[str, Any]] = OrderedDict()
        self._jobs: OrderedDict[str, BattleJob] = OrderedDict()
        self._requests: dict[str, tuple[threading.Event, threading.Event]] = {}
        self._early_cancels: OrderedDict[str, None] = OrderedDict()
        self._closed = False

    def config(self) -> DevRunConfig:
        return self._config_loader()

    def _gate(self, cfg: DevRunConfig) -> UnityGateAdapter:
        if self._gate_factory is not None:
            return self._gate_factory(cfg)
        return UnityGateAdapter(gate_path=cfg.unity_gate)

    def _draft_lock(self, draft_name: str) -> threading.Lock:
        with self._lock:
            lock = self._draft_locks.get(draft_name)
            if lock is None:
                lock = threading.Lock()
                self._draft_locks[draft_name] = lock
            return lock

    def _cache_get(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            value = self._cache.get(key)
            if value is None:
                return None
            self._cache.move_to_end(key)
            return copy.deepcopy(value)

    def _cache_put(self, key: str, value: dict[str, Any]) -> None:
        with self._lock:
            self._cache[key] = copy.deepcopy(value)
            self._cache.move_to_end(key)
            while len(self._cache) > _CACHE_MAX:
                self._cache.popitem(last=False)

    def status(self) -> dict[str, Any]:
        cfg = self.config()
        wf_exists = cfg.wfcheck is not None and cfg.wfcheck.is_file()
        pl_exists = cfg.player_exe is not None and cfg.player_exe.is_file()
        pl_available = pl_exists and cfg.player_devchannel
        if cfg.player_exe is None:
            pl_reason = "missing_config"
            pl_error = f"{PLAYER_UPGRADE_HINT}（未配置 devrun.player_exe）"
        elif not pl_exists:
            pl_reason = "file_not_found"
            pl_error = f"{PLAYER_UPGRADE_HINT}（路径不存在：{cfg.player_exe}）"
        elif not cfg.player_devchannel:
            pl_reason = "version_too_old"
            pl_error = f"{PLAYER_UPGRADE_HINT}（当前客户端不支持开发通道）"
        else:
            pl_reason = None
            pl_error = None
        if cfg.wfcheck is None:
            wf_error = "未配置 devrun.wfcheck（请在 profiles/local.json 或 WF_DEVRUN_WFCHECK 中配置 wfcheck.py）"
        elif not wf_exists:
            wf_error = f"配置的 devrun.wfcheck 不存在：{cfg.wfcheck}"
        else:
            wf_error = None
        gate_info = self._gate(cfg).inspect()
        if pl_available and not gate_info["available"]:
            pl_available = False
            pl_reason = "gate_unavailable"
            pl_error = gate_info["message"]
        return {
            "wfcheck": {
                "configured": cfg.wfcheck is not None,
                "exists": wf_exists,
                "available": wf_exists,
                "path": str(cfg.wfcheck) if cfg.wfcheck else None,
                "error": wf_error,
                "configKey": "devrun.wfcheck",
            },
            "player": {
                "configured": cfg.player_exe is not None,
                "exists": pl_exists,
                "available": pl_available,
                "path": str(cfg.player_exe) if cfg.player_exe else None,
                "reason": pl_reason,
                "error": pl_error,
                "hint": PLAYER_UPGRADE_HINT,
                "configKey": "devrun.unity_gate" if pl_reason == "gate_unavailable" else "devrun.player_exe",
            },
            "unityMode": is_unity_mode(cfg),
            "gate": gate_info,
        }

    def _require_wfcheck(self, cfg: DevRunConfig) -> Path:
        if cfg.wfcheck is None:
            raise DevRunConfigError(
                "未配置 devrun.wfcheck（请在 profiles/local.json 的 devrun.wfcheck 或环境变量 WF_DEVRUN_WFCHECK 中配置 wfcheck.py）",
                code="devrun_wfcheck_unconfigured",
                config_key="devrun.wfcheck",
            )
        if not cfg.wfcheck.is_file():
            raise DevRunConfigError(
                f"配置的 devrun.wfcheck 不存在：{cfg.wfcheck}",
                code="devrun_wfcheck_missing",
                config_key="devrun.wfcheck",
                path=str(cfg.wfcheck),
            )
        return cfg.wfcheck

    def _require_player(self, cfg: DevRunConfig) -> Path:
        if cfg.player_exe is None:
            raise DevRunConfigError(
                f"{PLAYER_UPGRADE_HINT}（未配置 devrun.player_exe）",
                code="devrun_player_unconfigured",
                config_key="devrun.player_exe",
            )
        if not cfg.player_exe.is_file():
            raise DevRunConfigError(
                f"{PLAYER_UPGRADE_HINT}（文件不存在：{cfg.player_exe}）",
                code="devrun_player_missing",
                config_key="devrun.player_exe",
                path=str(cfg.player_exe),
            )
        if not cfg.player_devchannel:
            raise DevRunConfigError(
                f"{PLAYER_UPGRADE_HINT}（当前版本不支持开发通道）",
                code="devrun_player_too_old",
                config_key="devrun.player_exe",
                path=str(cfg.player_exe),
            )
        return cfg.player_exe

    def _wfcheck_global_args(self, cfg: DevRunConfig) -> list[str]:
        args: list[str] = []
        if cfg.repo is not None:
            args += ["--repo", str(cfg.repo)]
        if cfg.unity_tree is not None:
            args += ["--unity-tree", str(cfg.unity_tree)]
        if cfg.store_dir is not None:
            args += ["--store-dir", str(cfg.store_dir)]
        return args

    def _run_wfcheck(self, cfg, tool, args, cancel, timeout):
        command = [sys.executable, "-B", "-m", "wf.studio.devrun_wfcheck",
                   str(tool), str(CACHE_ROOT), *self._wfcheck_global_args(cfg), *args]
        if cancel.is_set():
            raise Cancelled()
        try:
            with exclusive_cache(CACHE_ROOT, tool, cancel=cancel, timeout=timeout):
                with ProcessTree(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, encoding="utf-8", errors="replace",
                                 cwd=REPOSITORY, env=dict(os.environ, PYTHONIOENCODING="utf-8")) as tree:
                    stdout, stderr = tree.communicate(cancel, timeout)
                    return stdout, stderr, tree.proc.returncode
        except subprocess.TimeoutExpired:
            raise DevRunConfigError(f"wfcheck {args[0]} 执行超时", code="devrun_wfcheck_timeout",
                                    config_key="devrun.wfcheck", status=504) from None

    @contextmanager
    def _request(self, request_id=None):
        request_id = request_id or "internal-" + secrets.token_hex(12)
        cancel, done = threading.Event(), threading.Event()
        with self._lock:
            if self._closed or request_id in self._early_cancels:
                self._early_cancels.pop(request_id, None)
                raise DraftError("任务已取消")
            if request_id in self._requests:
                raise DraftError("任务标识已存在")
            self._requests[request_id] = (cancel, done)
        try:
            yield cancel
        except Cancelled:
            raise DraftError("任务已取消") from None
        finally:
            with self._lock:
                self._requests.pop(request_id, None)
                done.set()

    @contextmanager
    def _request_draft_lock(self, draft_name, cancel):
        lock = self._draft_lock(draft_name)
        while not lock.acquire(timeout=0.1):
            if cancel.is_set():
                raise Cancelled()
        try:
            if cancel.is_set():
                raise Cancelled()
            yield
        finally:
            lock.release()

    @staticmethod
    def _refresh_report(payload, mat, cached):
        payload.update(cached=cached, draftHash=mat.draft_hash, draftName=mat.draft_name,
                       devDataDir=str(mat.dev_data_dir), files=mat.files, revision=mat.revision)
        return payload

    def validate(self, kind: str, subject_id: str, *, all_tables: bool = False,
                 tables: list[str] | None = None, no_l2: bool = False, no_l3: bool = False,
                 force: bool = False) -> dict[str, Any]:
        cfg = self.config()
        wfcheck = self._require_wfcheck(cfg)
        canonical_id, _, _ = _resolve_subject(self.app, kind, subject_id)
        draft_name = _safe_draft_name(kind, canonical_id)
        with self._request() as cancel, self._request_draft_lock(draft_name, cancel):
            mat = materialize_dev_data(self.app, kind, canonical_id, dev_data_root=cfg.dev_data_root)
            clean_tables = sorted({str(t).strip() for t in (tables or []) if str(t).strip()})
            cache_key = _canonical_json({
                "op": "validate",
                "draft": mat.draft_name,
                "hash": mat.draft_hash,
                "allTables": bool(all_tables),
                "tables": clean_tables,
                "noL2": bool(no_l2),
                "noL3": bool(no_l3),
                "inputs": inputs_fingerprint(cfg, wfcheck),
            })
            hit = None if force else self._cache_get(cache_key)
            if hit is not None:
                return self._refresh_report(hit, mat, True)

            cmd = [
                "validate",
                "--dev-data-dir", str(mat.dev_data_dir),
            ]
            if all_tables:
                cmd.append("--all-tables")
            if clean_tables:
                cmd += ["--tables", ",".join(clean_tables)]
            if no_l2:
                cmd.append("--no-l2")
            if no_l3:
                cmd.append("--no-l3")

            output = self._run_wfcheck(cfg, wfcheck, cmd, cancel, 300)
            payload = _parse_json_stdout(*output, "wfcheck validate", ("issues", "summary"))
            self._refresh_report(payload, mat, False)
            self._cache_put(cache_key, payload)
            return payload

    def _validate_spec(self, spec: Any) -> dict[str, Any]:
        if not isinstance(spec, dict):
            raise DraftError("spec 必须是 JSON 对象")
        cleaned = copy.deepcopy(spec)
        quest_id = cleaned.get("quest_id", cleaned.get("questId"))
        try:
            qid_int = int(quest_id)
        except (TypeError, ValueError):
            qid_int = 0
        if qid_int <= 0:
            raise DraftError("spec.quest_id 必须是正整数")
        cleaned["quest_id"] = qid_int
        cleaned.pop("questId", None)
        if "quest_category" not in cleaned:
            cleaned["quest_category"] = cleaned.pop("questCategory", 15)
        category = cleaned.get("quest_category")
        if category in (0, "0", "hard_multi") or cleaned.pop("quest_kind", None) == "hard_multi":
            raise DraftError("共同决战暂不支持数值预演和游戏内试战")
        party = cleaned.get("party")
        if not isinstance(party, dict):
            raise DraftError("spec.party 必须是对象")
        return cleaned

    def simulate(self, kind: str, subject_id: str, *, spec: dict[str, Any], seeds: int = 3,
                 seed_list: list[str] | None = None, baseline_dir: str = "default",
                 request_id: str | None = None) -> dict[str, Any]:
        with self._request(request_id) as cancel:
            return self._simulate(kind, subject_id, spec, seeds, seed_list, baseline_dir, cancel)

    def _simulate(self, kind, subject_id, spec, seeds, seed_list, baseline_dir, cancel):
        cfg = self.config()
        wfcheck = self._require_wfcheck(cfg)
        try:
            seed_count = int(seeds)
        except (TypeError, ValueError):
            raise DraftError("seeds 必须是正整数") from None
        if not (1 <= seed_count <= 20):
            raise DraftError("seeds 必须在 1 到 20 之间")
        clean_spec = self._validate_spec(spec)
        clean_spec.pop("result_path", None)
        clean_spec.pop("resultPath", None)
        clean_seed_list = [str(s).strip() for s in (seed_list or []) if str(s).strip()]
        canonical_id, _, _ = _resolve_subject(self.app, kind, subject_id)
        self._check_boss_quest(kind, canonical_id, clean_spec)
        draft_name = _safe_draft_name(kind, canonical_id)

        with self._request_draft_lock(draft_name, cancel):
            mat = materialize_dev_data(self.app, kind, canonical_id, dev_data_root=cfg.dev_data_root)
            params_hash = hashlib.sha256(_canonical_json({
                "spec": clean_spec,
                "seeds": seed_count,
                "seedList": clean_seed_list,
                "baselineDir": baseline_dir,
            }).encode("utf-8")).hexdigest()[:20]
            cache_key = _canonical_json({
                "op": "simulate",
                "draft": mat.draft_name,
                "hash": mat.draft_hash,
                "params": params_hash,
                "inputs": inputs_fingerprint(cfg, wfcheck, baseline_dir),
            })
            hit = self._cache_get(cache_key)
            if cancel.is_set():
                raise Cancelled()
            if hit is not None:
                self._refresh_report(hit, mat, True)
                self._record_last_simulate(mat, clean_spec, hit)
                return hit

            specs_dir = cfg.dev_root / "specs"
            specs_dir.mkdir(parents=True, exist_ok=True)
            spec_path = specs_dir / f"{mat.draft_name}-{params_hash}.spec.json"
            spec_path.write_text(json.dumps(clean_spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

            cmd = [
                "simulate",
                "--spec", str(spec_path),
                "--seeds", str(seed_count),
                "--dev-data-dir", str(mat.dev_data_dir),
                "--baseline-dir", str(baseline_dir or "default"),
            ]
            if clean_seed_list:
                cmd += ["--seed-list", ",".join(clean_seed_list)]

            output = self._run_wfcheck(cfg, wfcheck, cmd, cancel, 600)
            if cancel.is_set():
                raise Cancelled()
            payload = _parse_json_stdout(*output, "wfcheck simulate", ("runs", "summary"))
            self._refresh_report(payload, mat, False)
            payload["spec"] = clean_spec
            if payload.get("ok"):
                self._cache_put(cache_key, payload)
                self._record_last_simulate(mat, clean_spec, payload)
            return payload

    def _record_last_simulate(self, mat, spec, payload):
        summary = payload.get("summary") or {}
        category = payload.get("questCategory", spec["quest_category"])
        quest_id = payload.get("questId", spec["quest_id"])
        entry = {
            "draftName": mat.draft_name, "questCategory": category, "questId": quest_id,
            "revision": mat.revision, "clearRate": summary.get("clearRate"),
            "clearCount": summary.get("clearCount"), "seeds": summary.get("seeds"),
            "updatedAt": _now_iso(),
        }
        key = (mat.draft_name, str(category), str(quest_id), mat.revision, mat.updated_at)
        with self._lock:
            self._last_simulate[key] = entry
            self._last_simulate.move_to_end(key)
            while len(self._last_simulate) > _CACHE_MAX:
                self._last_simulate.popitem(last=False)

    def last_simulate(self, kind, subject_id, category, quest_id):
        try:
            canonical, _, changeset = _resolve_subject(self.app, kind, subject_id)
            key = (_safe_draft_name(kind, canonical), str(category), str(quest_id),
                   (changeset or {}).get("revision"), (changeset or {}).get("updatedAt"))
        except DraftError:
            return None
        with self._lock:
            return copy.deepcopy(self._last_simulate.get(key))

    def start_battle(self, kind: str, subject_id: str, *, spec: dict[str, Any],
                     request_id: str | None = None) -> dict[str, Any]:
        cfg = self.config()
        player_exe = self._require_player(cfg)
        gate = self._gate(cfg)
        gate_info = gate.inspect()
        if not gate_info["available"]:
            raise DevRunConfigError(gate_info["message"], code="devrun_gate_unavailable",
                                    config_key="devrun.unity_gate", status=503)
        clean_spec = self._validate_spec(spec)
        canonical_id, _, _ = _resolve_subject(self.app, kind, subject_id)
        self._check_boss_quest(kind, canonical_id, clean_spec)
        draft_name = _safe_draft_name(kind, canonical_id)
        job_id = request_id or "job-" + secrets.token_hex(12)

        with self._request(job_id) as cancel, self._request_draft_lock(draft_name, cancel):
            with self._lock:
                if job_id in self._jobs:
                    raise DraftError("任务标识已存在")
                self._make_job_room(evict=False)
            draft = compile_dev_draft(self.app, kind, canonical_id)
            root = cfg.dev_root.resolve()
            job_dir = overlay_path(root, f"jobs/{job_id}")
            job_dir.mkdir(parents=True, exist_ok=False)
            overlay = job_dir / "overlay"
            overlay.mkdir()
            write_overlay(overlay, draft.members)

            spec_path = job_dir / "spec.json"
            result_path = job_dir / "result.json"
            clean_spec.pop("resultPath", None)
            clean_spec["result_path"] = str(result_path)
            spec_path.write_text(json.dumps(clean_spec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            job = BattleJob(job_id, kind, canonical_id, draft_name, overlay, spec_path,
                            result_path, job_dir / "runtime", player_exe, gate=gate_info, cancel_event=cancel)
            job.worker = threading.Thread(target=self._run_battle_job, args=(job, gate),
                                          name=f"devrun-battle-{job_id}", daemon=True)
            with self._lock:
                if self._closed or cancel.is_set():
                    raise Cancelled()
                self._make_job_room()
                self._jobs[job_id] = job
                job.worker.start()
                return job.snapshot()

    @staticmethod
    def _check_boss_quest(kind, canonical_id, spec):
        if kind == "boss" and canonical_id.startswith("hard_multi:") and spec["quest_category"] in (7, "7"):
            raise DraftError("共同决战暂不支持数值预演和游戏内试战")

    def _make_job_room(self, *, evict=True):
        if len(self._jobs) < _JOBS_MAX:
            return
        for key, job in self._jobs.items():
            if job.status in {"completed", "failed", "cancelled"}:
                if evict:
                    del self._jobs[key]
                return
        raise DevRunConfigError("试战任务已满，请等待或取消现有任务", code="devrun_jobs_full",
                                config_key="devrun.player_exe", status=429)

    def _run_battle_job(self, job: BattleJob, gate: UnityGateAdapter) -> None:
        def acquired():
            job.status = "starting"
            job.started_at = _now_iso()

        terminal = "failed"
        try:
            job.dev_root.mkdir()
            with gate.player_slot(f"studio-devrun-{job.id}", job.cancel_event, acquired) as options:
                cmd = _player_command(job.player_exe, job.dev_data_dir, job.spec_path, job.dev_root)
                with (job.spec_path.parent / "console.log").open("wb") as log:
                    with ProcessTree(cmd, stdout=log, stderr=subprocess.STDOUT, **options) as tree:
                        job.status = "running"
                        tree.communicate(job.cancel_event, self._battle_timeout)
                        job.exit_code = tree.proc.returncode
            if job.cancel_event.is_set():
                raise Cancelled()
            if not job.result_path.is_file():
                with (job.spec_path.parent / "console.log").open("rb") as log:
                    log.seek(max(0, log.seek(0, 2) - 1600))
                    detail = log.read().decode("utf-8", errors="replace").strip()[-400:]
                raise DraftError(f"试战已结束（退出码 {job.exit_code}），未生成结果文件"
                                 + (f"：{detail}" if detail else ""))
            parsed = json.loads(job.result_path.read_text(encoding="utf-8-sig"))
            job.result = parsed
            if parsed.get("outcome") == "exception" or parsed.get("exception"):
                job.exception = str(parsed.get("exception") or "试战异常")
                job.error = job.exception.splitlines()[0]
            else:
                terminal = "completed"
        except Cancelled:
            terminal = "cancelled"
        except subprocess.TimeoutExpired:
            job.error = "试战启动等待或运行超时"
        except Exception as exc:
            job.error = f"{type(exc).__name__}: {exc}"
        finally:
            job.gate = gate.inspect()
            with self._lock:
                job.finished_at = _now_iso()
                job.status = terminal

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
        return job.snapshot() if job is not None else None

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            request = self._requests.get(job_id)
            if job is not None:
                if job.finished_at is not None:
                    return {"ok": True, "id": job_id, "status": job.status}
                job.cancel_event.set()
            elif request is not None:
                request[0].set()
            elif re.fullmatch(r"(?:sim|job)-[a-f0-9-]{8,40}", job_id):
                # Separate HTTP requests can arrive out of order during unmount.
                self._early_cancels[job_id] = None
                while len(self._early_cancels) > _CACHE_MAX:
                    self._early_cancels.popitem(last=False)
            else:
                return {"ok": False, "id": job_id, "status": "not_found"}
        return {"ok": True, "id": job_id, "status": "cancelling"}

    def close(self):
        with self._lock:
            self._closed = True
            jobs = list(self._jobs.values())
            requests = list(self._requests.values())
            for job in jobs:
                job.cancel_event.set()
            for cancel, _ in requests:
                cancel.set()
        for job in jobs:
            job.worker.join()
        for _, done in requests:
            done.wait()

    def presets(self, *, character_id: str | None = None, element: str | None = None) -> dict[str, Any]:
        """Build default full-level same-element party and solo party presets."""
        chars = self.app.character_list()
        by_id = {str(c["id"]): c for c in chars}
        target = by_id.get(str(character_id)) if character_id else None
        wanted_el = target["element"] if target else (element or "火")

        def char_spec(cid_str: str) -> dict[str, Any]:
            return {
                "id": int(cid_str),
                "level": 100,
                "evolution_level": 1,
                "over_limit_step": 4,
                "mana_node_ids": "all",
                "awake": True,
            }

        def rarity_num(c: dict[str, Any]) -> int:
            try:
                return int(c.get("rarity") or 0)
            except (TypeError, ValueError):
                return 0

        same_el = [
            c for c in chars
            if str(c["id"]).isdigit()
            and str(c["id"]) != str(character_id or "")
            and c.get("element") == wanted_el
        ]
        same_el.sort(key=lambda c: (
            0 if c.get("origin") == "official" else 1,
            -rarity_num(c),
            int(c["id"]),
        ))
        others = [
            c for c in chars
            if str(c["id"]).isdigit()
            and str(c["id"]) != str(character_id or "")
            and c.get("element") != wanted_el
        ]
        others.sort(key=lambda c: (
            0 if c.get("origin") == "official" else 1,
            -rarity_num(c),
            int(c["id"]),
        ))
        pool = same_el + others

        main_ids: list[str] = []
        if target and str(target["id"]).isdigit():
            main_ids.append(str(target["id"]))
        for c in pool:
            if len(main_ids) >= 3:
                break
            main_ids.append(str(c["id"]))
        used = set(main_ids)
        unison_ids: list[str] = []
        for c in pool:
            if len(unison_ids) >= 3:
                break
            if str(c["id"]) not in used:
                unison_ids.append(str(c["id"]))
                used.add(str(c["id"]))

        equip_ids = list(DEFAULT_EQUIPMENTS)
        try:
            eq_table = self.app.source.table("equipment")
            if isinstance(eq_table, dict) and eq_table:
                available = [eid for eid in DEFAULT_EQUIPMENTS if str(eid) in eq_table]
                if len(available) < 3:
                    for k in eq_table:
                        if str(k).isdigit() and int(k) not in available:
                            available.append(int(k))
                        if len(available) >= 3:
                            break
                if available:
                    equip_ids = available[:3]
        except Exception:
            pass

        def pad3(items):
            out = list(items[:3])
            while len(out) < 3:
                out.append(None)
            return out

        default_party = {
            "characters": pad3([char_spec(cid) for cid in main_ids]),
            "unison_characters": pad3([char_spec(cid) for cid in unison_ids]),
            "equipments": pad3([{"id": eid, "level": 5, "enhancement": 0} for eid in equip_ids]),
            "ability_soul_ids": pad3(equip_ids),
        }
        solo_party = {
            "characters": [char_spec(main_ids[0]) if main_ids else None, None, None],
            "unison_characters": [None, None, None],
            "equipments": [{"id": equip_ids[0], "level": 5, "enhancement": 0} if equip_ids else None, None, None],
            "ability_soul_ids": [equip_ids[0] if equip_ids else None, None, None],
        }
        return {
            "element": wanted_el,
            "defaultQuest": dict(DEFAULT_PRACTICE_QUEST),
            "defaultParty": default_party,
            "soloParty": solo_party,
        }
