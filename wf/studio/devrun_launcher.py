"""Private subprocess bridge to the project's PC test launcher."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import threading
import time
import traceback
from types import ModuleType


def load_gate(path):
    module = ModuleType("unity_gate")
    module.__file__ = str(path)
    exec(compile(path.read_bytes(), str(path), "exec"), module.__dict__)
    return module


def launch(gate_path, state_path, args):
    approved = threading.Event()

    def read_control():
        if os.read(sys.stdin.fileno(), 1) == b"g":
            approved.set()
            os.read(sys.stdin.fileno(), 1)
        # Also covers Studio exiting while this process is blocked in the shared gate.
        os._exit(125)

    threading.Thread(target=read_control, daemon=True).start()
    launcher = gate_path.parent / "tools" / "pc_test_launch.py"
    sys.argv = [str(launcher), *args]
    gate = sys.modules["unity_gate"] = load_gate(gate_path)
    original_popen, original_count = gate._Orig, gate._real_count
    original_cap, original_wait, original_acquire = gate._cap, gate.wait, gate._acquire
    player = None
    slot = None
    resource_ready = False
    state = {"stage": "queued", "launcherPid": os.getpid()}

    def publish(**updates):
        if updates and all(state.get(key) == value for key, value in updates.items()):
            return
        state.update(updates)
        pending = state_path.with_suffix(".tmp")
        pending.write_text(json.dumps(state), encoding="utf-8")
        for _ in range(20):
            try:
                pending.replace(state_path)
                return
            except PermissionError:
                time.sleep(0.02)
        pending.replace(state_path)

    def report_cap():
        cap = original_cap()
        publish(slots=cap, busy=max(held_slots(), state.get("real", 0)))
        return cap

    def report_count():
        count = original_count()
        publish(real=count, busy=max(count, held_slots()))
        return count

    def held_slots():
        return sum(gate._gpu_slot(gate.WS / f"gate-slot-{index}") for index in range(gate.SLOTS))

    def record_acquire(label):
        nonlocal slot
        fd, slot = original_acquire(label)
        publish(acquired=True)
        return fd, slot

    def record_wait(label, *, player=False):
        nonlocal resource_ready
        original_wait(label, player=player)
        resource_ready = player

    def verified_popen(command, *positionals, **kwargs):
        nonlocal player
        if os.path.normcase(str(command[0])) != os.path.normcase(args[0]):
            if command[0] not in ("powershell", gate.BASH):
                raise RuntimeError("Unexpected command from the shared PC launcher")
            kwargs.setdefault("creationflags", getattr(subprocess, "CREATE_NO_WINDOW", 0))
            kwargs.setdefault("stdin", subprocess.DEVNULL)
            return original_popen(command, *positionals, **kwargs)
        # pc_test_launch calls this after wait_175, FIFO acquisition and the resource gate.
        if player is not None or slot is None or not slot.is_file() or not resource_ready or "startupinfo" not in kwargs:
            raise RuntimeError("PC launcher did not provide a gate slot, resource approval and window options")
        publish(stage="starting")
        approved.wait()
        kwargs.setdefault("stdin", subprocess.DEVNULL)
        with (state_path.parent / "console.log").open("wb") as output:
            player = original_popen(command, *positionals, stdout=output, stderr=subprocess.STDOUT, **kwargs)
        publish(stage="running", pid=player.pid)
        return player

    def hold(fd, path, proc, label):
        # Keep the launcher's ownership record until Studio has joined its entire tree.
        if fd is not None:
            os.close(fd)

    publish()
    gate._hold = hold
    gate._cap = report_cap
    gate._real_count = report_count
    gate._acquire = record_acquire
    gate.wait = record_wait
    gate._Orig = verified_popen
    runpy.run_path(str(launcher), run_name="__main__")
    if player is None:
        raise RuntimeError("PC launcher exited before spawning its Player")
    return player.wait()


if __name__ == "__main__":
    try:
        exit_code = launch(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3:])
    except SystemExit as exc:
        exit_code = exc.code or 0
        if not isinstance(exit_code, int):
            print(exit_code, file=sys.stderr)
            exit_code = 1
    except Exception:
        traceback.print_exc()
        exit_code = 1
    # The control reader can be blocked on the pipe until Studio observes our exit.
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit((exit_code + 2**31) % 2**32 - 2**31)
