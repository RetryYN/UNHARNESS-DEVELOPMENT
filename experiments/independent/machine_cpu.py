"""One-PC experiment. Only the disposable WSL process tree gets an affinity mask."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from functools import partial
from hashlib import sha256
from math import ceil, isfinite
import multiprocessing as mp
import os
from pathlib import Path
import json
import platform
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter_ns as tick, sleep

import machine_soak_matrix as matrix
import machine_soak_process as processes
from machine_soak import ROOT, PERIOD, checkout, clock, emit, observe, wait_for_host


WIDTH = 6
LANES = 9
CPUS = (4, 6, 8)
GPU = ("utilization.gpu", "memory.used", "memory.total", "temperature.gpu", "power.draw",
       "clocks.current.graphics")
IO = ("rchar", "wchar", "read_bytes", "write_bytes")


def rotations():
    for i in range(len(CPUS)):
        yield from CPUS[i:] + CPUS[:i]


def stats(values):
    data = sorted(x for x in values if x is not None)
    if not data:
        return None
    return dict(n=len(data), mean=round(sum(data)/len(data), 3),
                p95=round(data[ceil(.95*len(data))-1], 3), peak=round(data[-1], 3))


class OrderedSlots:
    """Admit the same (round, lane) sequence for each CPU mask. OS scheduling still varies."""
    def __init__(self, ctx):
        self.condition = ctx.Condition()
        self.next = ctx.Value("i", 0, lock=False)
        self.active = ctx.Value("i", 0, lock=False)
        self.peak = ctx.Value("i", 0, lock=False)
        self.ticket = None  # local to each spawned lane

    @contextmanager
    def occupy(self):
        with self.condition:
            if not self.condition.wait_for(lambda: self.next.value == self.ticket
                                           and self.active.value < WIDTH, timeout=45):
                raise TimeoutError("fixed admission order stalled")
            self.active.value += 1
            self.next.value += 1
            self.ticket += LANES
            self.peak.value = max(self.peak.value, self.active.value)
            self.condition.notify_all()
        try:
            yield
        finally:
            with self.condition:
                self.active.value -= 1
                self.condition.notify_all()


def worker_lane(job):
    import soak
    soak.admission.ticket = job[2]
    return soak.stream(job)


def traffic(pairs):
    result = Counter()
    for pair in pairs:
        for pid in pair:
            data = dict(line.split(": ") for line in Path(f"/proc/{pid}/io").read_text().splitlines())
            result.update({key: int(data[key]) for key in IO})
    return result


def compare(rows, entries):
    """Count only confirmed, unique replies before reporting throughput."""
    requests = [(r["project"], r["op"]) for r in rows]
    frequency = Counter(requests)
    accepted = []
    for key, r in zip(requests, rows):
        if (frequency[key] == 1 and r["starts"] == 1 and r["reply"]["state"] == "finished"
                and r["reply"]["code"] == 0 and entries.get(key) == ("finished", 0, key[1])):
            accepted.append(r)
    return dict(unique=len(accepted),
                within_1s=sum((r["end"] - r["submitted"]) <= 1_000_000_000 for r in accepted),
                duplicate_ids=len(rows)-len(frequency),
                extra_starts=sum(max(0, r["starts"]-1) for r in rows),
                reconcile=sum(r["reply"]["state"] == "reconcile" for r in rows),
                unsettled=sum(v[0] in ("claimed", "running") for v in entries.values()))


def exercise(rt, soak, root, db, design, target, binary, jobs, mask):
    owner, issued = soak.prepare(rt, db, design, target, jobs)
    ctx = mp.get_context("spawn")
    ready, gate, slots = ctx.Queue(), ctx.Barrier(LANES + 1), OrderedSlots(ctx)
    start = partial(matrix.start_worker, product=True, candidate=False)
    args = (root, binary, target, ready, gate, slots)
    with ProcessPoolExecutor(LANES, mp_context=ctx, initializer=start, initargs=args) as pool:
        futures = [pool.submit(worker_lane, (db, "rust-current", lane, jobs)) for lane in range(LANES)]
        pairs = [ready.get(timeout=30) for _ in futures]
        if not all(os.sched_getaffinity(pid) == mask for pair in pairs for pid in pair):
            raise RuntimeError("child affinity differs")
        before = traffic(pairs)
        memory = [sum(soak.memory(pairs))/1024]
        gate.wait(timeout=45)
        while not all(f.done() for f in futures):
            memory.append(sum(soak.memory(pairs))/1024)
            sleep(.25)
        data, rust = zip(*(f.result() for f in futures))
        after = traffic(pairs)
    if (slots.next.value != jobs * LANES or slots.active.value != 0
            or any(Path(f"/proc/{pid}").exists() for pair in pairs for pid in pair)):
        raise RuntimeError("incomplete release")
    rows = [r for stream in data for r in stream]
    with closing(sqlite3.connect(db)) as con:
        entries = {(json.loads(ns)[2], op): (state, code, reservation)
                   for ns, op, state, code, reservation in con.execute(
                       "SELECT ns,op,state,code,reservation FROM launches")}
        charges = con.execute("SELECT count(pool) FROM launches").fetchone()[0]
    result = compare(rows, entries)
    try:
        soak.verify(rt, owner, issued, rows, {})
        result["verified"] = result["unique"] == charges == LANES * jobs
    except RuntimeError as exc:
        if (exc.args[0] if isinstance(exc.args[0], str) else exc.args[0][0]) not in (
                "ledger mismatch", "unexpected outcome"):
            raise
        result["verified"] = False
    a, b = min(r["submitted"] for r in rows), max(r["end"] for r in rows)
    seconds = (b-a)/1e9
    return dict(result, span=[a, b], cpu_limit=len(mask), slot_peak=slots.peak.value,
                expected=LANES * jobs, starts=sum(r["starts"] for r in rows), charges=charges,
                all_seconds=round(seconds, 4), received_per_second=round(result["unique"]/seconds, 3),
                pss_mib=stats(memory), worker_cores=round(sum(r["cpu"] for r in rows)/1000/seconds, 3),
                resident_cpu_ms=round(sum(rust), 3), io={k: after[k]-before[k] for k in IO}, verified_affinity=len(pairs)*2, remaining=0,
                db_ms=stats(r["wait"]/1e6 for r in rows), queue_ms=stats(r["queue"]/1e6 for r in rows),
                total_ms=stats((r["end"]-r["submitted"])/1e6 for r in rows),
                retries=sum(r["retries"]+r.get("read_retries", 0) for r in rows))


def linux(args):
    allowed = sorted(os.sched_getaffinity(0))
    if len(allowed) < max(CPUS):
        raise RuntimeError("not enough CPU slots for this comparison")
    cache = Path.home() / ".cache"
    cache.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="uh-cpu-", dir=cache) as tmp:
        folder = Path(tmp)
        root = folder / "source"
        tree = checkout(root, args.ref, False)
        os.chdir(root)
        sys.path[:0] = [str(root / "experiments/independent"), str(root / "unharness")]
        import runtime
        import soak
        from fixed_digest import FixedDigest
        from process_plan import compile_plan
        design = compile_plan(json.loads((root / "docs/design/examples/local.json").read_text()))
        target = FixedDigest()()
        if not target:
            raise RuntimeError("missing input")
        subprocess.run(["cargo", "build", "--release", "--locked", "--offline", "-j", "2",
                        "--manifest-path", "experiments/snapshot/Cargo.toml", "--target-dir", folder / "build",
                        "--example", "runtime_digest"], check=True, timeout=420)
        binary = folder / "build/release/examples/runtime_digest"
        emit(dict(tree=tree, input=target, baseline=runtime.baseline(), nice=os.nice(0),
                  available=len(allowed), kernel=platform.release(), python=platform.python_version(),
                  sqlite=sqlite3.sqlite_version, binary=sha256(binary.read_bytes()).hexdigest()))
        try:
            for i, n in enumerate(rotations()):
                wait_for_host()
                mask = set(allowed[:n])
                os.sched_setaffinity(0, mask)
                result = exercise(runtime, soak, root, folder/f"{i}.db", design, target, binary, args.jobs, mask)
                os.sched_setaffinity(0, allowed)
                if os.sched_getaffinity(0) != set(allowed):
                    raise RuntimeError("affinity not restored")
                emit(result)
        finally:
            os.sched_setaffinity(0, allowed)
        wait_for_host()
        if FixedDigest()() != target:
            raise RuntimeError("input changed")
        emit("finished")


def io_mib(samples, span):
    """Delta raw cumulative I/O only within consecutive observations of the same process."""
    groups = [processes.group(row, None) for a, b, row in samples if span[0] <= a and b <= span[1]]
    result = {}
    for group in processes.GROUPS:
        observed = []
        for previous, current in zip(groups, groups[1:]):
            prev, cur = previous[group], current[group]
            for key in prev.keys() & cur.keys():
                x, y = prev[key][3:], cur[key][3:]
                if len(x) == len(y) == 2 and all(a is not None and b is not None and b >= a
                                                for a, b in zip(x, y)):
                    observed.append((y[0]-x[0], y[1]-x[1]))
        result[group] = [round(sum(col)/2**20, 3) for col in zip(*observed)] if observed else None
    return result


def parse_gpu(line):
    parts = line.strip().split(",")
    if len(parts) != len(GPU):
        raise ValueError("unexpected GPU counter count")
    counters = {}
    for name, raw in zip(GPU, parts):
        try:
            n = float(raw)
        except ValueError:
            n = None
        counters[name] = n if n is not None and isfinite(n) and n >= 0 else None
    return counters


def gpu_samples(stop):
    tool = shutil.which("nvidia-smi.exe")
    if not tool:
        return []
    rows = []
    while not stop.is_set():
        t = tick()
        try:
            info = subprocess.run([tool, "-i", "0", "--query-gpu=" + ",".join(GPU),
                                   "--format=csv,noheader,nounits"], capture_output=True, check=True,
                                  creationflags=subprocess.CREATE_NO_WINDOW, timeout=2, text=True)
            values = parse_gpu(info.stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            values = {}
        rows.append((t, tick(), values))
        stop.wait(max(.05, 1-(tick()-t)/1e9))
    return rows


def select_gpu(samples, span):
    selected = [(a, b, s) for a, b, s in samples if span[0] <= a and b <= span[1]]
    return dict(samples=len(selected), missing=sum(not s for _, _, s in selected),
                call_ms=stats((b-a)/1e6 for a, b, _ in selected),
                fields={name: stats(s.get(name) for _, _, s in selected) for name in GPU})


def window(frames, span):
    result = matrix.windows_sample(frames, span)
    result["dwm_ms"] = stats(s[5] for s in frames if span[0] <= s[0] and s[1] <= span[1])
    return result


def sample(proc):
    stop = Event()
    with ThreadPoolExecutor(3) as pool:
        desktop = pool.submit(observe, stop)
        groups = pool.submit(processes.sample, stop, with_io=True)
        gpu = pool.submit(gpu_samples, stop)
        try:
            before = matrix.interval(2)
            if groups.done():
                groups.result()
            left = clock(proc)
            matrix.signal(proc)
            data = matrix.receive(proc)
            right = clock(proc)
            after = matrix.interval(2)
        finally:
            stop.set()
        memory, frames = desktop.result()
        raw, sensors = groups.result(), gpu.result()
    lo, hi = min(left[0], right[0]), max(left[1], right[1])
    first, last = data.pop("span")
    span = first+hi, last+lo
    used = window(frames, span)
    data.update(clock_width_ms=round((hi-lo)/1e6, 3), total_mib=memory, before=window(frames, before),
                during=used, after=window(frames, after), gpu=select_gpu(sensors, span),
                processes=processes.summarize(raw, before, span, after, None),
                io_read_write_mib=io_mib(raw, span))
    return data


def runner_id():
    return matrix.runner_identity() | {Path(__file__).name: sha256(
        Path(__file__).read_text(encoding="utf8").encode()).hexdigest()}


def windows(args):
    revision = subprocess.check_output(["git", "rev-parse", "--verify", "--end-of-options",
                                        args.ref+"^{commit}"], cwd=ROOT, text=True).strip()
    tree = subprocess.check_output(["git", "rev-parse", revision+"^{tree}"], cwd=ROOT, text=True).strip()
    initial = runner_id()
    cmd = ["wsl.exe", "-d", args.distro, "--exec", "nice", "-n", "10", "python3", "-B",
           Path(__file__).relative_to(ROOT).as_posix(), "--ref", revision, "--jobs", str(args.jobs)]
    start = datetime.now(timezone.utc).isoformat(timespec="seconds")
    blocks = []
    with subprocess.Popen(cmd, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="ascii") as proc:
        header = matrix.receive(proc)
        if header["tree"] != tree:
            raise RuntimeError("different source")
        for i, n in enumerate(rotations()):
            print(f"round {1+i//3}, {n} CPUs, {WIDTH} slots", file=sys.stderr, flush=True)
            data = sample(proc)
            if n != data["cpu_limit"]:
                raise RuntimeError("different CPU assignment")
            blocks.append(data)
        matrix.signal(proc)
        if matrix.receive(proc) != "finished" or proc.wait(timeout=30):
            raise RuntimeError("incomplete worker teardown")
    if runner_id() != initial:
        raise RuntimeError("changed runner")
    return dict(source=revision, start_utc=start, runner_sha256_lf=initial, machine=header,
                windows=platform.version(), host_cpus=os.cpu_count(), jobs_per_lane=args.jobs, slots=WIDTH,
                sample_ms=PERIOD//1_000_000, process_ms=round(processes.INTERVAL*1000),
                process_columns=processes.COLUMNS, blocks=blocks)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--distro", default="Ubuntu-26.04")
    parser.add_argument("--jobs", type=int, default=36)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.jobs < 1:
        parser.error("positive job count required")
    if sys.platform == "linux":
        linux(args)
    elif sys.platform == "win32" and args.out and not args.out.exists():
        report = windows(args)
        with args.out.open("x", encoding="utf8", newline="\n") as f:
            print(json.dumps(report, separators=(",", ":")), file=f)
    else:
        parser.error("use Windows and an unused --out file")
