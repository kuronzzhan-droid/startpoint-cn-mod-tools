"""Unity DevRun backend: fast dev-data overlay, headless wfcheck, and gated PC Player launch.

Zero packaging, zero build_delivery, zero APK collision checks: compiled draft members are
diff-synced directly into ``work/dev-data/<draft_name>/<logical_path>`` and passed via
``--dev-data-dir`` / ``--pl-dev-data-dir``.
"""
from __future__ import annotations

import copy
import datetime as _dt
import json
import os
import re
import secrets
import subprocess
import sys
import threading
from contextlib import contextmanager
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from wf import paths
from wf.deliver.changeset import member_name, relative_path, sha256
from wf.paths import REPOSITORY

from .deliver_bridge import compile_draft
from .devrun_baseline import annotate_baseline, compare_reference, quest_category, require_baseline_current, resolve_baseline
from .devrun_candidate import (
    CompiledDevDraft, bind_candidate, canonical_json as _canonical_json, has_unity_base, require_current_base,
)
from .devrun_launch import UnityGateAdapter
from .devrun_overlay import overlay_path, write_overlay
from .devrun_process import Cancelled, ProcessTree
from .devrun_wfcheck import CACHE_ROOT, exclusive_cache, inputs_fingerprint
from .drafts import DraftError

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


def _discover_unity_gate(*anchors: Path | None) -> Path | None:
    """Locate ws/unity_gate.py near configured Unity paths without hardcoding machine paths."""
    for anchor in anchors:
        if anchor is None:
            continue
        for parent in anchor.parents:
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
    repo = pick_path("WF_DEVRUN_REPO", "repo")
    # Prefer the project gate next to the configured checkout or build over a path override.
    unity_gate = _discover_unity_gate(
        repo / "ws" / "unity_gate.py" if repo is not None else None, player_exe, wfcheck,
    )
    if unity_gate is None:
        unity_gate = pick_path("WF_DEVRUN_UNITY_GATE", "unity_gate", "devrun_unity_gate")
    store_dir = pick_path("WF_DEVRUN_STORE_DIR", "store_dir")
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
        changeset = store.load(quest)
        canonical = quest
        if changeset is None:
            try:
                from wf.boss.reader import BossReader
                found = BossReader(app.source).find(quest)
            except (ValueError, KeyError):
                pass
            else:
                canonical = found["selector"]
                changeset = store.load(canonical)
        store.directory(canonical)
        return canonical, store, changeset
    raise DraftError(f"不支持的草稿类型：{kind}")


def compile_dev_draft(app, kind: str, subject_id: str, *, config=None) -> CompiledDevDraft:
    """Load a single candidate using the app's per-kind compiler or the legacy draft reader."""
    adapter = getattr(app, "devrun_compilers", {}).get(kind)
    if adapter is not None:
        draft = adapter(app, subject_id, config)
    elif kind == "character":
        canonical_id, store, changeset = _resolve_subject(app, kind, subject_id)
        if changeset and "characterAuthoring" in changeset:
            from .devrun_base import open_unity_base

            with open_unity_base(config or load_devrun_config(), version=app.source.version) as base:
                draft = _compile_formal_character(app, kind, canonical_id, store, changeset, unity_base=base)
                return bind_candidate(draft, base)
        draft = _compile_legacy(app, kind, subject_id)
    elif kind == "boss":
        from .stage_devrun import compile_stage_dev_draft, legacy_entry

        subject_id = str(subject_id).strip()
        try:
            if subject_id.startswith("stage:"):
                config = config or load_devrun_config()
                draft = compile_stage_dev_draft(app, subject_id, config)
            else:
                draft = _compile_legacy(app, kind, subject_id)
                draft.entry = legacy_entry(app.source, draft)
        except (ValueError, KeyError, OSError) as exc:
            if isinstance(exc, DraftError):
                raise
            raise DraftError(str(exc)) from exc
    else:
        draft = _compile_legacy(app, kind, subject_id)
    if (draft.kind != kind or not draft.name.startswith(f"{kind}-")
            or not _SAFE_DRAFT_NAME.fullmatch(draft.name) or ".." in draft.name):
        raise DraftError("DevRun 编译器返回无效的候选身份")
    if config is not None and has_unity_base(config):
        from .devrun_base import open_unity_base

        with open_unity_base(config, version=draft.base_version) as base:
            draft = bind_candidate(draft, base)
    elif draft.base_inputs:
        raise DraftError("候选声明了 Unity 基底输入，请配置 DevRun 基底")
    return draft


def _compile_formal_character(app, kind, canonical_id, store, changeset, *, unity_base):
    draft_name = _safe_draft_name(kind, canonical_id)
    desired: dict[str, bytes] = {}
    member_before: dict[str, str] = {}
    servers, server_before = {}, {}
    trial, base_inputs = None, {}
    if changeset and (changeset.get("changes") or unity_base is not None):
        server_dir = getattr(app, "server_dir", None)
        members, servers, server_before, _, _ = compile_draft(
            app.source,
            store,
            changeset,
            server_dir=server_dir,
            client_profile=False,
            provides=None,
            **({"unity_base": unity_base} if unity_base is not None else {}),
        )
        if store.load(canonical_id) != changeset:
            raise DraftError("编译期间草稿已更新，请重新校验当前候选")
        if unity_base is not None:
            from .devrun_character import trial_profile
            for logical in {path.split("/", 1)[1]
                            for path in changeset["characterAuthoring"].get("baseInputs", {})
                            if path.startswith(("target/", "effective/"))}:
                base_inputs.update(unity_base.tables.snapshot(logical) if logical.endswith(".orderedmap")
                                   else unity_base.snapshot([logical]))
            trial = trial_profile(app.source, unity_base, changeset,
                                  {logical: raw for (_, logical), raw in members.items()}, server_dir)
        # Prefer "common" over other roots when the same logical path appears more than once.
        ordered = sorted(members.items(), key=lambda item: (0 if item[0][0] == "common" else 1, item[0][1]))
        for (root, logical), raw in ordered:
            rel = relative_path(logical)
            if root == "production_en":
                rel = f"production_en/{rel}"
            before = (unity_base.read(rel) if unity_base is not None
                      else _baseline_bytes(app.source, root, logical))
            if raw == before:
                continue
            if rel not in desired:
                desired[rel] = raw
                if before is not None:
                    member_before[rel] = sha256(before)
    return CompiledDevDraft(
        kind, canonical_id, draft_name, (changeset or {}).get("revision"), desired, servers, server_before,
        member_before=member_before, base_version=str(getattr(app.source, "version", "")),
        trial=trial, server_inputs=server_before,
        base_inputs=base_inputs,
    )


def _compile_legacy(app, kind, subject_id):
    canonical_id, store, changeset = _resolve_subject(app, kind, subject_id)
    draft_name = _safe_draft_name(kind, canonical_id)
    desired: dict[str, bytes] = {}
    member_before: dict[str, str] = {}
    servers, server_before = {}, {}
    if changeset and changeset.get("changes"):
        # Stores replace their changeset atomically. Reject an edit during a
        # compilation that may also have read draft-owned media.
        members, servers, server_before, _, _ = compile_draft(
            app.source,
            store,
            changeset,
            server_dir=getattr(app, "server_dir", None),
            client_profile=False,
            provides=None,
        )
        if store.load(canonical_id) != changeset:
            raise DraftError("编译期间草稿已更新，请重新校验当前候选")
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
                    member_before[rel] = sha256(before)
    return CompiledDevDraft(kind, canonical_id, draft_name, (changeset or {}).get("revision"),
                            desired, servers, server_before, member_before,
                            str(getattr(app.source, "version", "")))


def materialize_dev_data(app, kind: str, subject_id: str, *,
                         dev_data_root: Path | None = None, config=None,
                         revision=None, draft_hash=None) -> MaterializedDraft:
    """Diff-sync changed client files into work/dev-data/<name>."""
    draft = compile_dev_draft(app, kind, subject_id, config=config)
    draft.require_binding(revision, draft_hash)
    return _write_dev_data(draft, dev_data_root or DEFAULT_DEV_DATA_ROOT)


def _write_dev_data(draft, root, *, directory=None):
    root_dir = root.resolve()
    root_dir.mkdir(parents=True, exist_ok=True)
    name = directory or draft.name
    target_dir = overlay_path(root_dir, name)
    manifest = overlay_path(root_dir, f".{name}.owned.json")
    target_dir.mkdir(exist_ok=True)
    written, unchanged, deleted = write_overlay(target_dir, draft.members, manifest=manifest)
    return MaterializedDraft(
        kind=draft.kind,
        subject_id=draft.subject_id,
        draft_name=draft.name,
        dev_data_dir=target_dir,
        draft_hash=draft.draft_hash,
        files=sorted(draft.members),
        written=written,
        unchanged=unchanged,
        deleted=deleted,
        revision=draft.revision,
    )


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
    return [
        str(player_exe),
        "--pl-dev-data-dir", str(dev_data_dir),
        "--pl-dev-battle", str(spec_path),
        "--pl-test-root", str(dev_root),
        "-screen-fullscreen", "0",
        "-screen-width", "1280",
        "-screen-height", "720",
        "--no-audio",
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
    binding: dict
    spec_sha256: str
    status: str = "queued"
    gate: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=_now_iso)
    started_at: str | None = None
    finished_at: str | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    exception: str | None = None
    exit_code: int | None = None
    worker: threading.Thread | None = field(default=None, repr=False)
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)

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
            **self.binding,
            "specSha256": self.spec_sha256,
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
                 poll_interval: float = 1.5, battle_timeout: float = 900):
        self.app = app
        self._config_loader = config_loader
        self._gate_factory = gate_factory
        self._poll_interval = max(0.05, float(poll_interval))
        self._battle_timeout = battle_timeout
        self._lock = threading.Lock()
        self._draft_locks: dict[str, threading.Lock] = {}
        self._cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._last_simulate: OrderedDict[tuple, dict[str, Any]] = OrderedDict()
        self._jobs: OrderedDict[str, BattleJob] = OrderedDict()
        self._requests: dict[str, tuple[threading.Event, threading.Event]] = {}
        self._early_cancels = OrderedDict()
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
        gate = self._gate(cfg)
        gate_info = gate.inspect()
        pl_config_key = "devrun.player_exe"
        if pl_available:
            gate_error = self._battle_launch_error(cfg, gate)
            if gate_error:
                pl_available = False
                pl_reason = gate_error.code
                pl_error = str(gate_error)
                pl_config_key = gate_error.config_key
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
                "configKey": pl_config_key,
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

    def _battle_launch_error(self, cfg: DevRunConfig, gate: UnityGateAdapter) -> DevRunConfigError | None:
        if not gate.inspect().get("configured"):
            return DevRunConfigError(
                "未找到项目的 Unity 统一启动入口（需要 unity_gate.py、resource-gate.sh 和 tools/pc_test_launch.py）",
                code="devrun_gate_unavailable", config_key="devrun.unity_gate", status=503,
                path=str(cfg.unity_gate) if cfg.unity_gate else None,
            )
        if cfg.player_exe and not (cfg.player_exe.stem.lower().startswith("wfport")
                                   and cfg.player_exe.suffix.lower() == ".exe"):
            return DevRunConfigError(
                "统一闸只跟踪 WFPort 开发客户端，请配置 WFPort*.exe",
                code="devrun_player_not_counted", config_key="devrun.player_exe", path=str(cfg.player_exe),
            )
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata and cfg.dev_root.resolve().is_relative_to((Path(local_appdata) / "WFPort").resolve()):
            return DevRunConfigError(
                "请配置独立试战目录（devrun.dev_root）",
                code="devrun_shared_profile", config_key="devrun.dev_root", path=str(cfg.dev_root),
            )
        return None

    def _wfcheck_global_args(self, cfg: DevRunConfig) -> list[str]:
        args: list[str] = []
        if cfg.repo is not None:
            args += ["--repo", str(cfg.repo)]
        if cfg.unity_tree is not None:
            args += ["--unity-tree", str(cfg.unity_tree)]
        if cfg.store_dir is not None:
            args += ["--store-dir", str(cfg.store_dir)]
        return args

    def _candidate(self, config, kind, subject_id, revision, draft_hash):
        draft = compile_dev_draft(self.app, kind, subject_id, config=config)
        draft.require_binding(revision, draft_hash)
        return draft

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
    def _refresh_report(payload, draft, mat, cached):
        payload.update(draft.binding(), cached=cached, draftName=mat.draft_name,
                       devDataDir=str(mat.dev_data_dir), files=mat.files)
        return payload

    def validate(self, kind: str, subject_id: str, *, all_tables: bool = False,
                 tables: list[str] | None = None, no_l2: bool = False, no_l3: bool = False,
                 force: bool = False, revision: int | None = None,
                 draft_hash: str | None = None) -> dict[str, Any]:
        cfg = self.config()
        wfcheck = self._require_wfcheck(cfg)
        draft = self._candidate(cfg, kind, subject_id, revision, draft_hash)
        with self._request() as cancel, self._request_draft_lock(draft.name, cancel):
            require_current_base(draft, cfg, server_dir=getattr(self.app, "server_dir", None))
            if draft.trial is not None:
                from .devrun_character_baseline import frozen_root

                mat = _write_dev_data(draft, frozen_root(cfg, draft.draft_hash), directory="d")
            else:
                mat = _write_dev_data(draft, cfg.dev_data_root / draft.draft_hash[:24])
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
                return self._refresh_report(hit, draft, mat, True)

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
            require_current_base(draft, cfg, server_dir=getattr(self.app, "server_dir", None))
            payload = _parse_json_stdout(*output, "wfcheck validate", ("issues", "summary"))
            self._refresh_report(payload, draft, mat, False)
            self._cache_put(cache_key, payload)
            return payload

    def _validate_spec(self, spec: Any) -> dict[str, Any]:
        if not isinstance(spec, dict):
            raise DraftError("spec 必须是 JSON 对象")
        cleaned = copy.deepcopy(spec)
        if cleaned.pop("quest_kind", None) == "hard_multi":
            raise DraftError("共同决战暂不支持数值预演和游戏内试战")
        cleaned.update(self._quest_identity(cleaned))
        cleaned.pop("questId", None)
        cleaned.pop("questCategory", None)
        party = cleaned.get("party")
        if not isinstance(party, dict):
            raise DraftError("spec.party 必须是对象")
        return cleaned

    @staticmethod
    def _quest_identity(spec):
        value = spec.get("quest_id", spec.get("questId"))
        if (type(value) not in (int, str) or not re.fullmatch(r"[0-9]{1,10}", str(value))
                or not 1 <= int(value) <= 2_147_483_647):
            raise DraftError("spec.quest_id 必须是有效正整数")
        raw_category = spec.get("quest_category", spec.get("questCategory", 15))
        if type(raw_category) not in (int, str):
            raise DraftError("spec.quest_category 必须是类别编号或名称")
        category = quest_category(raw_category)
        if category == 0:
            raise DraftError("spec.quest_category 无效：共同决战仅支持校验和导出")
        if ((isinstance(category, int) and not 1 <= category <= 2_147_483_647)
                or (isinstance(category, str) and not re.fullmatch(r"[A-Za-z][A-Za-z_-]*", category.strip()))):
            raise DraftError("spec.quest_category 无效")
        if category == 26:
            raise DraftError("共同决战仅支持校验和导出")
        return {"quest_id": int(value), "quest_category": category}

    def simulate(self, kind: str, subject_id: str, *, spec: dict[str, Any], seeds: int = 3,
                 seed_list: list[str] | None = None, baseline_dir: str = "default",
                 request_id: str | None = None, revision: int | None = None,
                 draft_hash: str | None = None, baseline_quest: dict | None = None,
                 baseline_hash: str | None = None, baseline_character: str | None = None) -> dict[str, Any]:
        with self._request(request_id) as cancel:
            return self._simulate(kind, subject_id, spec, seeds, seed_list, baseline_dir, revision,
                                  draft_hash, baseline_quest, baseline_hash, baseline_character, cancel)

    def _simulate(self, kind, subject_id, spec, seeds, seed_list, baseline_dir, revision,
                  draft_hash, baseline_quest, baseline_hash, baseline_character, cancel):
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
        if baseline_quest is not None:
            if not isinstance(baseline_quest, dict) or not ({"quest_category", "questCategory"} & baseline_quest.keys()):
                raise DraftError("baselineQuest 必须包含关卡类别和 ID")
            baseline_quest = self._quest_identity(baseline_quest)
        draft = self._candidate(cfg, kind, subject_id, revision, draft_hash)
        from .stage_devrun import require_trial_entry

        self._check_boss_quest(kind, draft.subject_id, clean_spec)

        require_trial_entry(draft, clean_spec)
        if draft.trial is not None:
            if baseline_quest is not None:
                raise DraftError("正式角色请用冻结修订或指定母本作为基线")
            return self._simulate_character(cfg, wfcheck, draft, clean_spec, seed_count,
                                            clean_seed_list, baseline_dir, baseline_hash,
                                            baseline_character, cancel)
        if baseline_hash or baseline_character:
            raise DraftError("冻结修订和指定母本对照仅用于正式新角色")
        baseline = resolve_baseline(cfg, clean_spec, baseline_dir, baseline_quest)

        with self._request_draft_lock(draft.name, cancel):
            require_current_base(draft, cfg, server_dir=getattr(self.app, "server_dir", None))
            require_baseline_current(cfg, baseline)
            mat = _write_dev_data(draft, cfg.dev_data_root / draft.draft_hash[:24])
            cache_key = _canonical_json({
                "op": "simulate",
                "hash": mat.draft_hash,
                "spec": clean_spec,
                "seeds": seed_count,
                "seedList": clean_seed_list,
                "baseline": baseline.cache_identity(),
                "inputs": inputs_fingerprint(cfg, wfcheck, baseline.directory or "default"),
            })
            if cancel.is_set():
                raise Cancelled()
            hit = self._cache_get(cache_key)
            if hit is not None:
                self._refresh_report(hit, draft, mat, True)
                self._record_last_simulate(draft, clean_spec, hit)
                return hit

            specs_dir = cfg.dev_root / "specs"
            specs_dir.mkdir(parents=True, exist_ok=True)
            params_hash = sha256(cache_key.encode("utf-8"))
            spec_path = specs_dir / f"{params_hash}.json"
            spec_path.write_text(_canonical_json(clean_spec) + "\n", encoding="utf-8")

            cmd = [
                "simulate",
                "--spec", str(spec_path),
                "--seeds", str(seed_count),
                "--dev-data-dir", str(mat.dev_data_dir),
            ]
            if clean_seed_list:
                cmd += ["--seed-list", ",".join(clean_seed_list)]
            if baseline.directory is not None:
                cmd += ["--baseline-dir", baseline.directory]
            payload = self._simulate_process(cfg, wfcheck, cmd, cancel)
            if baseline.reference is not None and payload.get("runs"):
                ref_path = specs_dir / f"{params_hash}-reference.json"
                ref_path.write_text(_canonical_json({**clean_spec, **baseline.reference}) + "\n", encoding="utf-8")
                ref_cmd = cmd.copy()
                ref_cmd[ref_cmd.index("--spec") + 1] = str(ref_path)
                index = ref_cmd.index("--dev-data-dir")
                del ref_cmd[index:index + 2]
                reference = self._simulate_process(cfg, wfcheck, ref_cmd, cancel)
                compare_reference(payload, reference)

            require_current_base(draft, cfg, server_dir=getattr(self.app, "server_dir", None))
            require_baseline_current(cfg, baseline)
            annotate_baseline(payload, baseline)
            if "runs" not in payload:
                raise DraftError(payload.get("message") or payload.get("error") or "wfcheck 未返回预演报告")
            payload.update(draft.binding(), cached=False, draftName=mat.draft_name,
                           devDataDir=str(mat.dev_data_dir), files=mat.files, spec=clean_spec)
            if payload.get("ok") and not any(run.get("exception") for run in payload["runs"]):
                self._cache_put(cache_key, payload)
                self._record_last_simulate(draft, clean_spec, payload)
            return payload

    def _simulate_character(self, cfg, wfcheck, draft, spec, seeds, seed_list,
                            baseline_dir, baseline_hash, baseline_character, cancel):
        from .devrun_character import baseline_spec
        from .devrun_character_baseline import formal_baseline, frozen_root

        with self._request_draft_lock(draft.name, cancel):
            require_current_base(draft, cfg, server_dir=getattr(self.app, "server_dir", None))
            baseline = formal_baseline(self.app, cfg, draft, spec, baseline_dir, baseline_hash, baseline_character)
            root = frozen_root(cfg, draft.draft_hash)
            manifest_path = root / "candidate.json"
            if manifest_path.exists() and json.loads(manifest_path.read_bytes()) != draft.manifest():
                raise DraftError("冻结目录的候选哈希不一致")
            mat = _write_dev_data(draft, root, directory="d")
            key = _canonical_json({
                "op": "simulate", "hash": mat.draft_hash, "spec": spec, "seeds": seeds,
                "seedList": seed_list, "baseline": baseline.label, "inputs": inputs_fingerprint(cfg, wfcheck, baseline_dir),
            })
            hit = self._cache_get(key)
            if hit is not None:
                self._refresh_report(hit, draft, mat, True)
                self._record_last_simulate(draft, spec, hit)
                return hit

            specs = cfg.dev_root / "specs"
            specs.mkdir(parents=True, exist_ok=True)
            slug = sha256(key.encode("utf-8"))
            payload = self._run_character_spec(cfg, wfcheck, specs / f"{slug}.json", spec, seeds,
                                               seed_list, mat.dev_data_dir, cancel)
            if baseline.character is not None and payload.get("runs"):
                reference = baseline_spec(spec, draft.trial["character"], baseline.character)
                before = self._run_character_spec(cfg, wfcheck, specs / f"{slug}-reference.json",
                                                  reference, seeds, seed_list, baseline.data_dir, cancel)
                compare_reference(payload, before)
            require_current_base(draft, cfg, server_dir=getattr(self.app, "server_dir", None))
            annotate_baseline(payload, baseline)
            if "runs" not in payload:
                raise DraftError(payload.get("message") or payload.get("error") or "wfcheck 未返回预演报告")
            payload.update(draft.binding(), cached=False, draftName=mat.draft_name,
                           devDataDir=str(mat.dev_data_dir), files=mat.files, spec=spec)
            if payload.get("ok") and not any(run.get("exception") for run in payload["runs"]):
                if not manifest_path.exists():
                    temporary = manifest_path.with_suffix(f".{secrets.token_hex(4)}.tmp")
                    try:
                        temporary.write_text(_canonical_json(draft.manifest()) + "\n", encoding="utf-8")
                        temporary.replace(manifest_path)
                    finally:
                        temporary.unlink(missing_ok=True)
                self._cache_put(key, payload)
                self._record_last_simulate(draft, spec, payload)
            return payload

    def _run_character_spec(self, cfg, wfcheck, path, spec, seeds, seed_list, data_dir, cancel):
        path.write_text(_canonical_json(spec) + "\n", encoding="utf-8")
        cmd = ["simulate", "--spec", str(path), "--seeds", str(seeds)]
        if data_dir is not None:
            cmd += ["--dev-data-dir", str(data_dir)]
        if seed_list:
            cmd += ["--seed-list", ",".join(seed_list)]
        return self._simulate_process(cfg, wfcheck, cmd, cancel)

    def _simulate_process(self, cfg, wfcheck, cmd, cancel):
        output = self._run_wfcheck(cfg, wfcheck, cmd, cancel, 600)
        if cancel.is_set():
            raise Cancelled()
        return _parse_json_stdout(*output, "wfcheck simulate", ("runs", "summary"))

    def _record_last_simulate(self, draft, spec, payload):
        summary = payload.get("summary") or {}
        category = payload.get("questCategory", spec["quest_category"])
        quest_id = payload.get("questId", spec["quest_id"])
        entry = {
            "draftName": draft.name, "draftHash": draft.draft_hash, "revision": draft.revision,
            "questCategory": category, "questId": quest_id, "clearRate": summary.get("clearRate"),
            "clearCount": summary.get("clearCount"), "seeds": summary.get("seeds"), "updatedAt": _now_iso(),
        }
        key = (draft.name, str(category), str(quest_id), draft.revision, draft.draft_hash)
        with self._lock:
            self._last_simulate[key] = entry
            self._last_simulate.move_to_end(key)
            while len(self._last_simulate) > _CACHE_MAX:
                self._last_simulate.popitem(last=False)

    def last_simulate(self, kind, subject_id, category="", quest_id=""):
        try:
            draft = compile_dev_draft(self.app, kind, subject_id, config=self.config())
        except DraftError:
            return None
        with self._lock:
            if category or quest_id:
                key = (draft.name, str(category), str(quest_id), draft.revision, draft.draft_hash)
                return copy.deepcopy(self._last_simulate.get(key))
            for key in reversed(self._last_simulate):
                if key[0] == draft.name and key[3:] == (draft.revision, draft.draft_hash):
                    return copy.deepcopy(self._last_simulate[key])
        return None

    def start_battle(self, kind: str, subject_id: str, *, spec: dict[str, Any],
                     revision: int | None = None, draft_hash: str | None = None,
                     request_id: str | None = None) -> dict[str, Any]:
        cfg = self.config()
        player_exe = self._require_player(cfg)
        gate = self._gate(cfg)
        launch_error = self._battle_launch_error(cfg, gate)
        if launch_error:
            raise launch_error
        clean_spec = self._validate_spec(spec)
        job_id = request_id or "job-" + secrets.token_hex(12)
        if not re.fullmatch(r"job-[a-f0-9-]{8,40}", job_id):
            raise DraftError("无效的试战任务标识")
        with self._request(job_id) as cancel:
            with self._lock:
                if job_id in self._jobs:
                    raise DraftError("任务标识已存在")
                self._make_job_room(evict=False)
            draft = self._candidate(cfg, kind, subject_id, revision, draft_hash)
            with self._request_draft_lock(draft.name, cancel):
                return self._queue_battle(cfg, gate, player_exe, draft, clean_spec, job_id, cancel)

    def _queue_battle(self, cfg, gate, player_exe, draft, clean_spec, job_id, cancel):
        from .stage_devrun import require_trial_entry

        self._check_boss_quest(draft.kind, draft.subject_id, clean_spec)
        require_trial_entry(draft, clean_spec)
        if draft.trial is not None:
            from .devrun_character import require_character

            require_character(clean_spec, draft.subject_id)
        require_current_base(draft, cfg, server_dir=getattr(self.app, "server_dir", None))
        root = cfg.dev_root.resolve()
        job_dir = overlay_path(root, f"jobs/{job_id}")
        job_dir.mkdir(parents=True, exist_ok=False)
        mat = _write_dev_data(draft, job_dir, directory="d")
        (job_dir / "candidate.json").write_text(_canonical_json(draft.manifest()) + "\n", encoding="utf-8")
        spec_path = job_dir / "spec.json"
        result_path = job_dir / "result.json"
        clean_spec.pop("resultPath", None)
        clean_spec["result_path"] = str(result_path)
        spec_path.write_text(_canonical_json(clean_spec) + "\n", encoding="utf-8")

        job = BattleJob(
            id=job_id, kind=draft.kind, subject_id=draft.subject_id, draft_name=draft.name,
            dev_data_dir=mat.dev_data_dir, spec_path=spec_path, result_path=result_path,
            dev_root=job_dir / "runtime", player_exe=player_exe, binding=draft.binding(),
            spec_sha256=sha256(spec_path.read_bytes()), gate=gate.inspect(), cancel_event=cancel,
        )
        job.worker = threading.Thread(
            target=self._run_battle_job, args=(job, gate, cfg, draft),
            name=f"devrun-battle-{job_id}", daemon=True,
        )
        with self._lock:
            if self._closed or cancel.is_set():
                raise Cancelled()
            self._make_job_room()
            queued = job.snapshot()
            self._jobs[job_id] = job
            job.worker.start()
            return queued

    @staticmethod
    def _check_boss_quest(kind, canonical_id, spec):
        if kind == "boss" and canonical_id.startswith("hard_multi:") and spec["quest_category"] in (7, "7"):
            raise DraftError("共同决战仅支持校验和导出")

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

    def _run_battle_job(self, job: BattleJob, gate: UnityGateAdapter, config: DevRunConfig,
                        draft: CompiledDevDraft) -> None:
        def verify_inputs() -> None:
            require_current_base(draft, config, server_dir=getattr(self.app, "server_dir", None))
            actual = {path.relative_to(job.dev_data_dir).as_posix(): sha256(path.read_bytes())
                      for path in job.dev_data_dir.rglob("*") if path.is_file()}
            if (actual != draft.manifest()["members"]
                    or sha256(job.spec_path.read_bytes()) != job.spec_sha256):
                raise DraftError("排队试战的候选数据或战斗规格已变化")

        def progress(stage: str, snapshot: dict) -> None:
            job.gate = snapshot
            if stage == "starting":
                job.started_at = _now_iso()
            job.status = stage

        status = "failed"
        try:
            job.dev_root.mkdir()
            cmd = _player_command(job.player_exe, job.dev_data_dir, job.spec_path, job.dev_root)
            job.exit_code, detail = gate.run(
                cmd, job.spec_path.parent, job.cancel_event, verify_inputs, progress,
                poll_interval=min(0.2, self._poll_interval), battle_timeout=self._battle_timeout,
            )
            if job.cancel_event.is_set():
                status = "cancelled"
            elif job.result_path.is_file():
                try:
                    parsed = json.loads(job.result_path.read_text(encoding="utf-8-sig"))
                    if not isinstance(parsed, dict):
                        raise ValueError("应为 JSON 对象")
                except (OSError, ValueError) as exc:
                    job.error = f"结果文件解析失败：{exc}"
                    return
                job.result = parsed
                exc_text = parsed.get("exception")
                if parsed.get("outcome") == "exception" or exc_text:
                    job.exception = str(exc_text or "试战异常")
                    job.error = next(iter(job.exception.splitlines()), "试战异常")
                else:
                    status = "completed"
            else:
                job.error = f"试战已结束（退出码 {job.exit_code}），但未生成结果文件"
                if detail:
                    job.error += f"。{detail[-400:]}"
        except Cancelled:
            status = "cancelled"
        except subprocess.TimeoutExpired:
            job.error = "试战启动等待或运行超时"
        except Exception as exc:
            job.error = f"{type(exc).__name__}: {exc}"
        finally:
            job.gate = gate.inspect()
            with self._lock:
                job.finished_at = _now_iso()
                job.status = status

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

    def presets(self, *, character_id: str | None = None, element: str | None = None,
                revision: int | None = None) -> dict[str, Any]:
        """Build default full-level same-element party and solo party presets."""
        draft, candidate, trial_specs, effective_equipment = None, None, {}, None
        chars = self.app.character_list()
        if character_id:
            cid, store, changeset = _resolve_subject(self.app, "character", character_id)
            if changeset and "characterAuthoring" in changeset:
                from .devrun_base import open_unity_base
                from .devrun_character import effective_party
                with open_unity_base(self.config(), version=self.app.source.version) as base:
                    draft = bind_candidate(
                        _compile_formal_character(self.app, "character", cid, store, changeset, unity_base=base), base)
                    draft.require_binding(revision, None)
                    candidate = draft.trial["character"]
                    element = draft.trial["element"]
                    chars, trial_specs, effective_equipment = effective_party(self.app, base, element, cid)
        by_id = {str(c["id"]): c for c in chars}
        target = by_id.get(str(character_id)) if character_id else None
        wanted_el = target["element"] if target else (element or "火")

        def char_spec(cid_str: str) -> dict[str, Any]:
            if candidate is not None:
                return candidate if cid_str == character_id else trial_specs[cid_str]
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
        if candidate is not None:
            main_ids.append(character_id)
        elif target and str(target["id"]).isdigit():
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
            eq_table = effective_equipment if candidate is not None else self.app.source.table("equipment")
            if candidate is not None and not eq_table:
                equip_ids = []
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
            **(draft.binding() if draft is not None else {}),
            "element": wanted_el,
            "defaultQuest": dict(DEFAULT_PRACTICE_QUEST),
            "defaultParty": default_party,
            "soloParty": solo_party,
        }
