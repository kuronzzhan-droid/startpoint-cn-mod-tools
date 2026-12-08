"""Isolated stand-in for the shared gate. Its Player is an ordinary Python script."""
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

WS = Path(__file__).parent
QUEUE = WS / "gate-queue"
SLOTS = 2
BASH = None


def _cap():
    return int((WS / "cap").read_text())


def _real_count():
    return int((WS / "real").read_text())


def _gpu_slot(path):
    return path.is_file()


def _alive(pid):
    if os.name == "nt":
        import ctypes as ct
        process = ct.windll.kernel32.OpenProcess(0x100000, False, pid)
        if not process:
            return False
        status = ct.windll.kernel32.WaitForSingleObject(process, 0)
        ct.windll.kernel32.CloseHandle(process)
        return status == 258  # WAIT_TIMEOUT
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _reap():
    for slot in WS.glob("gate-slot-*"):
        try:
            if not _alive(int(slot.read_text().split()[0])):
                slot.unlink(missing_ok=True)
        except FileNotFoundError:
            pass


def wait_175():
    (WS / "notice-checked").touch()


def _acquire(label):
    assert (WS / "notice-checked").exists()
    assert not {"WF_NO_UNITY_GATE", "WF_GATE_SLOT_HELD", "WF_GATE_TICKET_TS"} & os.environ.keys()
    ticket = QUEUE / f"{time.time_ns()}-{os.getpid()}"
    ticket.touch()
    try:
        while True:
            _reap()
            if min(QUEUE.iterdir()) == ticket and _real_count() < _cap():
                for index in range(_cap()):
                    slot = WS / f"gate-slot-{index}"
                    try:
                        with slot.open("x") as fh:
                            fh.write(f"{os.getpid()} {label}\n")
                        return None, slot
                    except FileExistsError:
                        continue
            time.sleep(0.02)
    finally:
        ticket.unlink(missing_ok=True)


def wait(label, *, player=False):
    assert player
    (WS / "resource-checked").touch()
    if (WS / "resource-command.json").is_file():
        child = subprocess.Popen([sys.executable, "-B", "-c", "import time; time.sleep(240)"],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        (WS / "resource-pid").write_text(str(child.pid), encoding="ascii")
        child.wait()
    while (WS / "block-resource").exists():
        time.sleep(0.02)


def no_focus_kwargs():
    return {"startupinfo": "fake non-activating window options"}


def _Orig(command, *, startupinfo, cwd, stdin, stdout=None, stderr=None):
    assert startupinfo == no_focus_kwargs()["startupinfo"]
    assert (WS / "resource-checked").exists() and list(WS.glob("gate-slot-*"))
    with (WS / "player-popen.log").open("a") as log:
        log.write(f"{startupinfo}\n")
    if (WS / "fail-spawn").exists():
        raise OSError("fake Player creation failed")
    return subprocess.Popen([sys.executable, "-B", *command], cwd=cwd, stdin=stdin, stdout=stdout, stderr=stderr)


def _hold(fd, slot, proc, label):
    slot.write_text(f"{proc.pid} {label}\n")

    def release():
        proc.wait()
        slot.unlink(missing_ok=True)

    threading.Thread(target=release).start()
