"""Adapt the workspace's shared Unity gate to a cancellable Studio job."""
from __future__ import annotations

import builtins
from contextlib import contextmanager
import importlib.util
import os
import subprocess
from pathlib import Path
import time
from types import SimpleNamespace

from .devrun_process import Cancelled, ProcessTree


class UnityGateAdapter:
    def __init__(self, gate_path: Path | None, *, startup_timeout=900):
        self.path = gate_path
        self.startup_timeout = startup_timeout

    def _module(self, cancel=None, startup_remaining=None):
        path = self.path
        if path is None or path.name != "unity_gate.py" or not path.is_file():
            raise RuntimeError("请配置共享 ws/unity_gate.py（devrun.unity_gate）")
        spec = importlib.util.spec_from_file_location("wf_studio_shared_gate", path)
        module = importlib.util.module_from_spec(spec)
        if cancel is not None:
            def sleep(seconds):
                if cancel.wait(min(seconds, startup_remaining())):
                    raise Cancelled()
                startup_remaining()

            def gate_import(name, *args, **kwargs):
                if name == "time":
                    return SimpleNamespace(sleep=sleep, time=time.time, time_ns=time.time_ns)
                return builtins.__import__(name, *args, **kwargs)

            # Adapt blocking waits on this module instance only.
            module.__builtins__ = dict(vars(builtins), __import__=gate_import)
        exec(compile(path.read_bytes(), str(path), "exec"), module.__dict__)
        required = ("_acquire", "_cap", "_gpu_slot", "wait", "wait_175", "no_focus_kwargs")
        if (any(not callable(getattr(module, name, None)) for name in required)
                or getattr(module, "WS", None) != path.resolve().parent
                or not getattr(module, "BASH", None)
                or not os.path.isfile(module.BASH)
                or getattr(module, "GATE", None) != module.WS / "resource-gate.sh"
                or not module.GATE.is_file()):
            raise RuntimeError("共享 Unity 闸不可用，请检查 unity_gate.py、resource-gate.sh 和 Git Bash")
        if cancel is not None:
            module._Orig = lambda command, **kwargs: _GateCommand(command, cancel, startup_remaining, **kwargs)
        return module

    def inspect(self):
        try:
            module = self._module()
            slots = module._cap()
            busy = sum(module._gpu_slot(module.WS / f"gate-slot-{i}") for i in range(module.SLOTS))
            return {"available": True, "slots": slots, "busy": busy, "message": (
                f"Unity/Player 已占 {busy}/{slots}，等待中" if busy >= slots else "等待共享 Unity 闸")}
        except Exception as exc:
            return {"available": False, "slots": 0, "busy": 0, "message": str(exc)}

    @contextmanager
    def player_slot(self, label, cancel, on_acquired):
        deadline = None

        def startup_remaining():
            if deadline is None:
                return float("inf")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired("unity_gate", self.startup_timeout)
            return remaining

        gate = self._module(cancel, startup_remaining)
        if cancel.is_set():
            raise Cancelled()
        gate.wait_175()
        _, slot = gate._acquire(label)
        deadline = time.monotonic() + self.startup_timeout
        owner = slot.read_bytes()
        if owner.split(maxsplit=2)[:2] != [str(os.getpid()).encode(), label.encode()]:
            raise RuntimeError("共享 Unity 闸未登记本任务的槽所有权")
        try:
            on_acquired()
            gate.wait(label, player=True)
            gate.wait_175()
            startup_remaining()
            if cancel.is_set():
                raise Cancelled()
            yield gate.no_focus_kwargs()
        finally:
            # Retain the live launcher as the owner until the Player tree exits.
            # The shared reaper cannot recycle this slot between wait and release.
            try:
                if slot.read_bytes() == owner:
                    slot.unlink()
            except FileNotFoundError:
                pass


class _GateCommand:
    def __init__(self, command, cancel, startup_remaining, **options):
        self.command = command
        self.cancel = cancel
        self.startup_remaining = startup_remaining
        options.pop("creationflags", None)
        self.options = options

    def _run(self, timeout):
        if self.cancel.is_set():
            raise Cancelled()
        timeout = min(timeout, self.startup_remaining())
        with ProcessTree(self.command, **self.options) as tree:
            stdout, stderr = tree.communicate(self.cancel, timeout)
            return tree.proc.returncode, stdout, stderr

    def wait(self):
        return self._run(900)[0]

    def communicate(self, timeout):
        return self._run(timeout)[1:]
