"""Studio-owned wfcheck build cache and result input fingerprint."""
from __future__ import annotations

import ast
from functools import partial
from contextlib import contextmanager
import hashlib
import importlib.util
import os
from pathlib import Path
import runpy
import subprocess
from types import SimpleNamespace
import sys
import time

from .devrun_overlay import atomic_write
from .devrun_process import Cancelled, NO_WINDOW
from wf.paths import REPOSITORY

CACHE_ROOT = REPOSITORY / "work" / "devrun-wfcheck"


def _driver_default_repo(tool: Path) -> Path | None:
    for node in ast.parse(tool.read_bytes()).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "DEFAULT_REPO" for target in node.targets
        ):
            value = node.value
            if isinstance(value, ast.Call) and value.args and isinstance(value.args[0], ast.Constant):
                return Path(value.args[0].value).resolve()
    return None


def inputs_fingerprint(cfg, tool: Path, baseline: str = "default") -> str:
    from .devrun_base import _default_store

    repo = cfg.repo or _driver_default_repo(tool)
    tree = cfg.unity_tree or (repo / "UnityProject-ws0" if repo else None)
    store = cfg.store_dir or (_default_store(repo) if repo else None)
    roots = [tool, tool.parent / "src", store]
    if tree:
        assets = tree / "Assets"
        spike = assets / "Spike"
        roots += [assets / "StreamingAssets", spike / "WfPhysics", spike / "FullFlow/AssetSys",
                  spike / "FullFlow/UiAssemblies/WfFullFlowCore"]
    if repo:
        roots += [repo / "harness-cs/AutoBattle/Generated", repo / "harness-cs/BattleHeadless/data"]
    if baseline and baseline != "default":
        roots.append(Path(baseline).resolve())

    digest = hashlib.sha256()
    digest.update(repr((repo, tree, store, os.environ.get("WF_NETSTANDARD_REF"))).encode())
    def visit(path, info):
        digest.update(os.fsencode(path) + b"\\0")
        digest.update(repr((info.st_mtime_ns, info.st_ctime_ns, info.st_size, info.st_ino)).encode())

    def scan(directory):
        with os.scandir(directory) as iterator:
            entries = sorted(iterator, key=lambda entry: entry.name)
        for entry in entries:
            info = entry.stat()
            if entry.is_dir() and not entry.is_symlink() and not getattr(info, "st_file_attributes", 0) & 0x400:
                # Windows can flush a directory timestamp on its first enumeration.
                # Child names and file metadata determine which inputs changed.
                scan(entry.path)
            else:
                visit(entry.path, info)

    for root in (path for path in roots if path is not None):
        resolved = root.resolve()
        digest.update(os.fsencode(resolved) + b"\\0")
        if resolved.is_dir():
            scan(resolved)
        elif resolved.is_file():
            visit(resolved, resolved.stat())
            if resolved == tool.resolve():
                digest.update(hashlib.sha256(resolved.read_bytes()).digest())
        else:
            digest.update(b"missing\\0")
    return digest.hexdigest()


def _cache_path(root: Path, tool: Path) -> Path:
    return root / hashlib.sha256(os.fsencode(tool.resolve())).hexdigest()[:20]


@contextmanager
def exclusive_cache(root: Path, tool: Path, *, cancel, timeout):
    # The caller holds this lock until all compiler/runner descendants have exited.
    cache = _cache_path(root, tool)
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / ".lock"
    deadline = time.monotonic() + timeout
    with path.open("a+b") as fp:
        while True:
            if cancel.is_set():
                raise Cancelled()
            if time.monotonic() >= deadline:
                raise subprocess.TimeoutExpired(str(tool), timeout)
            try:
                if os.name == "nt":
                    import msvcrt
                    fp.seek(0)
                    msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if exc.errno not in (11, 13, 36):
                    raise
                cancel.wait(0.1)
        yield  # Closing the OS handle releases the lock, including on process exit.


class _CachePath(type(Path())):
    def write_text(self, data, encoding=None, errors=None, newline=None):
        if self.name != "cache-manifest.json":
            return super().write_text(data, encoding=encoding, errors=errors, newline=newline)
        atomic_write(self, data.encode(encoding or "utf-8", errors or "strict"))
        return len(data)


def run_driver(tool: Path, cache_root: Path, args: list[str]) -> int:
    # Existing P3 driver exposes main() and OBJ_DIR. Standalone/fixture commands
    # keep their CLI contract, including argv, return code and stdout.
    sys.path.insert(0, str(tool.resolve().parent))
    if _driver_default_repo(tool) is None:
        sys.argv = [str(tool), *args]
        runpy.run_path(str(tool), run_name="__main__")
        return 0

    spec = importlib.util.spec_from_file_location("wfcheck_driver", tool)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cache = _cache_path(cache_root, tool)
    cache.mkdir(parents=True, exist_ok=True)
    module.OBJ_DIR = _CachePath(cache)
    module.subprocess = SimpleNamespace(run=partial(
        subprocess.run, creationflags=NO_WINDOW | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)))
    marker = cache / ".in-progress"
    if marker.exists():
        (cache / "cache-manifest.json").unlink(missing_ok=True)
    marker.touch()
    try:
        result = module.main(args)
    except Exception:
        # A failed compiler may already have replaced a DLL.
        (cache / "cache-manifest.json").unlink(missing_ok=True)
        raise
    marker.unlink()
    return result


if __name__ == "__main__":
    tool, cache, *args = sys.argv[1:]
    raise SystemExit(run_driver(Path(tool), Path(cache), args))
