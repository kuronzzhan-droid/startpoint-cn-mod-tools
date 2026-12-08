"""Keep the launcher and its children in one Windows job for cancellation."""
import ctypes as ct
from ctypes import wintypes as win


def contain_current_process():
    class BasicLimit(ct.Structure):
        _fields_ = [
            ("process_time", ct.c_int64), ("job_time", ct.c_int64),
            ("flags", win.DWORD), ("min_working_set", ct.c_size_t),
            ("max_working_set", ct.c_size_t), ("active_limit", win.DWORD),
            ("affinity", ct.c_size_t), ("priority", win.DWORD), ("scheduling", win.DWORD),
        ]

    class ExtendedLimit(ct.Structure):
        _fields_ = [
            ("basic", BasicLimit), ("io_counters", ct.c_uint64 * 6),
            ("process_memory", ct.c_size_t), ("job_memory", ct.c_size_t),
            ("peak_process", ct.c_size_t), ("peak_job", ct.c_size_t),
        ]

    api = ct.WinDLL("kernel32", use_last_error=True)
    api.CreateJobObjectW.argtypes = (ct.c_void_p, win.LPCWSTR)
    api.CreateJobObjectW.restype = win.HANDLE
    api.GetCurrentProcess.restype = win.HANDLE
    api.SetInformationJobObject.argtypes = (win.HANDLE, ct.c_int, ct.c_void_p, win.DWORD)
    api.AssignProcessToJobObject.argtypes = (win.HANDLE, win.HANDLE)
    api.CloseHandle.argtypes = (win.HANDLE,)
    handle = api.CreateJobObjectW(None, None)
    if not handle:
        raise ct.WinError(ct.get_last_error())
    limits = ExtendedLimit()
    limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if (not api.SetInformationJobObject(handle, 9, ct.byref(limits), ct.sizeof(limits))
            or not api.AssignProcessToJobObject(handle, api.GetCurrentProcess())):
        error = ct.WinError(ct.get_last_error())
        api.CloseHandle(handle)
        raise error
    # The launcher process owns the single non-inheritable handle until it exits.
