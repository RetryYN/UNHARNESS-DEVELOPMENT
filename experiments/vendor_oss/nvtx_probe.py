"""Optional Linux experiment. Requires a verified local NVTX v3 include tree and Node."""
import ctypes
from pathlib import Path
import subprocess
import sys
import tempfile

SNAPSHOT = Path(__file__).resolve().parents[1] / "snapshot/node.mjs"
SOURCE = """
#include <nvtx3/nvToolsExt.h>
int begin_snapshot(void) { return nvtxRangePushA("unharness.snapshot"); }
int end_snapshot(void) { return nvtxRangePop(); }
"""


def run(path, lib=None):
    if lib is not None:
        push = lib.begin_snapshot()
    try:
        result = subprocess.run(["node", str(SNAPSHOT), str(path), "reuse"], capture_output=True,
                                text=True, timeout=15)
    finally:
        if lib is not None:
            pop = lib.end_snapshot()
    if lib is not None:
        print(f"nvtx: push={push} pop={pop} status={result.returncode}")
    return result.returncode, result.stdout, result.stderr


def compare(include):
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        source = work / "bridge.c"
        source.write_text(SOURCE, encoding="utf-8")
        good, empty = work / "good", work / "empty"
        good.mkdir()
        empty.mkdir()
        (good / "input.txt").write_bytes(b"UNHARNESS\n")
        (good / "part.txt").write_bytes(b"unchanged\n")
        controls = [run(good), run(empty)]
        if controls[0][0] != 0 or controls[0][1].split()[:2] != ["2", "20"]:
            raise RuntimeError("invalid positive control")
        if controls[1][0] == 0 or "unsupported or changing input" not in controls[1][2]:
            raise RuntimeError("invalid negative control")
        for mode, flags in [("enabled", []), ("disabled", ["-DNVTX_DISABLE"])]:
            so = work / (mode + ".so")
            subprocess.run(["cc", "-shared", "-fPIC", "-O2", *flags, "-I", str(include),
                            str(source), "-o", str(so), "-ldl"], check=True, timeout=30)
            lib = ctypes.CDLL(str(so))
            print(mode)
            if [run(good, lib), run(empty, lib)] != controls:
                raise RuntimeError("observer changed results")
        print("Both modes matched uninstrumented stdout, stderr and exit status for both inputs.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: nvtx_probe.py path/to/NVTX/c/include")
    compare(Path(sys.argv[1]).resolve(strict=True))
