"""Compare fixed receiver and three-pipe GUI loads alone and together on one Windows/WSL2 PC."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from functools import partial
from hashlib import sha256
from io import BytesIO
import json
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

from machine_soak import LIMITS, PERIOD, ROOT, checkout, clock, emit, host_stats, observe, queued, wait_for_host
import machine_soak_process as processes

HERE = Path(__file__).resolve().parent
MODES = ("relay", "receiver", "together", "short")


def plan(options):
    # Each width visits every position in a triplet. Reverse mode order on the middle pass.
    modes = options.modes
    if getattr(options, "observer", None) == "paired":
        modes = [m for mode in modes for m in (mode, mode+"-candidate")]
    for i in range(options.rounds):
        order = [LIMITS[(i+j) % 3] for j in range(3)]
        for mode in (modes[::-1] if i % 2 else modes):
            yield i, mode, order


def start_worker(*args, product=False, candidate=False):
    """Spawn workers with the frozen connection class. Keep the error stage before reconciliation."""
    import soak
    soak.init(*args)
    probe = soak.c

    class Observed(probe.Timed):
        def execute(self, sql, *params):
            if product and (sql == "BEGIN IMMEDIATE" or sql.startswith("SELECT binding,enabled,expires FROM live")):
                # Only lock_step knows whether BUSY will escape or the next attempt will succeed.
                self.attempts += 1
                return super().execute(sql, *params)
            try:
                return super().execute(sql, *params)
            except sqlite3.Error as error:
                stage = "wait-child" if sql.startswith("SELECT binding,enabled,expires FROM live") else sql.split()[0]
                probe.sample["db_error"] = [stage, getattr(error, "sqlite_errorname", type(error).__name__)]
                raise

        def __exit__(self, *exc):
            try:
                return super().__exit__(*exc)
            except sqlite3.Error as error:
                probe.sample["db_error"] = ["exit", getattr(error, "sqlite_errorname", type(error).__name__)]
                raise

    def connect(*args, **kwargs):
        return sqlite3.connect(*args, **kwargs, factory=Observed)

    probe.Adapter.connect = staticmethod(connect)

    if product:
        from multiprocessing.util import Finalize
        step = probe.rt.lock_step

        def measured(db, key=None, **kwargs):
            data = probe.sample
            db.attempts = 0
            begin, prior = tick(), data["wait"]
            try:
                value = step(db, key, **{**kwargs, "short": candidate})
                if key is None:
                    # Count once from this entry, including its setup.
                    data["wait"] = prior + db.acquired - begin
                return value
            except sqlite3.Error as error:
                stage = "BEGIN" if key is None else "wait-child"
                data["db_error"] = [stage, getattr(error, "sqlite_errorname", type(error).__name__)]
                raise
            finally:
                if key is not None:
                    data.setdefault("read_waits", []).append((tick()-begin)/1e6)
                name = "retries" if key is None else "read_retries"
                data[name] = data.get(name, 0) + max(0, db.attempts-1)

        probe.rt.lock_step = measured
        Finalize(None, setattr, args=(probe.rt, "lock_step", step), exitpriority=5)


def worker(options, temp):
    allowed = sorted(os.sched_getaffinity(0))
    if len(allowed) < options.cpus:
        raise RuntimeError("not enough Linux CPUs")
    os.sched_setaffinity(0, allowed[:options.cpus])
    root = temp / "source"
    tree = checkout(root, options.ref, False)
    os.chdir(root)
    sys.path[:0] = [str(root / "experiments/independent"), str(root / "unharness")]
    import soak
    import runtime
    from machine_soak_relay import ROW, trial_meter
    from fixed_digest import FixedDigest
    from process_plan import compile_plan
    design = compile_plan(json.loads((root / "docs/design/examples/local.json").read_text()))
    verify = FixedDigest()
    target = verify()
    if not target:
        raise RuntimeError("incomplete reference")
    queue = [queued(soak, runtime, temp / f"queue-{n}.db", design, verify, n) for n in LIMITS]
    product = options.observer == "paired"
    trial_queue = None
    if product:
        with patch.object(runtime, "lock_step", partial(runtime.lock_step, short=True)):
            trial_queue = [queued(soak, runtime, temp / f"trial-{n}.db", design, verify, n) for n in LIMITS]
    subprocess.run(["cargo", "build", "--offline", "--release", "--locked", "-j", "2",
                    "--manifest-path", "experiments/snapshot/Cargo.toml", "--target-dir", temp / "target",
                    "--example", "runtime_digest"], cwd=root, check=True, timeout=420)
    binary = temp / "target/release/examples/runtime_digest"
    emit(dict(tree=tree, baseline=runtime.baseline(), input=target, queued=queue, queued_candidate=trial_queue,
              linux=platform.release(), python=platform.python_version(), cpus=len(os.sched_getaffinity(0)),
              nice=os.nice(0), sqlite=sqlite3.sqlite_version,
              rust=subprocess.check_output(["rustc", "-V"], text=True).strip(),
              binary_sha256=sha256(binary.read_bytes()).hexdigest()))

    # Use the original watch() and verify() paths. Only report that the start barrier has opened.
    watch, reconcile = soak.watch, soak.verify
    children = set()
    monitoring = {}

    def signal(rt, owner, issued, futures, pairs, jobs):
        emit("running")
        monitoring["start"] = tick()
        children.update(pid for pair in pairs for pid in pair)
        log = BytesIO()
        try:
            policy = ("candidate" if candidate else "standard") if product else options.observer
            with trial_meter(log, policy):
                return watch(rt, owner, issued, futures, pairs, jobs)
        except sqlite3.OperationalError:
            monitoring["watch_error"] = True
            monitoring["rows"] = [r for future in futures for r in future.result()[0]]
            raise
        finally:
            monitoring["retries"] = sum(x[3] for x in ROW.iter_unpack(log.getvalue()))

    def verify_rows(rt, owner, issued, rows, requests):
        monitoring["rows"] = rows
        return reconcile(rt, owner, issued, rows, requests)

    soak.watch, soak.verify = signal, verify_rows
    for i, mode, order in plan(options):
        if mode.removesuffix("-candidate") not in ("receiver", "together"):
            continue
        candidate = mode.endswith("-candidate")
        soak.init = partial(start_worker, product=product, candidate=candidate)
        for n in order:
            wait_for_host()
            children.clear()
            monitoring.clear()
            database = temp / f"{mode}-{i}-{n}.db"
            print(f"receiver {i+1} {mode} {n}", file=sys.stderr, flush=True)
            try:
                block = soak.block(runtime, root, database, design, target, binary,
                                   "rust-current" if product else "rust-15-medium", options.jobs, n)
            except (sqlite3.OperationalError, RuntimeError) as error:
                code = getattr(error, "sqlite_errorname", None)
                reason = error.args[0]
                if isinstance(reason, tuple):
                    reason = reason[0]
                if "start" not in monitoring or not (code == "SQLITE_BUSY" or
                                                       reason in ("ledger mismatch", "unexpected outcome")):
                    raise
                # Keep this block out of latency and throughput statistics. Do not retry a launch.
                end = tick()
                with closing(sqlite3.connect(database)) as db:
                    states = dict(db.execute("SELECT state,count(*) FROM launches GROUP BY state"))
                rows = monitoring["rows"]
                failures = [dict(locks=r["locks"], starts=r["starts"], error=r.get("db_error"),
                                 read_ms=[round(x, 3) for x in r.get("read_waits", [])],
                                 ms=round((r["end"]-r["start"])/1e6, 3))
                            for r in rows if r["reply"]["state"] == "reconcile"]
                emit(dict(span=[monitoring["start"], end], failed=code or reason,
                          ledger=states, expected=9 * options.jobs, series={},
                          watch_error=monitoring.get("watch_error", False), failures=failures,
                          retries=sum(r["retries"] for r in rows), observer_retries=monitoring["retries"],
                          read_retries=sum(r.get("read_retries", 0) for r in rows),
                          replies=Counter(r["reply"]["state"] for r in rows),
                          starts=sum(r["starts"] for r in rows)))
                continue
            rows, stats = block["rows"], soak.summary([block])
            if len(children) != 18 or any(Path(f"/proc/{p}").exists() for p in children):
                raise RuntimeError("receiver or resident still present")
            if len(rows) != 9 * options.jobs or stats["starts"] != stats["charges"]:
                raise RuntimeError("incomplete receiver trial")
            emit(dict(span=[min(r["submitted"] for r in rows), max(r["end"] for r in rows)],
                      states=stats["states"], starts=stats["starts"], charges=stats["charges"],
                      revoke=stats["revoke_states"], pre_revoked=stats["pre_revoked_held"],
                      retries=stats["retries"], observer_retries=monitoring["retries"],
                      read_retries=sum(r.get("read_retries", 0) for r in rows),
                      peak=block["admission"]["peak"],
                      cores=stats["mean_cpu_cores"], worker_exits=len(children),
                      pss_mib=[round(x / 1024, 2) for x in
                               (sum(block["idle"]), max(map(sum, block["pss"])), sum(block["after"]))],
                      series=dict(queue=[r["queue"]/1e6 for r in rows],
                                  in_slot=[(r["end"]-r["start"])/1e6 for r in rows],
                                  total=[(r["end"]-r["submitted"])/1e6 for r in rows],
                                  db=[r["wait"]/1e6 for r in rows], held=[r["held"]/1e6 for r in rows],
                                  read=[ms for r in rows for ms in r.get("read_waits", [])],
                                  withdrawal=[r["revoke"] for r in rows if "revoke" in r],
                                  response=[r["settle"] for r in rows if "settle" in r])))
    wait_for_host()
    if verify() != target:
        raise RuntimeError("reference changed")
    emit("finished")


def receive(proc):
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError(f"trial ended before its receipt ({proc.poll()})")
    return json.loads(line)


def signal(proc, command="run"):
    print(command, file=proc.stdin, flush=True)


def interval(seconds):
    start = tick()
    sleep(seconds)
    return start, tick()


def compact(row):
    from soak import stats
    series = row.pop("series")
    row["counts"] = {key: len(values) for key, values in series.items()}
    row["above_1s"] = {key: sum(value > 1000 for value in values) for key, values in series.items()}
    row["ms"] = {k: [s["p90"], s["max"]] if (s := stats(v)) else None for k, v in series.items()}
    return series


def windows_sample(rows, span):
    s = host_stats(rows, [span])
    return dict(cpu=s["cpu_percent"], memory=s["used_mib"]["max"] if s["used_mib"] else None,
                dwm=s["dwm_ms"]["p90"] if s["dwm_ms"] else None, missed=s["missed_ticks"],
                errors=s["flush_errors"], samples=s["samples"])


def triplet(options, root, directory, linux, reference, mode, order):
    """A fresh GUI ledger per triplet. Three stable stdio servers, then complete teardown."""
    stop = Event()
    kind = mode.removesuffix("-candidate")
    policy = "candidate" if kind != mode else "short" if mode == "short" else "standard"
    blocks = []
    with ThreadPoolExecutor(2) as pool:
        frames = pool.submit(observe, stop)
        snapshots = pool.submit(processes.sample, stop)
        try:
            before = interval(2)
            if snapshots.done():
                snapshots.result()
            with ExitStack() as stack:
                gui = None
                if kind != "receiver":
                    directory.mkdir()
                    args = [options.sdk, "-I", "-B", HERE / "machine_soak_relay.py", root, directory,
                            policy, "host", str(options.cpus),
                            str(options.relay_jobs), *map(str, order)]
                    gui = stack.enter_context(subprocess.Popen(args, cwd=directory, stdin=subprocess.PIPE,
                                                                stdout=subprocess.PIPE, encoding="ascii"))
                for n in order:
                    if gui:
                        header = receive(gui)
                        if not header["ready"] or header["baseline"] != reference or header["sdk"] != "1.29.0":
                            raise RuntimeError("wrong input or MCP SDK")
                    control = interval(1.5)
                    block = dict(limit=n, control=control)
                    if kind in ("receiver", "together"):
                        left = clock(linux)
                        signal(linux)
                        if receive(linux) != "running":
                            raise RuntimeError("missing start barrier")
                    if gui:
                        signal(gui)
                        data = receive(gui)
                        waits, service, total = zip(*data.pop("durations"))
                        data["series"] = dict(queue=waits, in_slot=service, total=total,
                                              db=data.pop("db_ms"), held=data.pop("held_ms"))
                        block["relay"] = data
                    if kind in ("receiver", "together"):
                        data = receive(linux)
                        right = clock(linux)
                        lo, hi = min(left[0], right[0]), max(left[1], right[1])
                        first, last = data["span"]
                        data["clock_width_ms"] = round((hi-lo)/1e6, 3)
                        data["span"] = first+hi, last+lo
                        data["elapsed_ms"] = round((last-first)/1e6, 3)
                        block["receiver"] = data
                    if gui:
                        signal(gui, "next")
                    blocks.append(block)
                if gui:
                    result = receive(gui)
                    if gui.wait(timeout=30) or result["received"] != len(order)*options.relay_jobs:
                        raise RuntimeError("incomplete relay trial")
            after = interval(2)
        finally:
            stop.set()
        total_memory, frames = frames.result()
        snapshots = snapshots.result()
    for block in blocks:
        block["control"] = windows_sample(frames, block["control"])
        if kind == "together":
            a, b = block["receiver"]["span"]
            c, d = block["relay"]["span"]
            block["overlap_ms"] = round(max(0, min(b, d) - max(a, c))/1e6, 3)
        for name in ("relay", "receiver"):
            if name not in block:
                continue
            row = block[name]
            span = row.pop("span")
            row.setdefault("elapsed_ms", round((span[1]-span[0])/1e6, 3))
            row["windows"] = windows_sample(frames, span)
            if "failed" not in row:
                row["series"]["dwm"] = [s[5] for s in frames
                                          if span[0] <= s[0] and s[1] <= span[1] and s[5] is not None]
            row["processes"] = processes.summarize(snapshots, before, span, after, gui.pid if gui else None)
            row["host_peak"] = processes.at_peak(snapshots, frames, span, gui.pid if gui else None)
    return dict(mode=mode, order=order, host_mib=total_memory, before=windows_sample(frames, before),
                after=windows_sample(frames, after), blocks=blocks, relay_checks=result if gui else None)


def runner_identity():
    return {p.name: sha256(p.read_text(encoding="utf8").encode()).hexdigest()
            for p in [Path(__file__), HERE / "machine_soak_process.py", HERE / "machine_soak_relay.py",
                      HERE / "machine_soak.py", HERE / "observe_runtime.py", HERE / "soak.py"]}


def run(options, temp):
    from soak import stats
    resolve = ["git", "rev-parse", "--verify", "--end-of-options", options.ref+"^{commit}"]
    commit = subprocess.check_output(resolve, cwd=ROOT, text=True).strip()
    root = temp / "source"
    tree = checkout(root, commit, False)
    cmd = ["wsl.exe", "-d", options.distro, "--exec", "nice", "-n", "10", "python3", "-B",
           Path(__file__).relative_to(ROOT).as_posix(), "--ref", commit, "--cpus", str(options.cpus),
           "--jobs", str(options.jobs), "--rounds", str(options.rounds), "--observer", options.observer,
           "--modes", *options.modes]
    results, pooled = [], defaultdict(lambda: defaultdict(list))
    current = runner_identity()
    start = datetime.now(timezone.utc).isoformat(timespec="seconds")
    with ExitStack() as stack:
        journal = stack.enter_context(options.progress.open("x", encoding="utf8")) if options.progress else None
        linux = stack.enter_context(subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.PIPE,
                                                     stdout=subprocess.PIPE, encoding="ascii"))
        metadata = receive(linux)
        if metadata["tree"] != tree:
            raise RuntimeError("not the same revision")
        if journal:
            print(json.dumps(dict(source=commit, metadata=metadata, scripts=current)), file=journal, flush=True)
        for i, mode, order in plan(options):
            print(f"round {i+1}: {mode} {order}", file=sys.stderr, flush=True)
            report = triplet(options, root, temp / f"{mode}-{i}", linux, metadata["baseline"], mode, order)
            if journal:
                print(json.dumps(report), file=journal, flush=True)
            for block in report["blocks"]:
                for name in ("relay", "receiver"):
                    if name in block:
                        dst = pooled[f"{mode}-{name}-{block['limit']}"]
                        for key, data in compact(block[name]).items():
                            dst[key].extend(data)
            results.append(report)
        signal(linux)
        if receive(linux) != "finished" or linux.wait(timeout=60):
            raise RuntimeError("failed to finish")
    if current != runner_identity():
        raise RuntimeError("runner changed during trial")
    return dict(source=commit, start_utc=start, runner_sha256_lf=current, metadata=metadata,
                windows=platform.version(), host_cpus=os.cpu_count(), relay_cpus=options.cpus,
                observer=options.observer,
                sdk="1.29.0", jobs_per_worker=options.jobs, relay_jobs=options.relay_jobs,
                screen_period_ms=PERIOD // 1_000_000, process_period_ms=round(processes.INTERVAL*1000),
                process_columns=processes.COLUMNS, latency_columns=["p90", "max"], runs=results,
                pooled_ms={group: {k: stats(v) for k, v in data.items()} for group, data in pooled.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument("--distro", default="Ubuntu-26.04")
    parser.add_argument("--sdk", type=Path)
    parser.add_argument("--jobs", type=int, default=36)
    parser.add_argument("--relay-jobs", type=int, default=36)
    parser.add_argument("--cpus", type=int, default=6)
    parser.add_argument("--observer", choices=("standard", "short", "paired"), default="standard",
                        help="paired compares native lock_step default and candidate across all participants")
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--modes", nargs="+", choices=MODES, default=MODES[:3])
    parser.add_argument("--out", type=Path)
    parser.add_argument("--progress", type=Path, help="optional new local JSONL file for completed triplets")
    args = parser.parse_args()
    if args.observer == "paired" and "short" in args.modes:
        parser.error("do not combine the earlier short-begin experiment with the paired comparison")
    if (min(args.rounds, args.jobs, args.cpus) < 1 or args.relay_jobs < 9 or args.relay_jobs % 6
            or len(set(args.modes)) != len(args.modes)):
        parser.error("positive workload, unique modes and relay jobs divisible by six required")
    if sys.platform == "linux":
        cache = Path.home() / ".cache"
        cache.mkdir(exist_ok=True)
        with TemporaryDirectory(prefix="uh-matrix-", dir=cache) as folder:
            os.environ["TMPDIR"] = folder
            worker(args, Path(folder))
    elif sys.platform == "win32" and args.sdk and args.out and not args.out.exists():
        args.sdk = args.sdk.resolve(strict=True)
        with TemporaryDirectory(prefix="uh-matrix-") as folder:
            result = run(args, Path(folder))
        with args.out.open("x", encoding="utf8", newline="\n") as out:
            print(json.dumps(result, ensure_ascii=True, separators=(",", ":")), file=out)
    else:
        parser.error("supply --sdk and an unused --out path on Windows")
