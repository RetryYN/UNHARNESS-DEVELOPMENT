"""Hold a real SQLite writer across a supervised child's status read. No model or production DB."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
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


# The child waits until its supervisor starts checking the live grant. It then reads the
# exported example or stays alive until the parent stops this test fixture.
CHECK = """
import json, sys, time
from pathlib import Path
until = time.monotonic() + 10
while not Path(sys.argv[1]).exists():
    if time.monotonic() >= until:
        sys.exit(20)
    time.sleep(.005)
json.loads(Path('docs/design/examples/local.json').read_text(encoding='utf8'))
"""


def exercise(rt, soak, folder, plan, case, hold):
    folder.mkdir()
    path, gate = folder / "trial.db", folder / "go"
    _, issues = soak.prepare(rt, path, plan, rt.baseline(), 1)
    task = next(iter(issues.values()))
    locked, reading = Event(), Event()
    observations, children = [], []

    def hold_write():
        with closing(sqlite3.connect(path, isolation_level=None)) as writer:
            with writer:
                writer.execute("BEGIN EXCLUSIVE")
                if case == "withdrawn":
                    changed = writer.execute("UPDATE live SET enabled=0 WHERE binding=?", (task.encode(),))
                    if changed.rowcount != 1:
                        raise RuntimeError("withdrawal missed its binding")
                locked.set()
                if not reading.wait(timeout=5):
                    raise RuntimeError("supervisor did not inspect the running task")
                sleep(hold)

    class Observed(sqlite3.Connection):
        def execute(self, sql, *parameters):
            if not sql.startswith("SELECT binding,enabled,expires FROM live"):
                return super().execute(sql, *parameters)
            if not reading.is_set():
                if case != "still-running":
                    gate.touch()
                reading.set()
            try:
                return super().execute(sql, *parameters)
            except sqlite3.OperationalError as exc:
                observations.append((exc.sqlite_errorname, monotonic(), children[-1].returncode))
                raise

    class Client(rt.Receiver):
        def _command(self, ticket):
            return ["-c", CHECK, str(gate)]

        def _wait(self, child, ticket):
            children.append(child)
            if not locked.wait(timeout=5):
                raise RuntimeError("test writer did not lock the ledger")
            return super()._wait(child, ticket)

    def connect(*args, **kwargs):
        return sqlite3.connect(*args, **kwargs, factory=Observed)

    driver = SimpleNamespace(**vars(sqlite3))
    driver.connect = connect
    client = Client(path, task.tenant, task.contract, task.project, task.actor)
    with patch.object(rt, "sqlite3", driver), ThreadPoolExecutor(1) as pool:
        # Start the writer only once a child has been launched and its running record committed.
        def wait_until_running():
            until = monotonic() + 10
            while not children:
                if monotonic() >= until:
                    raise RuntimeError("no launch")
                sleep(.005)
            hold_write()

        owner = pool.submit(wait_until_running)
        begin = monotonic()
        answer = client.dispatch(task.operation)
        elapsed = monotonic() - begin
        owner.result(timeout=5)
        before = len(children)
        replay = client.dispatch(task.operation)
        status = client.status(task.operation)
    with closing(sqlite3.connect(path)) as db:
        count, state, code = db.execute("SELECT count(*),state,code FROM launches").fetchone()
    if (len(children) != before or before != 1 or count != 1 or replay != status
            or state != status["state"] or not observations
            or any(row[0] != "SQLITE_BUSY" for row in observations)
            or observations[-1][2] != (None if case == "still-running" else 0)):
        raise RuntimeError("missing lock evidence or inconsistent accounting")
    return dict(case=case, hold_ms=round(hold*1000), elapsed_ms=round(elapsed*1000, 2),
                busy=len(observations), child_at_last_busy=observations[-1][2],
                last_busy_ms=round((observations[-1][1]-begin)*1000, 2), result=answer["state"],
                ledger=state, code=code, replay=replay["state"], starts=before, charges=count,
                replay_starts=len(children)-before)


def run(ref, short):
    base = Path.home() / ".cache" if sys.platform == "linux" else None
    if base:
        base.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="uh-lock-", dir=base) as tmp:
        folder = Path(tmp)
        root = folder / "source"
        tree = checkout(root, ref, False)
        sys.path[:0] = [str(root / "experiments/independent"), str(root / "unharness")]
        import runtime
        import soak
        from process_plan import compile_plan
        plan = compile_plan(json.loads((root / "docs/design/examples/local.json").read_text(encoding="utf8")))
        trial_mode = (patch.object(runtime, "lock_step", partial(runtime.lock_step, short=True))
                      if short else nullcontext())
        with trial_mode:
            trials = [exercise(runtime, soak, folder / case, plan, case, 1.25)
                      for case in ("completed", "withdrawn", "still-running")]
        return dict(ref=ref, tree=tree, baseline=runtime.baseline(), short=short,
                    python=platform.python_version(), sqlite=sqlite3.sqlite_version, os=platform.system(),
                    runner_sha256_lf=sha256(Path(__file__).read_text(encoding="utf8").encode()).hexdigest(),
                    trials=trials)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--short", action="store_true")
    args = parser.parse_args()
    print(json.dumps(run(args.ref, args.short), ensure_ascii=True))
