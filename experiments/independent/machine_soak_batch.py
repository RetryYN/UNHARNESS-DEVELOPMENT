"""Compare replay on a new receiver and the original one after nine confirmed exits."""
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
from threading import Barrier, Event
from time import monotonic
from unittest.mock import patch

from observe_runtime import checkout


def batch(rt, soak, path, plan, short):
    _, issued = soak.prepare(rt, path, plan, rt.baseline(), 1)
    tasks = [t for t in issued.values() if t.operation != "blocked"]
    exits = Barrier(len(tasks) + 1, timeout=30)
    locked = Event()

    class Receiver(rt.Receiver):
        def _wait(self, child, ticket):
            result = super()._wait(child, ticket)
            if result != (0, "finished") or child.returncode != 0:
                raise RuntimeError("child did not finish")
            exits.wait()
            if not locked.wait(timeout=10):
                raise RuntimeError("write holder unavailable")
            return result

    def peers(cls):
        return [cls(path, t.tenant, t.contract, t.project, t.actor) for t in tasks]

    original, fresh = peers(Receiver), peers(rt.Receiver)
    with (ThreadPoolExecutor(len(tasks)) as pool, closing(sqlite3.connect(path, isolation_level=None)) as db,
          patch.object(rt, "lock_step", partial(rt.lock_step, short=short)),
          patch.object(rt.subprocess, "Popen", wraps=rt.subprocess.Popen) as launches):
        clients = [pool.submit(client.dispatch, task.operation) for client, task in zip(original, tasks)]
        exits.wait()
        with db:
            db.execute("BEGIN IMMEDIATE")
            begin = monotonic()
            locked.set()
            answers = [future.result(timeout=10) for future in clients]
        held = monotonic()-begin
        starts = launches.call_count
        if starts != len(tasks) or any(r != {"state": "reconcile"} for r in answers):
            raise RuntimeError("missed the settlement boundary")

        def request(owners):
            return list(pool.map(lambda c, t: c.dispatch(t.operation), owners, tasks))

        other = request(fresh)
        start = monotonic()
        settled = request(original)
        duration = monotonic()-start
        repeated = request(fresh)
        rows = db.execute("SELECT ns,op,state,code,pool,reservation FROM launches").fetchall()
        if (any(r["state"] != "running" for r in other) or repeated != settled
                or launches.call_count != starts or len(rows) != starts
                or set(rows) != {(t.namespace, t.operation, "finished", 0, t.pool, t.reservation) for t in tasks}
                or any(r["state"] != "finished" or r["code"] != 0 for r in settled)):
            raise RuntimeError("unverified replay, ledger or launch count")
    return dict(short=short, starts=starts, held_ms=round(1000*held, 3), reconcile=len(answers),
                new_receiver_running=len(other), owner_finished=len(settled),
                replay_ms=round(1000*duration, 3), repeated_finished=len(repeated),
                charges=len(rows), extra_launches=launches.call_count-starts)


def run(ref):
    cache = Path.home()/".cache" if sys.platform == "linux" else None
    if cache:
        cache.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="uh-batch-", dir=cache) as folder:
        root = Path(folder)/"source"
        tree = checkout(root, ref, False)
        sys.path[:0] = [str(root/"experiments/independent"), str(root/"unharness")]
        import runtime
        import soak
        from process_plan import compile_plan
        plan = compile_plan(json.loads((root/"docs/design/examples/local.json").read_text(encoding="utf8")))
        trials = [batch(runtime, soak, Path(folder)/f"{short}.db", plan, short) for short in (False, True)]
        return dict(ref=ref, tree=tree, baseline=runtime.baseline(), python=platform.python_version(),
                    sqlite=sqlite3.sqlite_version, os=platform.system(), trials=trials,
                    runner_sha256_lf=sha256(Path(__file__).read_text(encoding="utf8").encode()).hexdigest())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True)
    print(json.dumps(run(parser.parse_args().ref)))
