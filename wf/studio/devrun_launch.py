"""Studio-side client for the shared PC launcher. The launcher owns all admission."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

from .devrun_launcher import load_gate


class UnityGateAdapter:
    def __init__(self, *, gate_path: Path | None):
        self.gate_path = gate_path

    @property
    def configured(self) -> bool:
        path = self.gate_path
        return bool(path and path.name == "unity_gate.py" and path.is_file()
                    and (path.parent / "resource-gate.sh").is_file()
                    and (path.parent / "tools" / "pc_test_launch.py").is_file())

    def inspect(self, counts=None):
        if not self.configured:
            return {"slots": None, "busy": None, "holders": [], "available": False,
                    "message": "未找到项目的 Unity 统一启动入口"}
        gate = load_gate(self.gate_path)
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
                "priorityActive": (gate.WS / "gate-c33d-priority").exists(),
                "message": (f"Unity/Player 已占 {busy}/{slots}，等待中" if busy >= slots
                            else "等待 Unity 统一闸放行")}

    def run(self, command, job_dir, cancel, verify, progress, *, poll_interval):
        if not self.configured:
            raise RuntimeError("未找到项目的 Unity 统一启动入口")
        if cancel.is_set():
            return None, ""
        state_path = job_dir / "launcher-status.json"
        env = dict(os.environ, PYTHONUTF8="1")
        for name in ("WF_NO_UNITY_GATE", "WF_GATE_SLOT_HELD", "WF_GATE_TICKET_TS"):
            env.pop(name, None)
        with (job_dir / "launcher.log").open("w+b") as log:
            proc = subprocess.Popen(
                [sys.executable, "-B", str(Path(__file__).with_name("devrun_launcher.py")),
                 str(self.gate_path), str(state_path), *command],
                stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, env=env, bufsize=0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            last_state = {}
            try:
                while not cancel.is_set() and proc.poll() is None:
                    state = _read_state(state_path)
                    if state and state != last_state:
                        progress(state["stage"], self.inspect(state))
                        last_state = state
                        if state["stage"] == "starting":
                            verify()
                            if not cancel.is_set():
                                proc.stdin.write(b"g")
                    cancel.wait(poll_interval)
            finally:
                proc.stdin.close()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                self._reap_launcher(proc.pid, _read_state(state_path).get("pid"))
            log.seek(max(0, log.seek(0, os.SEEK_END) - 4096))
            return proc.returncode, log.read().decode("utf-8", errors="replace").strip()

    def _reap_launcher(self, launcher_pid, player_pid):
        gate = load_gate(self.gate_path)
        # On Windows the job closes when the launcher exits. Give its Player time to exit
        # before the shared reaper inspects the PID. A live Player remains counted by the gate.
        deadline = time.monotonic() + 5
        while player_pid is not None and gate._alive(player_pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        gate._reap()
        # The shared gate normally removes its ticket in _acquire's finally. If the
        # launcher was cancelled mid-wait, only remove the dead launcher's own ticket.
        for ticket in gate.QUEUE.glob(f"*-{launcher_pid}"):
            ticket.unlink(missing_ok=True)


def _read_state(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, PermissionError):
        # A concurrent atomic replacement can briefly deny reads on Windows.
        return {}
