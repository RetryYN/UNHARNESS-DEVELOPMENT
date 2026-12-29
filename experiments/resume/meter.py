"""Windows x64 Job Object counters include the worker and its Node/issuer descendants."""
import ctypes as c
from ctypes import wintypes as w
import json
import os
from pathlib import Path
import subprocess
import sys
from time import perf_counter

kernel = c.WinDLL("kernel32", use_last_error=True)


def api(name, result, *args):
    fn = getattr(kernel, name)
    fn.restype = result
    fn.argtypes = args
    return fn


create = api("CreateJobObjectW", w.HANDLE, c.c_void_p, w.LPCWSTR)
assign = api("AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
query = api("QueryInformationJobObject", w.BOOL, w.HANDLE, c.c_int, c.c_void_p, w.DWORD, c.c_void_p)
close = api("CloseHandle", w.BOOL, w.HANDLE)


def measure(request):
    if c.sizeof(c.c_void_p) != 8:
        raise RuntimeError("requires Windows x64")
    env = {k: os.environ[k] for k in ("SystemRoot", "TEMP", "TMP", "PATH") if k in os.environ}
    env.update(LANGSMITH_TRACING="false", LANGCHAIN_TRACING_V2="false", LANGSMITH_OTEL_ENABLED="false")
    job = create(None, None)
    if not job:
        raise c.WinError(c.get_last_error())
    start = perf_counter()
    try:
        with subprocess.Popen([sys.executable, "-I", "-S", "-B", Path(__file__).with_name("worker.py")],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env) as proc:
            try:
                if not assign(job, int(proc._handle)):
                    raise c.WinError(c.get_last_error())
                out, _ = proc.communicate(json.dumps(request).encode(), timeout=45)
            finally:
                if proc.poll() is None:
                    proc.kill()
        elapsed = perf_counter()-start
        expected = 71 if request["crash"] else 0
        if proc.returncode != expected:
            raise RuntimeError((proc.returncode, expected, request["crash"], out))
        # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION starts with two LARGE_INTEGERs.
        accounting = (c.c_uint64 * 6)()
        # JOBOBJECT_EXTENDED_LIMIT_INFORMATION ends with PeakJobMemoryUsed on Win64.
        limits = (c.c_uint64 * 18)()
        for kind, buf in ((1, accounting), (9, limits)):
            if not query(job, kind, buf, c.sizeof(buf), None):
                raise c.WinError(c.get_last_error())
        return (json.loads(out) if out else None), {
            "wall_ms": round(elapsed*1000, 1), "cpu_ms": round(sum(accounting[:2])/10000, 1),
            "peak_commit_bytes": limits[-1]}
    finally:
        close(job)
