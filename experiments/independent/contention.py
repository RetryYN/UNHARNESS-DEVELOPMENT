"""AT-09/11/32. Same local SQLite file, three projects, nine independent processes.
Only the initial BEGIN IMMEDIATE wait policy varies. Run in a fresh interpreter.
"""
import argparse
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
import json
import math
import platform
import multiprocessing as mp
from pathlib import Path
import sqlite3
from statistics import median
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns as tick

from observe_runtime import checkout


def short_begin(db, interval=5):
    """Bound retries to BUSY before a write transaction. Never retry the body or commit."""
    if interval not in (5, 15):
        raise ValueError("expected a tested admission interval")
    # Bypass the measurement wrapper only inside its own dispatch method.
    execute = super(Timed, db).execute if isinstance(db, Timed) else db.execute
    budget = execute("PRAGMA busy_timeout").fetchone()[0]
    until = tick() + budget * 1_000_000
    retries = 0
    try:
        while True:
            left = max(0, (until - tick()) // 1_000_000)
            execute(f"PRAGMA busy_timeout={min(interval, left)}")
            try:
                return execute("BEGIN IMMEDIATE"), retries
            except sqlite3.OperationalError as err:
                if (err.sqlite_errorcode != sqlite3.SQLITE_BUSY or db.in_transaction
                        or left <= interval or tick() >= until):
                    raise
                retries += 1
    finally:
        execute(f"PRAGMA busy_timeout={budget}")


class Timed(sqlite3.Connection):
    acquired = None
    waiting = None

    def execute(self, sql, *args):
        if sql != "BEGIN IMMEDIATE":
            return super().execute(sql, *args)
        # A caller may repeat a busy BEGIN on this connection. Count from the first attempt.
        if self.waiting is None and not self.in_transaction:
            self.waiting = tick()
        if sample["mode"].endswith(("short", "medium")):
            cursor, retried = short_begin(self, 5 if sample["mode"].endswith("short") else 15)
            sample["retries"] += retried
        else:
            cursor = super().execute(sql, *args)
        self.acquired = tick()
        sample["wait"] += self.acquired - self.waiting
        self.waiting = None
        return cursor

    def __exit__(self, *exc):
        try:
            return super().__exit__(*exc)
        finally:
            # An abandoned attempt must not lengthen a later wait on this connection.
            self.waiting = None
            if self.acquired is not None:
                sample["held"] += tick() - self.acquired
                sample["locks"] += 1
                self.acquired = None


class Adapter:
    """Replace the connection factory in a private worker only."""
    Error, Row = sqlite3.Error, sqlite3.Row

    @staticmethod
    def connect(*args, **kwargs):
        return sqlite3.connect(*args, **kwargs, factory=Timed)


def init(root, gate, binary, expected):
    global rt, barrier, sample, reference, resident, worker_clock
    sys.path.insert(0, str(root / "unharness"))
    import runtime as rt
    rt.sqlite3 = Adapter
    barrier = gate
    sample = {}
    resident, worker_clock = None, None
    reference = rt.baseline
    if binary:
        import ctypes
        from time import clock_gettime
        from fixed_digest import ResidentDigest, FixedDigest
        from multiprocessing.util import Finalize
        reference = FixedDigest()
        resident = ResidentDigest(binary, expected=expected, workers=2)
        resident.__enter__()
        Finalize(None, resident.__exit__, args=(None, None, None), exitpriority=10)
        require(resident() == expected, "resident initialization failed")
        # A live child is absent from RUSAGE_CHILDREN. Read its process clock
        # (all threads) through the Linux clock API, independent of the ledger.
        cid = ctypes.c_int()
        status = ctypes.CDLL(None).clock_getcpuclockid(resident._process.pid, ctypes.byref(cid))
        require(status == 0, "unable to read worker CPU")
        worker_clock = lambda: clock_gettime(cid.value)

    def observer(event, args):
        if event == "subprocess.Popen" and "tools/check_vmodel_docs.py" in args[1]:
            sample["starts"] += 1

    sys.addaudithook(observer)


def cpu_ms():
    if sys.platform == "win32":
        from time import process_time
        return process_time() * 1000  # Process only. Controls do not use CPU as a verdict.
    import resource
    own, kids = (resource.getrusage(i) for i in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN))
    return (own.ru_utime+own.ru_stime+kids.ru_utime+kids.ru_stime+
            (worker_clock() if worker_clock else 0))*1000


def worker(job):
    db, project, op, mode = job
    sample.clear()
    sample.update(mode=mode, wait=0, held=0, verify=0, starts=0, retries=0, locks=0)

    def check():
        started = tick()
        value = resident() if mode.startswith("rust-") else reference()
        sample["verify"] += tick() - started
        return value

    client = rt.Receiver(db, "lab", "local", project, "agent", verify=check)
    barrier.wait(timeout=45)
    start, cpu = tick(), cpu_ms()
    reply = client.dispatch(op)
    sample.update(start=start, end=tick(), cpu=cpu_ms()-cpu, project=project, op=op, reply=reply)
    return sample.copy()


def require(ok, detail):
    if not ok:
        raise RuntimeError(detail)


def trial(rt, pool, db, plan, target, mode, controls=False):
    owner = rt.Control(db)
    jobs, issued = [], {}
    for i in range(3):
        name = f"project-{i}"
        for j in range(3):
            # Same operation, reservation and run IDs across isolated projects.
            op = "op-0" if controls and i == 0 and j == 1 else f"op-{j}"
            jobs.append((db, name, op, mode))
            if (name, op) in issued:
                continue
            run = "run-" + op
            t = rt.Ticket("lab", "local", name, "agent", op, run, rt.revision(plan),
                          target, "test", "assignment", op, "common")
            prior = [dict(plan=t.plan, run=run, step=k, id="s", start=x*3,
                          delivered=x*3+1, received=x*3+2)
                     for x, k in enumerate(("scope", "spec", "red", "build"))]
            owner.publish(t, plan, dict(plan=t.plan, run=run, as_of=20, attempts=prior,
                                       covered=list(plan["steps"]), target="test"))
            owner.register(t)
            owner.grant(t, enabled=True, expires=rt.now_ms()+120000)
            owner.limit(t, 1 if controls else 3)
            issued[name, op] = t
    if controls:
        for (project, op), t in issued.items():
            if project == "project-2":
                require(owner.revoke(t) == 1, "revoke failed")
            elif project == "project-1" and op != "op-0":
                owner.set_history(t, readable=False)
    result = list(pool.map(worker, jobs))
    starts, charges = [], []
    with closing(sqlite3.connect(db)) as reader:
        for i in range(3):
            name = f"project-{i}"
            rows = [r for r in result if r["project"] == name]
            starts.append(sum(r["starts"] for r in rows))
            ns = issued[name, "op-0"].namespace
            entries = reader.execute("SELECT op,state,code FROM launches WHERE ns=?", (ns,)).fetchall()
            charges.append(len(entries))
            require(all(state == "finished" and code == 0 for op, state, code in entries), entries)
            if controls and i == 1:
                require([r["reply"]["state"] for r in rows] == ["finished","not_found","not_found"], rows)
    if controls:
        revoked = sum(r["project"] == "project-2" and r["reply"].get("reason") == "authority" for r in result)
        require(starts == charges == [1, 1, 0] and revoked == 3, result)
        return dict(starts=starts, charges=charges, revoked=revoked, isolated=True)
    require(starts == charges == [3, 3, 3] and all(r["reply"]["state"] == "finished"
            and r["reply"]["code"] == 0 and r["locks"] == 3 for r in result), result)
    return dict(batch=(max(r["end"] for r in result)-min(r["start"] for r in result))/1e6,
                cpu=sum(r["cpu"] for r in result), retries=sum(r["retries"] for r in result),
                elapsed=[(r["end"]-r["start"])/1e6 for r in result],
                **{k: [r[k]/1e6 for r in result] for k in ("wait", "held", "verify")})


def summarize(data):
    def stats(values):
        return [round(median(values), 3), round(sorted(values)[math.ceil(.90*len(values))-1], 3)]

    out = {k: stats([row[k] for row in data]) for k in ("batch", "cpu", "retries")}
    out.update({k: stats([v for row in data for v in row[k]]) for k in ("elapsed", "wait", "held", "verify")})
    out["batches"] = [round(row["batch"], 3) for row in data]
    out["jobs"] = 9*len(data)
    return out


def main(args):
    with TemporaryDirectory(prefix="contention-") as temp:
        folder = Path(temp)
        root = folder / "src"
        tree = checkout(root, args.ref, args.worktree, repo=getattr(args, "repo", None))
        sys.path.insert(0, str(root / "unharness"))
        import runtime
        from process_plan import compile_plan
        plan = compile_plan(json.loads((root / "docs/design/examples/local.json").read_text()))
        if args.binary:
            from fixed_digest import FixedDigest
            args.binary = args.binary.resolve(strict=True)
            verify = FixedDigest()
        else:
            verify = runtime.baseline
        target = verify()
        require(target, "incomplete reference")
        result = dict(tree=tree, input=target, sqlite=sqlite3.sqlite_version,
                      python=sys.version.split()[0], os=platform.system(), workers=9, controls={})
        ctx = mp.get_context("spawn")
        modes = ("current", "short", "medium")
        if args.binary:
            modes += tuple("rust-"+k for k in modes)
        initargs = (root, ctx.Barrier(9), args.binary, target)
        with ProcessPoolExecutor(9, mp_context=ctx, initializer=init, initargs=initargs) as pool:
            for mode in modes:
                result["controls"][mode] = trial(runtime, pool, folder/f"{mode}-controls.db",
                                                  plan, target, mode, True)
            if not args.controls_only:
                timed = {name: [] for name in modes}
                for i in range(-1, args.rounds):
                    offset = i % len(modes)
                    for name in modes[offset:] + modes[:offset]:
                        row = trial(runtime, pool, folder/f"{name}-{i}.db", plan, target, name)
                        if i >= 0:
                            timed[name].append(row)
                result["measurements"] = {name: summarize(rows) for name, rows in timed.items()}
                result["wins_vs_current"] = {
                    k: sum(b["batch"] < a["batch"] for a, b in zip(timed["current"], rows))
                    for k, rows in timed.items() if k != "current"}
        require(target == verify(), "modified input")
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, help="optional trusted Linux Rust digest binary")
    parser.add_argument("--rounds", type=int, default=12)
    parser.add_argument("--controls-only", action="store_true")
    parser.add_argument("--repo", type=Path, help="source Git repository for --ref")
    parser.add_argument("--ref", default="HEAD")
    parser.add_argument("--worktree", action="store_true")
    opts = parser.parse_args()
    if opts.binary and sys.platform != "linux":
        parser.error("the optional resident trial requires Linux CPU clocks")
    if opts.rounds < 1:
        parser.error("need at least one round")
    print(json.dumps(main(opts), indent=2))
