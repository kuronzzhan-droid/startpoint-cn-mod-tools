"""Studio-side client for the shared PC launcher. The launcher owns all admission."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

from .devrun_launcher import load_gate
from .devrun_process import Cancelled, ProcessTree


class UnityGateAdapter:
    def __init__(self, gate_path: Path | None, *, startup_timeout=900):
        self.gate_path = gate_path
        self.startup_timeout = startup_timeout

    @property
    def configured(self) -> bool:
        path = self.gate_path
        return bool(path and path.name == "unity_gate.py" and path.is_file()
                    and (path.parent / "resource-gate.sh").is_file()
                    and (path.parent / "tools" / "pc_test_launch.py").is_file())

    def inspect(self, counts=None):
        try:
            if not self.configured:
                raise ValueError("未找到项目的 Unity 统一启动入口")
            gate = load_gate(self.gate_path)
            required = ("_cap", "_gpu_slot", "_acquire", "_real_count", "wait", "wait_175", "no_focus_kwargs")
            if gate.WS != self.gate_path.resolve().parent or any(
                    not callable(getattr(gate, method, None)) for method in required):
                raise ValueError("共享 Unity 闸接口不可用")
        except Exception as exc:
            return {"slots": None, "busy": None, "holders": [], "available": False, "configured": False,
                    "message": str(exc)}
        holders = []
        for index in range(gate.SLOTS):
            path = gate.WS / f"gate-slot-{index}"
            try:
                holders.append(path.read_text(encoding="utf-8", errors="replace").strip())
            except FileNotFoundError:
                continue
        slots = gate._cap()
        busy = sum(gate._gpu_slot(gate.WS / f"gate-slot-{index}") for index in range(gate.SLOTS))
        if counts is not None:
            slots = counts.get("slots", slots)
            busy = max(busy, counts.get("busy", 0))
        return {"slots": slots, "busy": busy, "holders": holders, "available": busy < slots,
                "configured": True, "priorityActive": (gate.WS / "gate-c33d-priority").exists(),
                "message": (f"Unity/Player 已占 {busy}/{slots}，等待中" if busy >= slots
                            else "等待 Unity 统一闸放行")}

    def run(self, command, job_dir, cancel, verify, progress, *, poll_interval, battle_timeout):
        if not self.configured:
            raise RuntimeError("未找到项目的 Unity 统一启动入口")
        if cancel.is_set():
            raise Cancelled()
        state_path = job_dir / "launcher-status.json"
        env = dict(os.environ, PYTHONUTF8="1")
        for name in ("WF_NO_UNITY_GATE", "WF_GATE_SLOT_HELD", "WF_GATE_TICKET_TS"):
            env.pop(name, None)
        cmd = [sys.executable, "-B", str(Path(__file__).with_name("devrun_launcher.py")),
               str(self.gate_path), str(state_path), *command]
        with (job_dir / "launcher.log").open("w+b") as log:
            last_state = {}
            startup = running = None
            approved = False
            try:
                with ProcessTree(cmd, control_pipe=True, stdout=log, stderr=subprocess.STDOUT, env=env) as tree:
                    while tree.proc.poll() is None:
                        if cancel.is_set():
                            raise Cancelled()
                        now = time.monotonic()
                        state = _read_state(state_path)
                        if state and state != last_state:
                            last_state = state
                            stage = state["stage"]
                            if state.get("acquired") and startup is None:
                                startup = now
                            if stage == "running" and running is None:
                                running = now
                            progress(stage, self.inspect(state))
                            if stage == "starting" and not approved:
                                verify()
                                if cancel.is_set():
                                    raise Cancelled()
                                tree.proc.stdin.write(b"g")
                                tree.proc.stdin.flush()
                                approved = True
                        if running is not None and now - running >= battle_timeout:
                            raise subprocess.TimeoutExpired("Player", battle_timeout)
                        if running is None and startup is not None and now - startup >= self.startup_timeout:
                            raise subprocess.TimeoutExpired("unity_gate", self.startup_timeout)
                        cancel.wait(poll_interval)
                    code = tree.proc.returncode
            finally:
                self._release_launcher((_read_state(state_path) or last_state).get("launcherPid"))
            log.seek(max(0, log.seek(0, os.SEEK_END) - 4096))
            detail = log.read().decode("utf-8", errors="replace").strip()
            return code, detail

    def _release_launcher(self, launcher_pid):
        if launcher_pid is None:
            return
        gate = load_gate(self.gate_path)
        owner = [str(launcher_pid).encode(), b"pc_test_launch"]
        for slot in gate.WS.glob("gate-slot-*"):
            try:
                record = slot.read_bytes()
                if record.split(maxsplit=2)[:2] == owner and slot.read_bytes() == record:
                    slot.unlink()
            except FileNotFoundError:
                pass
        for ticket in gate.QUEUE.glob(f"*-{launcher_pid}"):
            ticket.unlink(missing_ok=True)


def _read_state(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, PermissionError):
        # A concurrent atomic replacement can briefly deny reads on Windows.
        return {}
