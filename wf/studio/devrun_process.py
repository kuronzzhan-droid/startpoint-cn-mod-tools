"""Run local commands in an owned process tree."""
from __future__ import annotations

import os
from pathlib import Path
import signal
import subprocess
import sys
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class Cancelled(Exception):
    pass


class ProcessTree:
    def __init__(self, command, *, startupinfo=None, control_pipe=False, **options):
        self._job = None
        if os.name != "nt":
            self.proc = subprocess.Popen(command, start_new_session=True,
                                         stdin=subprocess.PIPE if control_pipe else None, **options)
            return

        # The bootstrap waits before spawning, so assignment precedes any descendant.
        self._job = _WindowsJob()
        try:
            window = str(startupinfo.wShowWindow) if startupinfo is not None else "-"
            self.proc = subprocess.Popen(
                [sys.executable, "-B", str(Path(__file__).resolve()), window, "pipe" if control_pipe else "-", *command],
                stdin=subprocess.PIPE, creationflags=NO_WINDOW, **options,
            )
            self._job.assign(self.proc.pid)
            self.proc.stdin.write("1" if options.get("text") else b"1")
            self.proc.stdin.flush()
            if not control_pipe:
                self.proc.stdin.close()
                self.proc.stdin = None
        except BaseException:
            if hasattr(self, "proc"):
                self.proc.kill()
                self.proc.wait()
            self._job.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            if self._job is not None:
                self._job.stop()
            else:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            self.proc.wait()
        finally:
            for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
                if stream is not None:
                    stream.close()

    def communicate(self, cancel, timeout):
        deadline = time.monotonic() + timeout
        while not cancel.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(self.proc.args, timeout)
            try:
                return self.proc.communicate(timeout=min(remaining, 0.1))
            except subprocess.TimeoutExpired:
                continue
        raise Cancelled()


class _WindowsJob:
    def __init__(self):
        import ctypes as c
        from ctypes import wintypes as w

        class BasicLimits(c.Structure):
            _fields_ = [
                ("process_time", c.c_longlong), ("job_time", c.c_longlong),
                ("flags", w.DWORD), ("min_ws", c.c_size_t), ("max_ws", c.c_size_t),
                ("limit", w.DWORD), ("affinity", c.c_size_t),
                ("priority", w.DWORD), ("scheduling", w.DWORD),
            ]

        class ExtendedLimits(c.Structure):
            _fields_ = [
                ("basic", BasicLimits), ("io", c.c_ulonglong * 6),
                ("memory", c.c_size_t * 4),
            ]

        class Accounting(c.Structure):
            _fields_ = [
                ("times", c.c_longlong * 4), ("faults", w.DWORD), ("total", w.DWORD),
                ("active", w.DWORD), ("terminated", w.DWORD),
            ]

        api = self.api = c.WinDLL("kernel32", use_last_error=True)
        api.CreateJobObjectW.argtypes = [c.c_void_p, w.LPCWSTR]
        api.CreateJobObjectW.restype = w.HANDLE
        api.SetInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
        api.QueryInformationJobObject.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.c_void_p]
        api.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        api.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
        api.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        api.OpenProcess.restype = w.HANDLE
        api.CloseHandle.argtypes = [w.HANDLE]
        self.error = c.WinError
        self.accounting = Accounting()
        self.query_args = (1, c.byref(self.accounting), c.sizeof(self.accounting), None)
        self.handle = api.CreateJobObjectW(None, None)
        if not self.handle:
            raise self.error()
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not api.SetInformationJobObject(self.handle, 9, c.byref(limits), c.sizeof(limits)):
            error = self.error()
            self.close()
            raise error

    def assign(self, pid):
        process = self.api.OpenProcess(0x101, False, pid)  # TERMINATE | SET_QUOTA
        if not process:
            raise self.error()
        try:
            if not self.api.AssignProcessToJobObject(self.handle, process):
                raise self.error()
        finally:
            self.api.CloseHandle(process)

    def stop(self):
        try:
            if not self.api.TerminateJobObject(self.handle, 1):
                raise self.error()
            while True:
                if not self.api.QueryInformationJobObject(self.handle, *self.query_args):
                    raise self.error()
                if self.accounting.active == 0:
                    return
                time.sleep(0.01)
        finally:
            self.close()

    def close(self):
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None


if __name__ == "__main__":
    if sys.stdin.buffer.read(1) != b"1":
        raise SystemExit(1)
    window, control, *command = sys.argv[1:]
    options = {"creationflags": NO_WINDOW}
    if window != "-":
        options = {"startupinfo": subprocess.STARTUPINFO(
            dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=int(window))}
    raise SystemExit(subprocess.call(command, stdin=sys.stdin if control == "pipe" else subprocess.DEVNULL, **options))
