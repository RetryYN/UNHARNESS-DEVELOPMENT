"""Optional AT-39: compare the pinned Node path and a disposable Rust candidate on Linux."""
import argparse
import json
import math
import os
import platform
import signal
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import ExitStack
from pathlib import Path

from compare import controls, oracle, variants


def pair(root, binary, pin, run, workers):
    node = variants(root, binary)["node_reuse"]
    token = pin.split()[2]
    rust = [binary, "--v1", run, token, root, str(workers)]
    return (node, pin), (rust, f"snapshot/v1 {run} {token} complete {pin}")


def check(probe, timeout=5):
    args, expected = probe
    try:
        result = subprocess.run(args, check=False, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return "timeout"
    except OSError:
        return "unavailable"
    if result.returncode:
        return "error"
    return "match" if result.stdout == (expected + "\n").encode() else "mismatch"


def faults(binary):
    """No promotion. Rerun the baseline on the *same* export before claiming a fallback."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "fixed"
        root.mkdir()
        file = root / "one"
        file.write_bytes(b"A")
        (root / "other").touch()
        pin = oracle(root)
        node, rust = pair(root, binary, pin, "r1", 1)
        cases = {}

        def expect(name, candidate, status, fallback="match", deadline=5):
            actual = check(candidate, deadline), check(node)
            if actual != (status, fallback):
                raise ValueError((name, actual))
            cases[name] = list(actual)

        expect("normal", rust, "match")
        file.write_bytes(b"B")
        expect("same_size", rust, "mismatch", "mismatch")
        file.unlink()
        expect("missing_file", rust, "mismatch", "mismatch")
        file.write_bytes(b"A")
        expect("timeout", ([sys.executable, "-I", "-c", "import time; time.sleep(5)"], rust[1]),
               "timeout", deadline=.05)
        for name, reply in (("partial", "snapshot/v1"), ("wrong_run", rust[1].replace("r1 ", "r2 ")),
                            ("extra", rust[1] + "\nmore")):
            expect(name, ([sys.executable, "-I", "-c", "import sys;print(sys.argv[1])", reply],
                          rust[1]), "mismatch")
        expect("bad_request", ([binary, "--v1", "bad run", pin.split()[2], root, "1"], rust[1]), "error")
        expect("removed", ([root / "none"], rust[1]), "unavailable")
        # A matching candidate cannot replace a missing mandatory baseline.
        if check(([root / "none"], node[1])) != "unavailable" or check(rust) != "match":
            raise ValueError("missing mandatory reference")
        cases["missing_baseline"] = ["match", "unavailable"]
        return cases


def batch(probes):
    # Single-threaded Linux benchmark. wait4 reports per-child CPU and peak RSS.
    with ExitStack() as stack:
        files = [stack.enter_context(tempfile.TemporaryFile()) for _ in probes]
        live, usage = set(), []
        signal.alarm(30)
        try:
            start = time.perf_counter_ns()
            for (cmd, _), f in zip(probes, files):
                args = list(map(str, cmd))
                live.add(os.posix_spawnp(args[0], args, os.environ,
                         file_actions=[(os.POSIX_SPAWN_DUP2, f.fileno(), 1)]))
            for pid in tuple(live):
                _, status, stats = os.wait4(pid, 0)
                live.remove(pid)
                if status != 0:
                    raise ValueError("scan failed")
                usage.append(stats)
            for (_, expected), f in zip(probes, files):
                f.seek(0)
                if f.read() != (expected + "\n").encode():
                    raise ValueError("incomplete or stale observation")
            return [round((time.perf_counter_ns() - start) / 1e6, 3),
                    round(sum(r.ru_utime + r.ru_stime for r in usage) * 1000, 3),
                    max(r.ru_maxrss for r in usage)]
        finally:
            signal.alarm(0)
            for pid in live:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                os.waitpid(pid, 0)


def compare(root, binary, pin, rounds):
    if oracle(root) != pin or rounds < 1:
        raise ValueError("baseline or rounds")
    result = {}
    for jobs in (1, 3):
        timings = {}
        for iteration in range(rounds + 1):
            order = [0, 1, 2, 4]
            shift = iteration % len(order)
            for n in order[shift:] + order[:shift]:
                requests = [pair(root, binary, pin, f"i{iteration}-j{i}", n)[int(n > 0)]
                            for i in range(jobs)]
                sample = batch(requests)
                if iteration:
                    timings.setdefault("rust" + str(n) if n else "node_reuse", []).append(sample)
        result[jobs] = {}
        for name, rows in timings.items():
            ms, cpu, rss = zip(*rows)
            result[jobs][name] = {"median_ms": round(statistics.median(ms), 3),
                "p90_ms": sorted(ms)[math.ceil(.9 * rounds)-1],
                "jobs_per_sec": round(jobs * 1000 / statistics.median(ms), 2),
                "cpu_ms": round(statistics.median(cpu), 3), "peak_child_kib": max(rss),
                "samples": rows}
    if oracle(root) != pin:
        raise ValueError("input changed")
    return result


def timeout(*_):
    raise TimeoutError("scan timed out")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("binary", type=Path)
    p.add_argument("pin")
    p.add_argument("--rounds", type=int, default=12)
    args = p.parse_args()
    signal.signal(signal.SIGALRM, timeout)
    binary = args.binary.resolve(strict=True)
    print(json.dumps({"platform": [platform.system(), platform.machine()],
        "node": subprocess.check_output(["node", "-v"], text=True).strip(),
        "rustc": subprocess.check_output(["rustc", "-V"], text=True).strip(),
        "binary_bytes": binary.stat().st_size, "confirmed": args.pin,
        "controls": controls(binary), "candidate_then_baseline": faults(binary),
        "fields": ["wall_ms", "total_cpu_ms", "max_child_kib"],
        "jobs": compare(args.root, binary, args.pin, args.rounds)}, ensure_ascii=False))
