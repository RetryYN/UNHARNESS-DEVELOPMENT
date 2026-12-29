"""Run the fixed 3-project Rust admission trial in WSL2 and sample Windows concurrently."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import multiprocessing as mp
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter_ns as tick, sleep
from unittest.mock import patch

from observe_runtime import checkout

ROOT = Path(__file__).resolve().parents[2]
LIMITS = (5, 6, 9)
PERIOD = 50_000_000


def queued(soak, rt, db, plan, verify, limit):
    """Fill just the slots. Revoke or expire real grants while all three calls are waiting."""
    owner, issued = soak.prepare(rt, db, plan, verify(), 1)
    cancel, expire, live = [t for t in issued.values()
                            if t.project == "project-0" and t.operation != "blocked"]
    slots = soak.Slots(mp.get_context("spawn"), limit)
    client = rt.Receiver(db, "lab", "local", live.project, "agent", verify=verify)

    def request(t):
        start = tick()
        with slots.occupy():
            waited = (tick() - start) / 1e6
            return client.dispatch(t.operation), round(waited, 3)

    # Count real subprocess calls in this isolated process, including replays.
    with patch.object(subprocess, "Popen", wraps=subprocess.Popen) as start:
        with ThreadPoolExecutor(3) as pool, ExitStack() as busy:
            for _ in range(limit):
                busy.enter_context(slots.occupy())
            expiry = rt.now_ms() + 500
            owner.grant(expire, enabled=True, expires=expiry)
            work = [pool.submit(request, t) for t in (cancel, expire, live)]
            while True:
                with slots.changed:
                    if slots.sequence.value == limit + 3:
                        break
                if rt.now_ms() >= expiry:
                    raise RuntimeError("could not establish a queue before expiry")
                sleep(.001)
            if owner.revoke(cancel) != 1 or rt.now_ms() >= expiry:
                raise RuntimeError("missed cancellation window")
            while rt.now_ms() < expiry:
                sleep(.005)
            if any(f.done() for f in work) or start.called:
                raise RuntimeError("dispatch before a slot became available")
        (withdrawn, expired, reply), waits = zip(*(f.result() for f in work))
        if (withdrawn != dict(state="held", reason="authority") or
                expired != dict(state="held", reason="expired") or
                reply["state"] != "finished" or reply["code"] != 0):
            raise RuntimeError("unexpected response after queue release")
        before = start.call_count
        for t, expected in zip((cancel, expire, live), (withdrawn, expired, reply)):
            if client.dispatch(t.operation) != expected:
                raise RuntimeError("different result on replay")
        with closing(sqlite3.connect(db)) as conn:
            rows = conn.execute("SELECT ns,op,reservation,state FROM launches").fetchall()
        if (before != 1 or start.call_count != 1 or
                rows != [(live.namespace, live.operation, live.reservation, "finished")]):
            raise RuntimeError("queued work started or consumed twice")
        return dict(limit=limit, wait_ms=waits, cancellation=withdrawn, expiry=expired,
                    independent=reply["state"], starts=before, replay_starts=start.call_count-before,
                    charges=len(rows))


def emit(value):
    print(json.dumps(value), flush=True)


def wait_for_host():
    while (command := sys.stdin.readline().strip()) == "clock":
        emit(tick())
    if command != "run":
        raise RuntimeError("lost Windows observer")


def linux(options, order):
    allowed = sorted(os.sched_getaffinity(0))
    if options.cpus:
        if options.cpus > len(allowed):
            raise ValueError("requested CPUs unavailable")
        os.sched_setaffinity(0, allowed[:options.cpus])
    with TemporaryDirectory(prefix="machine-soak-") as temp:
        folder = Path(temp)
        root = folder / "source"
        tree = checkout(root, options.ref, False)
        sys.path[:0] = [str(root / "experiments/independent"), str(root / "unharness")]
        import soak
        import runtime
        from fixed_digest import FixedDigest
        from process_plan import compile_plan
        plan = compile_plan(json.loads((root / "docs/design/examples/local.json").read_text()))
        verify = FixedDigest()
        target = verify()
        if not target:
            raise RuntimeError("incomplete reference")
        queue = [queued(soak, runtime, folder / f"queue-{n}.db", plan, verify, n) for n in LIMITS]
        subprocess.run(["cargo", "build", "--offline", "--locked", "--release", "-j", "2",
                        "--example", "runtime_digest", "--manifest-path", "experiments/snapshot/Cargo.toml",
                        "--target-dir", str(folder / "target")], cwd=root, check=True, timeout=420)
        binary = folder / "target/release/examples/runtime_digest"
        emit(dict(tree=tree, input=target, queued=queue, python=platform.python_version(),
                  worker_cpus=len(os.sched_getaffinity(0)), nice=os.nice(0),
                  kernel=platform.release(), cpus=os.cpu_count(), sqlite=sqlite3.sqlite_version,
                  rust=subprocess.check_output(["rustc", "-V"], text=True).strip(),
                  binary_sha256=sha256(binary.read_bytes()).hexdigest()))
        by_limit = {n: [] for n in LIMITS}
        for i, n in enumerate(order):
            wait_for_host()
            trial = soak.block(runtime, root, folder / f"{i}.db", plan, target, binary,
                               f"rust-{n}-medium", options.jobs, n)
            by_limit[n].append(trial)
            emit([min(r["submitted"] for r in trial["rows"]), max(r["end"] for r in trial["rows"])])
        wait_for_host()
        if verify() != target:
            raise RuntimeError("input changed")
        measurements = {}
        for n, trials in by_limit.items():
            report = soak.summary(trials)
            report["combined_pss_kib"] = soak.stats([sum(p) for t in trials for p in t["pss"]])
            for block, trial in zip(report["blocks"], trials):
                detail = soak.summary([trial])
                for key in ("dispatches_per_second", "mean_cpu_cores", "states", "total_wait_ms"):
                    block[key] = detail[key]
            measurements[n] = report
        emit(measurements)


def observe(stop):
    """Read host-wide counters and wait for this probe's DWM flush. No input or screen capture."""
    import ctypes as c

    class Memory(c.Structure):
        _fields_ = [("size", c.c_uint32), ("load", c.c_uint32), ("total", c.c_uint64),
                    ("free", c.c_uint64), ("unused", c.c_uint64 * 5)]

    memory = Memory(c.sizeof(Memory))
    idle, kernel, user = c.c_uint64(), c.c_uint64(), c.c_uint64()
    samples = []
    due = tick()
    while not stop.is_set():
        sleep(max(0, due - tick()) / 1e9)
        begin = tick()
        if not c.windll.kernel32.GetSystemTimes(c.byref(idle), c.byref(kernel), c.byref(user)):
            raise c.WinError()
        if not c.windll.kernel32.GlobalMemoryStatusEx(c.byref(memory)):
            raise c.WinError()
        call = tick()
        status = c.windll.dwmapi.DwmFlush()
        end = tick()
        samples.append((due, end, idle.value, kernel.value + user.value,
                        round((memory.total - memory.free) / 2**20, 1),
                        (end - call) / 1e6 if status == 0 else None, (begin - due) / 1e6))
        due += max(1, (end - due) // PERIOD + 1) * PERIOD
    return round(memory.total / 2**20, 1), samples


def host_stats(samples, windows):
    from soak import stats
    selected, idle, total = [], 0, 0
    for left, right in windows:
        group = [s for s in samples if left <= s[0] and s[1] <= right]
        if len(group) > 1:
            idle += group[-1][2] - group[0][2]
            total += group[-1][3] - group[0][3]
        selected.extend(group)
    flush = [s[5] for s in selected if s[5] is not None]
    return dict(samples=len(selected), flush_errors=len(selected)-len(flush), dwm_ms=stats(flush),
                deadline_to_flush_ms=stats([(s[1]-s[0])/1e6 for s in selected if s[5] is not None]),
                missed_ticks=sum((s[1]-s[0])//PERIOD for s in selected),
                wake_delay_ms=stats([s[6] for s in selected]), used_mib=stats([s[4] for s in selected]),
                cpu_percent=round(100 * (1 - idle/total), 2) if total else None)


def clock(proc):
    # Bracket the Linux clock read with Windows monotonic timestamps, ignoring slow round trips.
    spans = []
    for _ in range(5):
        before = tick()
        print("clock", file=proc.stdin, flush=True)
        remote = json.loads(proc.stdout.readline())
        spans.append((before - remote, tick() - remote))
    return min(spans, key=lambda pair: pair[1]-pair[0])


def windows(options, order):
    commit = subprocess.check_output(["git", "rev-parse", "--verify", "--end-of-options",
                                      options.ref + "^{commit}"], cwd=ROOT, text=True).strip()
    script = Path(__file__).resolve()
    cmd = ["wsl.exe", "-d", options.distro, "--exec", "nice", "-n", "10", "python3", "-B",
           script.relative_to(ROOT).as_posix(), "--ref", commit, "--jobs", str(options.jobs),
           "--rounds", str(options.rounds), "--cpus", str(options.cpus)]
    windows_by_mode = {n: [] for n in (*LIMITS, "control")}
    uncertainty = []
    start = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          encoding="ascii") as proc, ThreadPoolExecutor(1) as observer:
        metadata = json.loads(proc.stdout.readline())
        stop = Event()
        future = observer.submit(observe, stop)
        try:
            for i, n in enumerate(order):
                print(f"block {i+1}/{len(order)}: control + {n} slots", file=sys.stderr, flush=True)
                before = tick()
                sleep(3)
                windows_by_mode["control"].append((before, tick()))
                if future.done():
                    future.result()
                left = clock(proc)
                print("run", file=proc.stdin, flush=True)
                first, last = json.loads(proc.stdout.readline())
                right = clock(proc)
                lo, hi = min(left[0], right[0]), max(left[1], right[1])
                uncertainty.append(round((hi - lo) / 1e6, 3))
                windows_by_mode[n].append((first + hi, last + lo))
            print("run", file=proc.stdin, flush=True)
            results = json.loads(proc.stdout.readline())
        finally:
            stop.set()
            proc.stdin.close()
        if proc.wait(timeout=30) != 0:
            raise RuntimeError("WSL failed")
        memory, samples = future.result()
    host = {}
    for n, ranges in windows_by_mode.items():
        host[n] = dict(**host_stats(samples, ranges),
                       blocks=[host_stats(samples, [r]) for r in ranges])
    return dict(start_utc=start, source=commit, runner_sha256_lf=sha256(
                    script.read_text(encoding="utf8").encode()).hexdigest(),
                windows=platform.version(), cpus=os.cpu_count(), memory_mib=memory,
                probe_period_ms=PERIOD//1_000_000, clock_span_ms=uncertainty, order=order,
                jobs_per_worker=options.jobs, linux=metadata, host=host, measurements=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument("--distro", default="Ubuntu-26.04")
    parser.add_argument("--jobs", type=int, default=36)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--cpus", type=int, default=0, help="optional WSL CPU affinity size")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if min(args.jobs, args.rounds) < 1 or args.cpus < 0:
        parser.error("positive jobs and rounds, nonnegative CPU count required")
    sequence = [LIMITS[(i+j) % 3] for i in range(args.rounds) for j in range(3)]
    if sys.platform == "linux":
        linux(args, sequence)
    elif sys.platform == "win32":
        if args.out and args.out.exists():
            parser.error("output already exists")
        result = json.dumps(windows(args, sequence), indent=2)
        if args.out:
            with args.out.open("x", encoding="utf8", newline="\n") as dest:
                print(result, file=dest)
        else:
            print(result)
    else:
        parser.error("requires Windows with WSL2")
