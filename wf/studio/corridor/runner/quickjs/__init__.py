"""Use the delivered PC wf_quickjs ABI directly, with a fresh VM per script."""
from contextlib import contextmanager
import ctypes as c
import gzip
from pathlib import Path

from ..inputs import checked_bytes
from ..protocol import DRIVER, SCRIPT_TIMEOUT_MS, decode, encode


class QuickJs:
    def __init__(self, dll_path, *, dll_sha256, timeout_ms=SCRIPT_TIMEOUT_MS):
        path = Path(dll_path).resolve()
        checked_bytes(path, dll_sha256, "/quickjs/dll")
        self.timeout_ms = timeout_ms
        self.dll = c.CDLL(str(path))
        pointer, buffer, i32, u32 = c.c_void_p, c.c_char_p, c.c_int32, c.c_uint32
        out = (c.POINTER(pointer), c.POINTER(i32))
        for name, restype, argtypes in (
            ("create", pointer, (c.c_uint64, u32)),
            ("destroy", None, (pointer,)),
            ("load_vfs_pack", i32, (pointer, buffer, i32)),
            ("eval", i32, (pointer, buffer, i32, buffer, u32, *out)),
            ("call_json", i32, (pointer, buffer, buffer, i32, u32, *out)),
            ("free", None, (pointer,)),
        ):
            fn = getattr(self.dll, "wf_qjs_" + name)
            fn.restype, fn.argtypes = restype, argtypes

    @contextmanager
    def session(self, bundle, *, now_ms=None, case=None):
        """Keep a single VM across native calls and release each call's result."""
        case = case or {}
        source = gzip.decompress(bundle.source_gzip)
        vfs = gzip.decompress(bundle.vfs_gzip)
        driver = DRIVER.read_bytes()
        difficulty = DRIVER.with_name("difficulty.js").read_bytes()
        handle = self.dll.wf_qjs_create(896 * 1024**2, 30000)
        if not handle:
            raise RuntimeError("QuickJS VM allocation failed")
        try:
            status = self.dll.wf_qjs_load_vfs_pack(handle, vfs, len(vfs))
            if status:
                raise RuntimeError(f"QuickJS VFS status {status}")
            self._invoke(handle, self.dll.wf_qjs_eval, source, len(source), b"corridor-runtime.js", 30000)
            self._invoke(handle, self.dll.wf_qjs_eval, difficulty, len(difficulty), b"oracle-difficulty.js", 30000)
            observers = []
            if case.get("pool_trace"):
                observers.append("pool_trace.js")
            if case.get("pool_trace") or case.get("shop_trace"):
                observers.append("pool_walk.js")
            if case.get("shop_trace"):
                observers.append("shop_walk.js")
            if any(step["op"] == "simulate_run" for step in case.get("steps", ())):
                observers.extend(("simulation_battle.js", "simulation.js"))
            for name in observers:
                observer = DRIVER.with_name(name).read_bytes()
                self._invoke(handle, self.dll.wf_qjs_eval, observer, len(observer), name.encode("ascii"), 30000)
            self._invoke(handle, self.dll.wf_qjs_eval, driver, len(driver), b"oracle-dispatch.js", 30000)
            if now_ms is not None:
                if type(now_ms) is not int:
                    raise ValueError("The fixed VM clock must be an integer")
                clock = (
                    "globalThis.Date = class extends Date {"
                    f"constructor(...args) {{ super(...(args.length ? args : [{now_ms}])); }}"
                    f"static now() {{ return {now_ms}; }}"
                    "};"
                ).encode("ascii")
                self._invoke(handle, self.dll.wf_qjs_eval, clock, len(clock), b"oracle-clock.js", 30000)

            def call(op, body):
                request = encode(body)
                return self._invoke(handle, self.dll.wf_qjs_call_json, op.encode("ascii"),
                                    request, len(request), self.timeout_ms)

            yield call
        finally:
            self.dll.wf_qjs_destroy(handle)

    def run(self, bundle, case):
        request = dict(lane=bundle.lane, expected=bundle.identity,
                       flag_keys=sorted(bundle.identity["flags"]), case=case)
        with self.session(bundle, case=case) as call:
            return decode(call("oracle_run", request))

    def _invoke(self, handle, function, *args):
        result, length = c.c_void_p(), c.c_int32()
        status = function(handle, *args, c.byref(result), c.byref(length))
        try:
            raw = c.string_at(result, length.value) if result else b""
            if status:
                raise RuntimeError(f"QuickJS status {status}: {raw.decode('utf-8', 'replace')[-1500:]}")
            return raw
        finally:
            if result:
                self.dll.wf_qjs_free(result)
