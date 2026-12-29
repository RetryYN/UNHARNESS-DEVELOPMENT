"""Time the local design check and four test suites. Does not change CI or regenerate docs."""
import argparse
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import perf_counter

ROOT = Path(__file__).resolve().parents[1]
PYTHON = [sys.executable, "-B", "-X", "utf8"]
SUITES = {
    "design": "tools/check_vmodel_docs.py",
    "tools": "tools/test_*.py",
    "design_cycle": "modules/design_cycle/test_*.py",
    "unharness": "unharness/*.test.ts",
    "insight": "modules/insight/*.test.mjs",
}


def run(name):
    start = perf_counter()
    pattern = SUITES[name]
    try:
        files = sorted(p.relative_to(ROOT) for p in ROOT.glob(pattern) if p.is_file())
        if not files:
            raise FileNotFoundError(f"No inputs for {pattern}")
        if name == "design":
            command = [*PYTHON, pattern]
        elif pattern.endswith(".py"):
            path = Path(pattern)
            command = [*PYTHON, "-m", "unittest", "discover", "-s", path.parent, "-p", path.name]
        else:
            command = ["node", "--test", *files]
        result = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        code, log = result.returncode, result.stdout
    except OSError as exc:
        code, log = 1, str(exc).encode("utf-8")
    return name, code, perf_counter() - start, log


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parallel", action="store_true", help="run independent checks concurrently")
    args = parser.parse_args()
    start = perf_counter()
    failed = []
    with ThreadPoolExecutor(max_workers=len(SUITES) if args.parallel else 1) as pool:
        for name, code, seconds, log in pool.map(run, SUITES):
            print(f"--- {name} ---", flush=True)
            sys.stdout.buffer.write(log.rstrip() + b"\n")
            print(f"{name} {'FAIL' if code else 'PASS'} ({seconds:.3f}s)", flush=True)
            if code:
                failed.append(name)
    print(f"Total {perf_counter() - start:.3f}s, failed: {', '.join(failed) or 'none'}")
    return int(bool(failed))


if __name__ == "__main__":
    sys.exit(main())
