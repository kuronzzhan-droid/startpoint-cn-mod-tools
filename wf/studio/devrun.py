"""Unity DevRun backend: fast dev-data overlay, headless wfcheck, and gated PC Player launch.

Zero packaging, zero build_delivery, zero APK collision checks: compiled draft members are
diff-synced directly into ``work/dev-data/<draft_name>/<logical_path>`` and passed via
``--dev-data-dir`` / ``--pl-dev-data-dir``.
"""
from __future__ import annotations

import copy
import datetime as _dt
import importlib.util
import json
import os
import re
import secrets
import subprocess
import sys
import threading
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
from .drafts import DraftError

DEFAULT_DEV_DATA_ROOT = REPOSITORY / "work" / "dev-data"
DEFAULT_DEV_ROOT = REPOSITORY / "work" / "dev-root"
PLAYER_UPGRADE_HINT = "需要包含开发通道的 PC 客户端（c34 之后）"
DEFAULT_PRACTICE_QUEST = {"quest_category": 15, "quest_id": 1, "name": "练习木桩", "kind": "practice"}
DEFAULT_EQUIPMENTS = (1010001, 1060001, 1080001)

_SAFE_DRAFT_NAME = re.compile(r"^[A-Za-z0-9._-]+$")
_CACHE_MAX = 128
_JOBS_MAX = 64
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_GATE_MODULE_CACHE: dict[str, Any] = {}
_GATE_MODULE_LOCK = threading.Lock()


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


def _load_gate_module(gate_path: Path):
    key = str(gate_path.resolve())
    with _GATE_MODULE_LOCK:
        cached = _GATE_MODULE_CACHE.get(key)
        if cached is not None:
            return cached
        spec = importlib.util.spec_from_file_location("wf_studio_unity_gate_dyn", key)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"无法加载 unity_gate.py：{key}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _GATE_MODULE_CACHE[key] = module
        return module


class UnityGateAdapter:
    """Slot reservation adapter wrapping ws/unity_gate.py (or an isolated slot directory)."""

    def __init__(self, *, gate_path: Path | None = None, slot_dir: Path | None = None,
                 slots: int = 2, skip_resource_gate: bool = False):
        self.gate_path = gate_path
        self._slot_dir = slot_dir
        self._slots = max(1, int(slots))
        self.skip_resource_gate = skip_resource_gate

    def _module(self):
        if self._slot_dir is not None or self.gate_path is None or not self.gate_path.is_file():
            return None
        return _load_gate_module(self.gate_path)

    def _ws_dir(self, mod) -> Path:
        if self._slot_dir is not None:
            self._slot_dir.mkdir(parents=True, exist_ok=True)
            return self._slot_dir
        if mod is not None and hasattr(mod, "WS"):
            return Path(mod.WS)
        fallback = DEFAULT_DEV_ROOT / ".slots"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback

    def _slot_count(self, mod) -> int:
        if self._slot_dir is not None:
            return self._slots
        if mod is not None and hasattr(mod, "SLOTS"):
            return int(mod.SLOTS)
        return self._slots

    def _alive(self, pid: int, mod) -> bool:
        if mod is not None and hasattr(mod, "_alive"):
            return bool(mod._alive(pid))
        if pid <= 0:
            return False
        if os.name == "nt":
            try:
                import ctypes
                handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
                if not handle:
                    return False
                code = ctypes.c_ulong()
                ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                ctypes.windll.kernel32.CloseHandle(handle)
                return code.value == 259
            except Exception:
                return True
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False

    def reap(self) -> None:
        mod = self._module()
        if mod is not None and self._slot_dir is None and hasattr(mod, "_reap"):
            mod._reap()
            return
        ws = self._ws_dir(mod)
        for index in range(self._slot_count(mod)):
            slot = ws / f"gate-slot-{index}"
            try:
                parts = slot.read_text(encoding="utf-8", errors="ignore").split()
                owner = int(parts[0]) if parts else -1
            except FileNotFoundError:
                continue
            except Exception:
                try:
                    if time.time() - slot.stat().st_mtime > 60:
                        slot.unlink()
                except OSError:
                    pass
                continue
            if owner <= 0 or not self._alive(owner, mod):
                try:
                    slot.unlink()
                except OSError:
                    pass

    def inspect(self) -> dict[str, Any]:
        mod = self._module()
        self.reap()
        ws = self._ws_dir(mod)
        total = self._slot_count(mod)
        holders = []
        for index in range(total):
            slot = ws / f"gate-slot-{index}"
            if slot.exists():
                text = slot.read_text(encoding="utf-8", errors="ignore").strip()
                holders.append(text or f"slot-{index}")
        busy = len(holders)
        c33_priority = (ws / "gate-c33d-priority").exists()
        non_c33_busy = sum(1 for h in holders if len(h.split()) >= 2 and not h.split()[1].startswith("c33"))
        blocked_by_priority = c33_priority and non_c33_busy > 0
        available = (busy < total) and not blocked_by_priority
        return {
            "slots": total,
            "busy": busy,
            "holders": holders,
            "available": available,
            "priorityActive": c33_priority,
            "message": f"Unity/Player 已占 {busy}/{total}，等待中" if not available else f"空闲（{busy}/{total}）",
        }

    def try_acquire(self, label: str) -> Path | None:
        mod = self._module()
        self.reap()
        ws = self._ws_dir(mod)
        total = self._slot_count(mod)
        free = [i for i in range(total) if not (ws / f"gate-slot-{i}").exists()]
        if not free:
            return None
        if (ws / "gate-c33d-priority").exists() and not str(label).startswith("c33"):
            held = [
                (ws / f"gate-slot-{i}").read_text(encoding="utf-8", errors="ignore").split(" ", 2)[1:2]
                for i in range(total)
                if (ws / f"gate-slot-{i}").exists()
            ]
            if any(h and not h[0].startswith("c33") for h in held):
                return None
        for index in free:
            path = ws / f"gate-slot-{index}"
            try:
                fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                try:
                    os.write(fd, f"{os.getpid()} {label} (studio waiting)\n".encode("utf-8"))
                finally:
                    os.close(fd)
                return path
            except FileExistsError:
                continue
        return None

    def wait_resource_gate(self, label: str) -> None:
        if self.skip_resource_gate or os.environ.get("WF_NO_UNITY_GATE") == "1":
            return
        mod = self._module()
        if mod is None or self._slot_dir is not None:
            return
        gate_script = getattr(mod, "GATE", None)
        bash = getattr(mod, "BASH", None)
        if gate_script is not None and Path(gate_script).is_file() and bash:
            mod.wait(label, player=True)

    def bind_pid(self, slot_path: Path | None, pid: int, label: str) -> None:
        if slot_path is None:
            return
        try:
            slot_path.write_text(f"{pid} {label}\n", encoding="utf-8")
        except OSError:
            pass

    def release(self, slot_path: Path | None) -> None:
        if slot_path is None:
            return
        try:
            slot_path.unlink()
        except OSError:
            pass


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
    trial = None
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
        base_inputs=unity_base.snapshot(
            {name.split("/", 1)[1] for name in changeset["characterAuthoring"].get("baseInputs", {})}
        ),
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
    target_dir = (root_dir / (directory or draft.name)).resolve()
    if not target_dir.is_relative_to(root_dir):
        raise DraftError("开发数据目录越界")
    desired = draft.members

    target_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []
    unchanged: list[str] = []
    deleted: list[str] = []

    for rel, raw in sorted(desired.items()):
        dest = (target_dir / rel).resolve()
        if not dest.is_relative_to(target_dir):
            raise DraftError(f"逻辑路径越界：{rel}")
        if dest.is_file():
            try:
                if dest.read_bytes() == raw:
                    unchanged.append(rel)
                    continue
            except OSError:
                pass
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        written.append(rel)

    # Remove stale files no longer produced by the draft, then prune empty directories.
    for dirpath, _, filenames in os.walk(target_dir, topdown=False):
        current = Path(dirpath)
        for name in filenames:
            file_path = current / name
            rel = file_path.relative_to(target_dir).as_posix()
            if rel not in desired:
                try:
                    file_path.unlink()
                    deleted.append(rel)
                except OSError:
                    pass
        if current != target_dir:
            try:
                if not any(current.iterdir()):
                    current.rmdir()
            except OSError:
                pass

    return MaterializedDraft(
        kind=draft.kind,
        subject_id=draft.subject_id,
        draft_name=draft.name,
        dev_data_dir=target_dir,
        draft_hash=draft.draft_hash,
        files=sorted(desired.keys()),
        written=written,
        unchanged=unchanged,
        deleted=deleted,
        revision=draft.revision,
    )


def _parse_json_stdout(stdout: str, stderr: str, rc: int, tool: str) -> dict[str, Any]:
    text = (stdout or "").strip()
    if text:
        idx = text.find("{")
        if idx >= 0:
            try:
                parsed = json.loads(text[idx:])
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError:
                pass
    detail = (stderr or stdout or f"退出码 {rc}").strip()
    if len(detail) > 600:
        detail = detail[-600:]
    raise DraftError(f"{tool} 执行失败（rc={rc}）：{detail}")


def _player_command(player_exe: Path, dev_data_dir: Path, spec_path: Path, dev_root: Path) -> list[str]:
    suffix = player_exe.suffix.lower()
    base = [sys.executable, "-B", str(player_exe)] if suffix == ".py" else [str(player_exe)]
    return [
        *base,
        "--pl-dev-data-dir", str(dev_data_dir),
        "--pl-dev-battle", str(spec_path),
        "--pl-test-root", str(dev_root),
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
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    proc: subprocess.Popen | None = field(default=None, repr=False)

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
                 poll_interval: float = 1.5):
        self.app = app
        self._config_loader = config_loader
        self._gate_factory = gate_factory
        self._poll_interval = max(0.05, float(poll_interval))
        self._lock = threading.Lock()
        self._draft_locks: dict[str, threading.Lock] = {}
        self._cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._last_simulate: dict[str, dict[str, Any]] = {}
        self._jobs: OrderedDict[str, BattleJob] = OrderedDict()
        self._active_procs: dict[str, subprocess.Popen] = {}
        self._cancelled_requests: set[str] = set()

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
                "configKey": "devrun.player_exe",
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

    def _candidate(self, config, kind, subject_id, revision, draft_hash):
        draft = compile_dev_draft(self.app, kind, subject_id, config=config)
        draft.require_binding(revision, draft_hash)
        return draft

    def _tool_identity(self, config, wfcheck):
        return [*self._wfcheck_global_args(config), str(wfcheck), sha256(wfcheck.read_bytes())]

    def validate(self, kind: str, subject_id: str, *, all_tables: bool = False,
                 tables: list[str] | None = None, no_l2: bool = False, no_l3: bool = False,
                 force: bool = False, revision: int | None = None,
                 draft_hash: str | None = None) -> dict[str, Any]:
        cfg = self.config()
        wfcheck = self._require_wfcheck(cfg)
        draft = self._candidate(cfg, kind, subject_id, revision, draft_hash)
        with self._draft_lock(draft.name):
            require_current_base(draft, cfg, server_dir=getattr(self.app, "server_dir", None))
            if draft.trial is not None:
                from .devrun_character_baseline import frozen_root

                mat = _write_dev_data(draft, frozen_root(cfg, draft.draft_hash), directory="d")
            else:
                mat = _write_dev_data(draft, cfg.dev_data_root / draft.draft_hash)
            clean_tables = sorted({str(t).strip() for t in (tables or []) if str(t).strip()})
            cache_key = _canonical_json({
                "op": "validate",
                "draft": mat.draft_name,
                "hash": mat.draft_hash,
                "allTables": bool(all_tables),
                "tables": clean_tables,
                "noL2": bool(no_l2),
                "noL3": bool(no_l3),
                "wfcheck": self._tool_identity(cfg, wfcheck),
            })
            hit = None if force else self._cache_get(cache_key)
            if hit is not None:
                hit["cached"] = True
                return hit

            cmd = [
                sys.executable, "-B", str(wfcheck),
                *self._wfcheck_global_args(cfg),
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

            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=300,
                creationflags=_CREATE_NO_WINDOW,
            )
            require_current_base(draft, cfg, server_dir=getattr(self.app, "server_dir", None))
            payload = _parse_json_stdout(proc.stdout, proc.stderr, proc.returncode, "wfcheck validate")
            if "issues" not in payload:
                raise DraftError(payload.get("message") or payload.get("error") or "wfcheck 未返回校验报告")
            payload.update(draft.binding(), cached=False)
            payload["draftName"] = mat.draft_name
            payload["devDataDir"] = str(mat.dev_data_dir)
            payload["files"] = mat.files
            self._cache_put(cache_key, payload)
            return payload

    def _validate_spec(self, spec: Any) -> dict[str, Any]:
        if not isinstance(spec, dict):
            raise DraftError("spec 必须是 JSON 对象")
        cleaned = copy.deepcopy(spec)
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

        require_trial_entry(draft, clean_spec)
        if draft.trial is not None:
            if baseline_quest is not None:
                raise DraftError("正式角色请用冻结修订或指定母本作为基线")
            return self._simulate_character(cfg, wfcheck, draft, clean_spec, seed_count,
                                            clean_seed_list, baseline_dir, baseline_hash,
                                            baseline_character, request_id)
        if baseline_hash or baseline_character:
            raise DraftError("冻结修订和指定母本对照仅用于正式新角色")
        baseline = resolve_baseline(cfg, clean_spec, baseline_dir, baseline_quest)

        with self._draft_lock(draft.name):
            require_current_base(draft, cfg, server_dir=getattr(self.app, "server_dir", None))
            require_baseline_current(cfg, baseline)
            mat = _write_dev_data(draft, cfg.dev_data_root / draft.draft_hash)
            cache_key = _canonical_json({
                "op": "simulate",
                "hash": mat.draft_hash,
                "spec": clean_spec,
                "seeds": seed_count,
                "seedList": clean_seed_list,
                "baseline": baseline.cache_identity(),
                "wfcheck": self._tool_identity(cfg, wfcheck),
            })
            hit = self._cache_get(cache_key)
            if hit is not None:
                hit["cached"] = True
                self._record_last_simulate(mat.draft_name, clean_spec, hit)
                return hit

            specs_dir = cfg.dev_root / "specs"
            specs_dir.mkdir(parents=True, exist_ok=True)
            params_hash = sha256(cache_key.encode("utf-8"))
            spec_path = specs_dir / f"{params_hash}.json"
            spec_path.write_text(_canonical_json(clean_spec) + "\n", encoding="utf-8")

            cmd = [
                sys.executable, "-B", str(wfcheck),
                *self._wfcheck_global_args(cfg),
                "simulate",
                "--spec", str(spec_path),
                "--seeds", str(seed_count),
                "--dev-data-dir", str(mat.dev_data_dir),
            ]
            if clean_seed_list:
                cmd += ["--seed-list", ",".join(clean_seed_list)]
            if baseline.directory is not None:
                cmd += ["--baseline-dir", baseline.directory]
            payload = self._simulate_process(cmd, request_id)
            if baseline.reference is not None and payload.get("runs"):
                ref_path = specs_dir / f"{params_hash}-reference.json"
                ref_path.write_text(_canonical_json({**clean_spec, **baseline.reference}) + "\n", encoding="utf-8")
                ref_cmd = cmd.copy()
                ref_cmd[ref_cmd.index("--spec") + 1] = str(ref_path)
                index = ref_cmd.index("--dev-data-dir")
                del ref_cmd[index:index + 2]
                reference = self._simulate_process(ref_cmd, request_id)
                compare_reference(payload, reference)

            require_current_base(draft, cfg, server_dir=getattr(self.app, "server_dir", None))
            require_baseline_current(cfg, baseline)
            annotate_baseline(payload, baseline)
            if "runs" not in payload:
                raise DraftError(payload.get("message") or payload.get("error") or "wfcheck 未返回预演报告")
            payload.update(draft.binding(), cached=False, draftName=mat.draft_name,
                           devDataDir=str(mat.dev_data_dir), files=mat.files, spec=clean_spec)
            if payload.get("ok"):
                self._cache_put(cache_key, payload)
                self._record_last_simulate(mat.draft_name, clean_spec, payload)
            return payload

    def _simulate_character(self, cfg, wfcheck, draft, spec, seeds, seed_list,
                            baseline_dir, baseline_hash, baseline_character, request_id):
        from .devrun_character import baseline_spec
        from .devrun_character_baseline import compare_runs, formal_baseline, frozen_root

        with self._draft_lock(draft.name):
            require_current_base(draft, cfg, server_dir=getattr(self.app, "server_dir", None))
            baseline = formal_baseline(self.app, cfg, draft, spec, baseline_dir,
                                       baseline_hash, baseline_character)
            root = frozen_root(cfg, draft.draft_hash)
            manifest = root / "candidate.json"
            if manifest.exists() and manifest.read_text(encoding="utf-8").strip() != _canonical_json(draft.manifest()):
                raise DraftError("冻结目录的候选哈希不一致")
            cache_key = _canonical_json({
                "op": "simulate", "hash": draft.draft_hash, "spec": spec, "seeds": seeds,
                "seedList": seed_list, "baseline": baseline.label,
                "wfcheck": self._tool_identity(cfg, wfcheck),
            })
            hit = self._cache_get(cache_key)
            if hit is not None:
                hit["cached"] = True
                self._record_last_simulate(draft.name, spec, hit)
                return hit
            mat = _write_dev_data(draft, root, directory="d")
            specs = cfg.dev_root / "specs"
            specs.mkdir(parents=True, exist_ok=True)
            stem = sha256(cache_key.encode("utf-8"))

            def run(suffix, run_spec, data_dir):
                path = specs / f"{stem}{suffix}.json"
                path.write_text(_canonical_json(run_spec) + "\n", encoding="utf-8")
                cmd = [sys.executable, "-B", str(wfcheck), *self._wfcheck_global_args(cfg),
                       "simulate", "--spec", str(path), "--seeds", str(seeds)]
                if data_dir is not None:
                    cmd += ["--dev-data-dir", str(data_dir)]
                if seed_list:
                    cmd += ["--seed-list", ",".join(seed_list)]
                return self._simulate_process(cmd, request_id)

            payload = run("", spec, mat.dev_data_dir)
            if baseline.character is not None:
                before = run("-baseline", baseline_spec(spec, draft.trial["character"], baseline.character),
                             baseline.data_dir)
                compare_runs(payload, before)
            require_current_base(draft, cfg, server_dir=getattr(self.app, "server_dir", None))
            if not manifest.exists() and payload.get("runs") and all(
                    not result.get("exception") for result in payload["runs"]):
                temporary = manifest.with_suffix(f".{secrets.token_hex(4)}.tmp")
                try:
                    temporary.write_text(_canonical_json(draft.manifest()) + "\n", encoding="utf-8")
                    temporary.replace(manifest)
                finally:
                    temporary.unlink(missing_ok=True)
            payload.update(draft.binding(), cached=False, draftName=mat.draft_name,
                           devDataDir=str(mat.dev_data_dir), files=mat.files, spec=spec,
                           baseline=baseline.label)
            if payload.get("ok"):
                self._cache_put(cache_key, payload)
                self._record_last_simulate(draft.name, spec, payload)
            return payload

    def _simulate_process(self, cmd, request_id):
        if request_id and request_id in self._cancelled_requests:
            self._cancelled_requests.discard(request_id)
            raise DraftError("预演已取消")

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_CREATE_NO_WINDOW,
        )
        if request_id:
            with self._lock:
                self._active_procs[request_id] = proc
        try:
            stdout, stderr = proc.communicate(timeout=600)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise DraftError("wfcheck simulate 执行超时") from None
        finally:
            if request_id:
                with self._lock:
                    self._active_procs.pop(request_id, None)
                    cancelled = request_id in self._cancelled_requests
                    self._cancelled_requests.discard(request_id)
            else:
                cancelled = False

        if cancelled:
            raise DraftError("预演已取消")

        return _parse_json_stdout(stdout, stderr, proc.returncode, "wfcheck simulate")

    def _record_last_simulate(self, draft_name: str, spec: dict[str, Any], payload: dict[str, Any]) -> None:
        summary = payload.get("summary") or {}
        entry = {
            "draftName": draft_name,
            "revision": payload["revision"],
            "draftHash": payload["draftHash"],
            "questCategory": payload.get("questCategory", spec.get("quest_category")),
            "questId": payload.get("questId", spec.get("quest_id")),
            "clearRate": summary.get("clearRate"),
            "clearCount": summary.get("clearCount"),
            "seeds": summary.get("seeds"),
            "updatedAt": _now_iso(),
        }
        with self._lock:
            self._last_simulate[draft_name] = entry

    def last_simulate(self, kind: str, subject_id: str) -> dict[str, Any] | None:
        try:
            draft = compile_dev_draft(self.app, kind, subject_id, config=self.config())
        except DraftError:
            return None
        with self._lock:
            hit = self._last_simulate.get(draft.name)
            return copy.deepcopy(hit) if hit and hit["draftHash"] == draft.draft_hash else None

    def start_battle(self, kind: str, subject_id: str, *, spec: dict[str, Any],
                     revision: int | None = None, draft_hash: str | None = None) -> dict[str, Any]:
        cfg = self.config()
        clean_spec = self._validate_spec(spec)
        draft = self._candidate(cfg, kind, subject_id, revision, draft_hash)
        from .stage_devrun import require_trial_entry

        require_trial_entry(draft, clean_spec)
        if draft.trial is not None:
            from .devrun_character import require_character

            require_character(clean_spec, draft.subject_id)
        player_exe = self._require_player(cfg)
        require_current_base(draft, cfg, server_dir=getattr(self.app, "server_dir", None))

        job_id = "job-" + secrets.token_hex(6)
        job_dir = (cfg.dev_root / "jobs" / job_id).resolve()
        job_dir.mkdir(parents=True, exist_ok=False)
        mat = (_write_dev_data(draft, job_dir, directory="d") if draft.trial is not None
               else _write_dev_data(draft, job_dir / "data"))
        (job_dir / "candidate.json").write_text(_canonical_json(draft.manifest()) + "\n", encoding="utf-8")
        spec_path = job_dir / "spec.json"
        result_path = job_dir / "result.json"
        clean_spec["result_path"] = str(result_path)
        spec_path.write_text(_canonical_json(clean_spec) + "\n", encoding="utf-8")

        gate = self._gate(cfg)
        job = BattleJob(
            id=job_id,
            kind=kind,
            subject_id=draft.subject_id,
            draft_name=draft.name,
            dev_data_dir=mat.dev_data_dir,
            spec_path=spec_path,
            result_path=result_path,
            dev_root=cfg.dev_root.resolve(),
            player_exe=player_exe,
            binding=draft.binding(),
            spec_sha256=sha256(spec_path.read_bytes()),
            status="queued",
            gate=gate.inspect(),
        )
        with self._lock:
            self._jobs[job_id] = job
            self._jobs.move_to_end(job_id)
            while len(self._jobs) > _JOBS_MAX:
                self._jobs.popitem(last=False)

        worker = threading.Thread(
            target=self._run_battle_job,
            args=(job, gate, cfg, draft),
            name=f"devrun-battle-{job_id}",
            daemon=True,
        )
        worker.start()
        return job.snapshot()

    def _run_battle_job(self, job: BattleJob, gate: UnityGateAdapter, config: DevRunConfig,
                        draft: CompiledDevDraft) -> None:
        label = f"studio-devrun-{job.id}"
        slot_path: Path | None = None
        try:
            while not job.cancel_event.is_set():
                slot_path = gate.try_acquire(label)
                if slot_path is not None:
                    break
                job.gate = gate.inspect()
                job.cancel_event.wait(self._poll_interval)

            if job.cancel_event.is_set():
                job.status = "cancelled"
                job.finished_at = _now_iso()
                return

            gate.wait_resource_gate(label)
            if job.cancel_event.is_set():
                job.status = "cancelled"
                job.finished_at = _now_iso()
                return

            job.status = "starting"
            job.started_at = _now_iso()
            job.gate = gate.inspect()

            require_current_base(draft, config, server_dir=getattr(self.app, "server_dir", None))
            actual = {path.relative_to(job.dev_data_dir).as_posix(): sha256(path.read_bytes())
                      for path in job.dev_data_dir.rglob("*") if path.is_file()}
            if (actual != draft.manifest()["members"]
                    or sha256(job.spec_path.read_bytes()) != job.spec_sha256):
                raise DraftError("排队试战的候选数据或战斗规格已变化")
            cmd = _player_command(job.player_exe, job.dev_data_dir, job.spec_path, job.dev_root)
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_CREATE_NO_WINDOW if job.player_exe.suffix.lower() == ".py" else 0,
            )
            job.proc = proc
            gate.bind_pid(slot_path, proc.pid, label)
            job.status = "running"

            while proc.poll() is None:
                if job.cancel_event.is_set():
                    try:
                        proc.terminate()
                        proc.wait(timeout=5)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    job.status = "cancelled"
                    job.finished_at = _now_iso()
                    return
                time.sleep(0.1)

            stdout, stderr = proc.communicate()
            job.exit_code = proc.returncode
            job.finished_at = _now_iso()

            if job.result_path.is_file():
                try:
                    parsed = json.loads(job.result_path.read_text(encoding="utf-8-sig"))
                except (OSError, json.JSONDecodeError) as exc:
                    job.status = "failed"
                    job.error = f"结果文件解析失败：{exc}"
                    return
                job.result = parsed
                exc_text = parsed.get("exception")
                if parsed.get("outcome") == "exception" or exc_text:
                    job.status = "failed"
                    job.exception = str(exc_text or "试战异常")
                    job.error = job.exception.splitlines()[0]
                else:
                    job.status = "completed"
            else:
                detail = (stderr or stdout or "").strip()
                if len(detail) > 400:
                    detail = detail[-400:]
                job.status = "failed"
                job.error = f"试战已结束（退出码 {proc.returncode}），但未生成结果文件" + (f"：{detail}" if detail else "")
        except Exception as exc:  # noqa: BLE001
            job.status = "failed"
            job.error = f"{type(exc).__name__}: {exc}"
            job.finished_at = _now_iso()
        finally:
            job.proc = None
            gate.release(slot_path)
            job.gate = gate.inspect()

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
        return job.snapshot() if job is not None else None

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self._jobs.get(job_id)
            proc = self._active_procs.get(job_id)
            if proc is not None:
                self._cancelled_requests.add(job_id)
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
            return {"ok": True, "id": job_id, "status": "cancelled"}
        if job is not None:
            job.cancel_event.set()
            if job.proc is not None:
                try:
                    job.proc.terminate()
                except Exception:
                    pass
            return {"ok": True, "id": job_id, "status": "cancelling"}
        return {"ok": False, "id": job_id, "status": "not_found"}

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
            **({"draftHash": draft.draft_hash, "revision": draft.revision} if draft is not None else {}),
            "element": wanted_el,
            "defaultQuest": dict(DEFAULT_PRACTICE_QUEST),
            "defaultParty": default_party,
            "soloParty": solo_party,
        }
