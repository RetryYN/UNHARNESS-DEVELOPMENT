"""Block transaction entry after a durable claim or real child exit with a SQLite writer."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
import platform
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import patch

from observe_runtime import checkout


def exercise(rt, soak, path, plan, short, *, before_start=False):
    _, issued = soak.prepare(rt, path, plan, rt.baseline(), 1)
    task = next(iter(issued.values()))
    ready, locked, returned_to_host = Event(), Event(), Event()
    attempts, busy = [], []

    def compete():
        ready.set()
        if not locked.wait(timeout=5):
            raise RuntimeError("missing competing writer")

    def hold():
        if not ready.wait(timeout=10):
            raise RuntimeError("receiver did not reach the selected boundary")
        with closing(sqlite3.connect(path, isolation_level=None)) as writer, writer:
            writer.execute("BEGIN IMMEDIATE")
            start = monotonic()
            if before_start:
                claim = writer.execute("SELECT state,started,finished,code FROM launches").fetchall()
                if claim != [("claimed", None, None, None)]:
                    raise RuntimeError("missing committed claim")
            locked.set()
            sleep(3.3)
            # A native wait can overshoot its nominal timeout on Windows.
            # Keep the competitor through the first result, with a finite bound.
            if not returned_to_host.wait(timeout=5):
                raise RuntimeError("receiver did not return while the other writer held the lock")
        return round((monotonic() - start) * 1000, 2)

    class Client(rt.Receiver):
        def _wait(self, child, ticket):
            result = super()._wait(child, ticket)
            if result != (0, "finished") or child.returncode != 0:
                raise RuntimeError("unexpected child result")
            if not before_start:
                compete()
            return result

    class Recorder(sqlite3.Connection):
        def __exit__(self, *exc):
            result = super().__exit__(*exc)
            if before_start and not ready.is_set() and exc[0] is None and self.total_changes:
                compete()
            return result

        def execute(self, sql, *args):
            if sql != "BEGIN IMMEDIATE" or not locked.is_set():
                return super().execute(sql, *args)
            attempts.append(monotonic())
            try:
                return super().execute(sql, *args)
            except sqlite3.OperationalError as exc:
                busy.append(exc.sqlite_errorname)
                raise

    driver = SimpleNamespace(**vars(sqlite3))
    driver.connect = partial(sqlite3.connect, factory=Recorder)
    client = Client(path, task.tenant, task.contract, task.project, task.actor)
    with (ThreadPoolExecutor(1) as pool, patch.object(rt, "sqlite3", driver),
          patch.object(rt, "lock_step", partial(rt.lock_step, short=short)),
          patch.object(rt.subprocess, "Popen", wraps=rt.subprocess.Popen) as launches):
        holder = pool.submit(hold)
        try:
            answer = client.dispatch(task.operation)
            returned = monotonic()
        finally:
            returned_to_host.set()
        held_ms = holder.result(timeout=5)
        locked.clear()
        starts = launches.call_count
        receipt = client.status(task.operation)
        other = rt.Receiver(path, task.tenant, task.contract, task.project, task.actor)
        foreign = other.dispatch(task.operation)
        replay = client.dispatch(task.operation)
        final = other.status(task.operation)
        repeated = client.dispatch(task.operation)
        extra = launches.call_count - starts
    with closing(sqlite3.connect(path)) as db:
        rows, charged, state, code = db.execute("SELECT count(*),count(pool),state,code FROM launches").fetchone()
    outcomes = ({("claimed", None, 1), ("unused", None, 0)} if before_start
                else {("running", None, 1), ("finished", 0, 1)})
    if (not attempts or set(busy) != {"SQLITE_BUSY"} or starts != int(not before_start) or rows != 1 or extra != 0
            or receipt["state"] != ("claimed" if before_start else "running")
            or foreign != receipt or answer["state"] != "reconcile"
            or final != replay or repeated != final or state != final["state"]
            or (state, code, charged) not in outcomes):
        raise RuntimeError("inconsistent finalization evidence", dict(
            before_start=before_start, short=short, attempts=len(attempts), busy=sorted(set(busy)),
            starts=starts, extra=extra, rows=rows, charged=charged, state=state, code=code,
            answer=answer, receipt=receipt, foreign=foreign, replay=replay, final=final, repeated=repeated))
    return dict(short=short, min_hold_ms=3300, hold_ms=held_ms, attempts=len(attempts), busy=len(busy),
                elapsed_ms=round((returned-attempts[0])*1000, 2), observed_child_code=None if before_start else 0,
                reply=answer["state"], before=receipt["state"], other_receiver=foreign["state"],
                ledger=state, code=code, replay=replay["state"], repeated=repeated["state"],
                starts=starts, charges=charged, replay_starts=extra)


def run(ref, *, before_start=False):
    parent = Path.home()/".cache" if sys.platform == "linux" else None
    if parent:
        parent.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="uh-finalize-", dir=parent) as tmp:
        root = Path(tmp)/"source"
        tree = checkout(root, ref, False)
        sys.path[:0] = [str(root/"experiments/independent"), str(root/"unharness")]
        import runtime
        import soak
        from process_plan import compile_plan
        plan = compile_plan(json.loads((root/"docs/design/examples/local.json").read_text(encoding="utf8")))
        trials = [exercise(runtime, soak, Path(tmp)/f"{short}.db", plan, short, before_start=before_start)
                  for short in (False, True)]
        return dict(ref=ref, stage="claim" if before_start else "exit", tree=tree,
                    baseline=runtime.baseline(), python=platform.python_version(),
                    sqlite=sqlite3.sqlite_version, os=platform.system(), trials=trials,
                    runner_sha256_lf=sha256(Path(__file__).read_text(encoding="utf8").encode()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--before-start", action="store_true", help="block after claim commit, before any OS launch")
    args = parser.parse_args()
    print(json.dumps(run(args.ref, before_start=args.before_start)))
