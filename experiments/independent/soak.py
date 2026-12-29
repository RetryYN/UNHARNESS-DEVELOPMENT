"""Continuous 3-project receiver load on a single disposable Linux ledger per block."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing, contextmanager
from hashlib import sha256
import json
from math import ceil
import multiprocessing as mp
import os
from pathlib import Path
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter_ns as tick, sleep

from observe_runtime import checkout


class Slots:
    """Experiment only. Each of the nine lanes can have at most one pending request."""
    def __init__(self, ctx, capacity):
        self.changed = ctx.Condition()
        self.sequence = ctx.Value("q", 0, lock=False)
        self.free = ctx.Value("q", capacity, lock=False)
        self.pending = ctx.Array("q", 9, lock=False)

    @contextmanager
    def occupy(self, *, timeout=45):
        with self.changed:
            self.sequence.value += 1
            ticket = self.sequence.value
            if not self.free.value or any(self.pending):
                index = self.pending[:].index(0)
                self.pending[index] = ticket
                try:
                    # A timed-out ticket must neither consume a future release nor
                    # give an earlier waiter a place while all slots are occupied.
                    def eligible():
                        return self.free.value > sum(0 < other < ticket for other in self.pending)
                    if not self.changed.wait_for(eligible, timeout=timeout):
                        raise TimeoutError("dispatch queue stalled")
                finally:
                    self.pending[index] = 0
            self.free.value -= 1
        try:
            yield
        finally:
            with self.changed:
                self.free.value += 1
                self.changed.notify_all()


def diagnostic_connect(probe):
    """Preserve the failed admission stage before dispatch reduces errors to reconcile."""
    class Observed(probe.Timed):
        def execute(self, sql, *params):
            try:
                return super().execute(sql, *params)
            except (sqlite3.Error, OSError) as error:
                if sql == "BEGIN IMMEDIATE":
                    probe.sample["db_error"] = ["BEGIN", getattr(error, "sqlite_errorname", type(error).__name__)]
                raise

    def connect(*args, **kwargs):
        try:
            return sqlite3.connect(*args, **kwargs, factory=Observed)
        except (sqlite3.Error, OSError) as error:
            probe.sample["db_error"] = ["connect", getattr(error, "sqlite_errorname", type(error).__name__)]
            raise
    return connect


def init(root, binary, target, ready, start, slots):
    global c, gate, admission
    sys.path.insert(0, str(root / "experiments/independent"))
    import contention as c
    # Synchronize only once per block. Each worker then dispatches at its own pace.
    c.init(root, Barrier(1), binary, target)
    c.Adapter.connect = staticmethod(diagnostic_connect(c))
    if binary is None:
        from fixed_digest import FixedDigest
        c.reference = FixedDigest()
    gate = start
    admission = slots
    ready.put((os.getpid(), c.resident._process.pid if c.resident else None))


def stream(job):
    db, mode, lane, jobs = job
    project = f"project-{lane//3}"
    gate.wait(timeout=45)
    rust = c.worker_clock() if c.worker_clock else 0
    rows = []
    for k in range(jobs):
        task = db, project, f"op-{lane%3}-{k}", mode
        if admission is None:
            rows.append(c.worker(task))
            continue
        cpu = c.cpu_ms()
        submitted = tick()
        with admission.occupy():
            entered = tick()
            row = c.worker(task)
        row.update(submitted=submitted, queue=entered-submitted, cpu=c.cpu_ms()-cpu)
        rows.append(row)
    return rows, (c.worker_clock()-rust)*1000 if c.worker_clock else 0


def memory(pairs):
    def pss(pid):
        data = Path(f"/proc/{pid}/smaps_rollup").read_text()
        return int(next(line.split()[1] for line in data.splitlines() if line.startswith("Pss:")))
    return [sum(pss(pid) for pid in group if pid) for group in zip(*pairs)]


def prepare(rt, db, plan, target, jobs):
    owner = rt.Control(db)
    issued = {}
    for i in range(3):
        for k in range(3*jobs+1):
            op = f"op-{k%3}-{k//3}" if k < 3*jobs else "blocked"
            run = f"run-{op}"
            t = rt.Ticket("lab", "local", f"project-{i}", "agent", op, run, rt.revision(plan),
                          target, "test", "assignment", op, "common")
            prior = [dict(plan=t.plan, run=run, step=step, id="s", start=x*3,
                          delivered=x*3+1, received=x*3+2)
                     for x, step in enumerate(("scope", "spec", "red", "build"))]
            owner.publish(t, plan, dict(plan=t.plan, run=run, as_of=20, attempts=prior,
                                        covered=list(plan["steps"]), target="test"))
            owner.register(t)
            owner.grant(t, enabled=True, expires=rt.now_ms()+300000)
            issued[t.namespace, op] = t
        owner.limit(t, 3*jobs)
        if owner.revoke(t) != 1:
            raise RuntimeError("pre-start revoke failed")
    return owner, issued


def watch(rt, owner, issued, futures, pairs, jobs):
    """Rotate revokes across projects during load. The host uses normal SQLite waits."""
    requests = {}
    samples = []
    started = next_sample = tick()
    next_revoke = started + 50_000_000
    with closing(sqlite3.connect(owner.path)) as db:
        while not all(f.done() for f in futures):
            if tick() >= next_sample:
                samples.append(memory(pairs))
                next_sample += 500_000_000
            if tick() >= next_revoke and len(requests) < 3*max(1, jobs//12):
                ns = json.dumps(["lab", "local", f"project-{len(requests)%3}"])
                rows = db.execute("SELECT op FROM launches WHERE ns=? AND state='running' "
                                  "ORDER BY started DESC", (ns,)).fetchall()
                key = next(((ns, op) for op, in rows if (ns, op) not in requests), None)
                if key:
                    begin = tick()
                    if owner.revoke(issued[key]) != 1:
                        raise RuntimeError("running revoke failed")
                    requests[key] = (begin, tick(), rt.now_ms())
                    next_revoke = tick() + 350_000_000
            sleep(.015)
    return requests, samples


def unrecorded(expected, before, rows):
    """Describe requests without a launch record. Keep it short: callers show only the end of stderr."""
    returned = {(json.dumps(["lab", "local", r["project"]]), r["op"]): r for r in rows}
    # A launch whose record disappeared is worse than one that never started. Show it first.
    started = {key for key, row in returned.items() if row["starts"]}
    missing = sorted(expected - before.keys(), key=lambda key: (key not in started, key))
    detail = []
    for ns, op in missing[:6]:
        row = returned.get((ns, op))
        seen = None if row is None else dict(
            state=row["reply"]["state"], reason=row["reply"].get("reason"), starts=row["starts"],
            locks=row["locks"], ms=round((row["end"]-row["start"])/1e6))
        if row and "db_error" in row:
            seen["db_error"] = row["db_error"]
        detail.append((json.loads(ns)[2], op, seen))
    return dict(expected=len(expected), returned=len(rows), missing=len(missing),
                started=len(started.intersection(missing)), extra=len(before.keys()-expected), first=detail)


def verify(rt, owner, issued, rows, requests):
    """Reconcile actual calls, durable receipts, replay and withdrawn grants."""
    expected = {(t.namespace, t.operation) for t in issued.values() if t.operation != "blocked"}
    with closing(sqlite3.connect(owner.path)) as db:
        def ledger():
            return {(ns, op): (state, code, res) for ns, op, state, code, res in
                    db.execute("SELECT ns,op,state,code,reservation FROM launches")}
        before = ledger()
        if before.keys() != expected or len(rows) != len(expected):
            raise RuntimeError(("ledger mismatch", unrecorded(expected, before, rows)))
        for row in rows:
            ns = json.dumps(["lab", "local", row["project"]])
            op = row["op"]
            reply = row["reply"]
            state = reply["state"]
            allowed = {"finished", "historical", "stopped"} if (ns, op) in requests else {"finished"}
            if (state not in allowed or row["starts"] != 1 or row["locks"] != 3
                    or before[ns, op] != (state, reply["code"], op)
                    or (state != "stopped" and reply["code"] != 0)):
                raise RuntimeError(("unexpected outcome", row))
            if (ns, op) in requests:
                # A request racing a normal completion can arrive after its final write.
                begin, end, confirmed = requests[ns, op]
                if state == "finished" and reply["finished"] > confirmed:
                    raise RuntimeError("finished after authority withdrawal")
                row["revoke"] = (end-begin)/1e6
                if state != "finished":
                    row["settle"] = (row["end"]-begin)/1e6
            expected.remove((ns, op))
        for t in issued.values():
            if t.operation != "blocked" and (t.namespace, t.operation) not in requests:
                continue
            client = rt.Receiver(owner.path, "lab", "local", t.project, "agent")
            replay = client.dispatch(t.operation)
            if t.operation == "blocked":
                if replay != {"state": "held", "reason": "authority"}:
                    raise RuntimeError("pre-start authority violation")
            elif replay != client.status(t.operation) or replay["state"] != before[t.namespace, t.operation][0]:
                raise RuntimeError("replay mismatch")
        if before != ledger() or expected:
            raise RuntimeError("replay consumed budget")


def block(rt, root, db, plan, target, binary, mode, jobs, limit=None):
    owner, issued = prepare(rt, db, plan, target, jobs)
    ctx = mp.get_context("spawn")
    ready, gate = ctx.Queue(), ctx.Barrier(10)
    slots = Slots(ctx, limit) if limit else None
    initargs = (root, binary if mode.startswith("rust-") else None, target, ready, gate, slots)
    with ProcessPoolExecutor(9, mp_context=ctx, initializer=init, initargs=initargs) as pool:
        futures = [pool.submit(stream, (db, mode, i, jobs)) for i in range(9)]
        pairs = [ready.get(timeout=30) for _ in futures]
        idle = memory(pairs)
        gate.wait(timeout=45)
        revoked, pss = watch(rt, owner, issued, futures, pairs, jobs)
        streams, rust = zip(*(f.result() for f in futures))
        after = memory(pairs)
    rows = [row for stream in streams for row in stream]
    verify(rt, owner, issued, rows, revoked)
    elapsed = (max(r["end"] for r in rows) - min(r.get("submitted", r["start"]) for r in rows))/1e9
    data = dict(rows=rows, seconds=elapsed, rust=sum(rust), pss=pss, idle=idle, after=after,
                lane_means=[sum(r["wait"] for r in s)/len(s)/1e6 for s in streams])
    if limit:
        events = [(r["start"], 1) for r in rows] + [(r["end"], -1) for r in rows]
        active = peak = 0
        for _, change in sorted(events):
            active += change
            peak = max(peak, active)
        if peak > limit:
            raise RuntimeError("admission limit exceeded")
        data["admission"] = dict(limit=limit, peak=peak, lane_mean_total_wait_ms=[
            round(sum(r["queue"]+r["wait"] for r in s)/len(s)/1e6, 3) for s in streams])
    return data


def stats(values):
    if not values:
        return None
    values = sorted(values)
    return {name: round(x, 3) for name, x in (
        ("p50", median(values)), ("p90", values[ceil(.9*len(values))-1]),
        ("p99", values[ceil(.99*len(values))-1]), ("max", values[-1]))}


def summary(blocks):
    rows = [r for b in blocks for r in b["rows"]]
    cpu = sum(r["cpu"] for r in rows)
    elapsed = sum(b["seconds"] for b in blocks)
    rust = sum(b["rust"] for b in blocks)
    projects = sorted({r["project"] for r in rows})
    waits = {p: stats([r["wait"]/1e6 for r in rows if r["project"] == p]) for p in projects}
    memory_samples = [v for b in blocks for v in b["pss"]]
    runs = [dict(seconds=round(b["seconds"], 3), idle_pss_kib=b["idle"],
                 end_pss_kib=b["after"], lane_mean_wait_ms=[round(x, 3) for x in b["lane_means"]],
                 cpu_ms_per_job=round(sum(r["cpu"] for r in b["rows"])/len(b["rows"]), 3))
            for b in blocks]
    extra = {}
    if "submitted" in rows[0]:
        for run, b in zip(runs, blocks):
            run.update(b["admission"])
        extra = dict(queue_ms=stats([r["queue"]/1e6 for r in rows]),
                     submitted_to_reply_ms=stats([(r["end"]-r["submitted"])/1e6 for r in rows]),
                     total_wait_ms=stats([(r["wait"]+r["queue"])/1e6 for r in rows]),
                     project_total_wait_ms={
                         p: stats([(r["wait"]+r["queue"])/1e6 for r in rows if r["project"] == p])
                         for p in projects})
    return dict(blocks=runs, jobs=len(rows), seconds=round(elapsed, 3), **extra,
                dispatches_per_second=round(len(rows)/elapsed, 3),
                states=Counter(r["reply"]["state"] for r in rows),
                starts=sum(r["starts"] for r in rows), charges=len(rows),
                cpu_ms_per_job=round(cpu/len(rows), 3), rust_ms_per_job=round(rust/len(rows), 3),
                mean_cpu_cores=round(cpu/1000/elapsed, 3), retries=sum(r["retries"] for r in rows),
                elapsed_ms=stats([(r["end"]-r["start"])/1e6 for r in rows]),
                wait_ms=stats([r["wait"]/1e6 for r in rows]), project_wait_ms=waits,
                revoke_states=Counter(r["reply"]["state"] for r in rows if "revoke" in r),
                revoke_ms=stats([r["revoke"] for r in rows if "revoke" in r]),
                settle_ms=stats([r["settle"] for r in rows if "settle" in r]),
                pre_revoked_held=3*len(blocks), samples=len(memory_samples),
                python_pss_kib=stats([p for p, r in memory_samples]),
                rust_pss_kib=stats([r for p, r in memory_samples]))


def main(args):
    binary = args.binary.resolve(strict=True) if args.binary else None
    with TemporaryDirectory(prefix="soak-") as temp:
        folder = Path(temp)
        root = folder / "src"
        tree = checkout(root, args.ref, False, repo=getattr(args, "repo", None))
        sys.path.insert(0, str(root / "unharness"))
        import runtime
        from fixed_digest import FixedDigest
        from process_plan import compile_plan
        plan = compile_plan(json.loads((root / "docs/design/examples/local.json").read_text()))
        target = FixedDigest()()
        if not target:
            raise RuntimeError("missing reference")
        limits = {f"rust-{n}-medium": n for n in (9, 6, 5)} if args.admission else {}
        modes = list(limits) or ["current"] + (["rust-current", "rust-short", "rust-medium"] if binary else [])
        order = [modes if i%2 == 0 else modes[::-1] for i in range(args.rounds)]
        measured = {mode: [] for mode in modes}
        for i, names in enumerate(order):
            for mode in names:
                print(f"block {i+1}: {mode}", file=sys.stderr, flush=True)
                data = block(runtime, root, folder/f"{mode}-{i}.db", plan, target,
                             binary, mode, args.jobs, limits.get(mode))
                measured[mode].append(data)
        if FixedDigest()() != target:
            raise RuntimeError("input changed")
        return dict(tree=tree, input=target, python=sys.version.split()[0],
                    sqlite=sqlite3.sqlite_version, kernel=os.uname().release,
                    binary_sha256=sha256(binary.read_bytes()).hexdigest() if binary else None,
                    workers=9, projects=3, jobs_per_worker=args.jobs, order=order,
                    measurements={mode: summary(blocks) for mode, blocks in measured.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, help="source Git repository for --ref")
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument("--binary", type=Path, help="trusted Rust release build for the same revision")
    parser.add_argument("--admission", action="store_true", help="compare 9/6/5 dispatch slots with Rust and 15ms")
    parser.add_argument("--jobs", type=int, default=36)
    parser.add_argument("--rounds", type=int, default=2)
    options = parser.parse_args()
    if options.admission and not options.binary:
        parser.error("--admission requires --binary")
    if sys.platform != "linux" or min(options.jobs, options.rounds) < 1:
        parser.error("positive block size and round count on Linux required")
    print(json.dumps(main(options), indent=2))
