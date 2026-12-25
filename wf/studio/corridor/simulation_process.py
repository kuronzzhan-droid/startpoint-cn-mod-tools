"""Cancellation for the isolated runner and optional wfcheck process tree."""
import os
import signal
import subprocess
import threading


class SimulationCancelled(Exception):
    pass


class RunProcess:
    def __init__(self):
        self.cancelled = threading.Event()
        self._lock = threading.Lock()
        self._active = None

    def check(self):
        if self.cancelled.is_set():
            raise SimulationCancelled

    def cancel(self):
        self.cancelled.set()
        with self._lock:
            if self._active is not None:
                process, tree = self._active
                self._kill(process, tree)

    @staticmethod
    def _kill(process, tree):
        if process.poll() is not None:
            return
        try:
            if tree and os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                               capture_output=True, timeout=10, check=False,
                               creationflags=subprocess.CREATE_NO_WINDOW)
            elif tree:
                os.killpg(process.pid, signal.SIGKILL)
        except (ProcessLookupError, OSError, subprocess.TimeoutExpired):
            pass
        if process.poll() is None:
            process.kill()

    def run(self, args, *, input=None, capture_output=True, timeout, creationflags=0, check=False, tree=False):
        with self._lock:
            self.check()
            if self._active is not None:
                raise RuntimeError("Simulation process already running")
            proc = subprocess.Popen(args, stdin=subprocess.PIPE if input is not None else subprocess.DEVNULL,
                                    stdout=subprocess.PIPE if capture_output else None,
                                    stderr=subprocess.PIPE if capture_output else None,
                                    creationflags=creationflags | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0),
                                    start_new_session=tree and os.name != "nt")
            self._active = proc, tree
        try:
            out, err = proc.communicate(input, timeout=timeout)
        except BaseException:
            with self._lock:
                self._kill(proc, tree)
            proc.communicate()
            raise
        finally:
            with self._lock:
                self._active = None
        self.check()
        result = subprocess.CompletedProcess(args, proc.returncode, out, err)
        if check:
            result.check_returncode()
        return result
