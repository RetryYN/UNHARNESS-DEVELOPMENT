"""Windows, Python 3.13, Node 24. Setup is separate from the two offline runs."""
import ctypes as ct
from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import DAY, cases, encode
from obtain import unpack

HERE = Path(__file__).resolve().parent


def measure(command, cwd, env):
    # Windows retains CPU and peak working set until the process handle closes.
    start = perf_counter()
    with subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, stdin=subprocess.DEVNULL) as child:
        out, err = child.communicate()
        wall = perf_counter() - start
        handle = ct.c_void_p(int(child._handle))
        times = [ct.c_uint64() for _ in range(4)]
        mem = (ct.c_size_t * 11)()
        if not ct.windll.kernel32.GetProcessTimes(handle, *(ct.byref(v) for v in times)):
            raise ct.WinError()
        if not ct.windll.psapi.GetProcessMemoryInfo(handle, ct.byref(mem), ct.sizeof(mem)):
            raise ct.WinError()
        if child.returncode or (command[1] == "--permission" and b"guard attempts=0" not in err):
            raise RuntimeError((child.returncode, err.decode(errors="replace")[:900]))
        return json.loads(out, parse_float=Decimal), (
            wall, (times[2].value + times[3].value) / 1e7, mem[1] / 2**20)


def run(root, package, tool, data):
    project = root / "synthetic/projects/demo"
    project.mkdir(parents=True)
    (project / "sample.jsonl").write_bytes(data)
    env = {k: str(root) for k in ("USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA",
                                  "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "TEMP", "TMP")}
    env.update(SystemRoot=os.environ["SystemRoot"], CLAUDE_CONFIG_DIR=str(root / "synthetic"),
               NO_COLOR="1", TZ="Asia/Tokyo")
    if tool == "ledger":
        cmd = [sys.executable, "-I", "-B", str(HERE / "ledger.py")]
        result, metrics = measure(cmd, root, env)
        return {day: tuple(pair) for day, pair in result.items()}, metrics
    shutil.copytree(package, root / "package")
    shutil.copyfile(HERE / "guard.cjs", root / "guard.cjs")
    cmd = [shutil.which("node"), "--permission", f"--allow-fs-read={root}",
           "--require", "./guard.cjs", "package/dist/main.node.js", "daily",
           "--offline", "--mode", "display", "--json", "--timezone", "Asia/Tokyo", "--single-thread"]
    result, metrics = measure(cmd, root, env)
    if len({r["period"] for r in result["daily"]}) != len(result["daily"]):
        raise ValueError("multiple totals per day")
    return {r["period"]: (r["totalTokens"], round(Decimal(r["totalCost"]) * 1000000))
            for r in result["daily"]}, metrics


def compare(package):
    # Observed regressions for the pinned version, kept separate from the oracle.
    deviations = {
        "truncated": {DAY: (12, 1000)},
        "missing": {DAY: (12, 1000)},
        "cache-gap": {DAY: (24, 2000)},
        "unknown": {DAY: (12, 0)},
    }
    for tool in ("ledger", "ccusage"):
        for repeat in (1, 2):
            wall = cpu = peak = 0
            for name, (rows, expected) in cases().items():
                with TemporaryDirectory() as folder:
                    actual, (elapsed, seconds, rss) = run(Path(folder), package, tool, encode(rows))
                wall += elapsed
                cpu += seconds
                peak = max(peak, rss)
                if repeat == 1:
                    print(tool, name, actual, "OK" if actual == expected else "DIFF", flush=True)
                baseline = expected if tool == "ledger" else deviations.get(name, expected)
                if actual != baseline:
                    raise AssertionError((tool, name, actual, expected, baseline))
            print(tool, repeat, f"wall={wall:.4f} cpu={cpu:.4f} peak={peak:.2f}MiB", flush=True)


if __name__ == "__main__":
    if sys.platform != "win32" or ct.sizeof(ct.c_void_p) != 8:
        raise SystemExit("Measurements require Windows x64")
    with TemporaryDirectory() as temp:
        unpack(temp)
        compare(Path(temp) / "package")
