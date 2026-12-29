"""Two real SQLite connections. Signal the start of BEGIN, never an expected result."""
import sqlite3
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic_ns, sleep

from sqlite_probe import snapshot


def _request(path, plan, started):
    attempts = []
    try:
        with closing(sqlite3.connect(path, isolation_level=None)) as db:
            db.execute(f'PRAGMA busy_timeout={plan["timeout_ms"]}')
            timeout = db.execute("PRAGMA busy_timeout").fetchone()[0]
            origin = monotonic_ns()
            started.set_result(origin)
            for i in range(plan["retries"] + 1):
                if i and plan["pause_ms"]:
                    sleep(plan["pause_ms"] / 1000)
                start = monotonic_ns() if i else origin
                try:
                    db.execute("BEGIN IMMEDIATE")
                    ok = True
                except sqlite3.OperationalError as err:
                    if err.sqlite_errorcode != sqlite3.SQLITE_BUSY or db.in_transaction:
                        raise
                    ok = False
                end = monotonic_ns()
                attempts.append({"start_ms": (start - origin) / 1e6,
                                 "end_ms": (end - origin) / 1e6, "ok": ok})
                if ok:
                    db.execute("INSERT INTO entries VALUES ('B')")
                    db.execute("COMMIT")
                    break
            return attempts, timeout
    except Exception as exc:
        if not started.done():
            started.set_exception(exc)
        raise


def observe(plan):
    if set(plan) != {"hold_ms", "timeout_ms", "pause_ms", "retries", "shared"}:
        raise ValueError("expected an operation sheet only")
    with TemporaryDirectory() as temp:
        paths = {"x": Path(temp).resolve() / "x.db"}
        if not plan["shared"]:
            paths["y"] = paths["x"].with_name("y.db")
        for path in paths.values():
            with closing(sqlite3.connect(path, isolation_level=None)) as setup:
                if setup.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != "delete":
                    raise RuntimeError("unsupported journal")
                setup.execute("CREATE TABLE entries(id TEXT PRIMARY KEY)")
        with closing(sqlite3.connect(paths["x"], isolation_level=None)) as owner, \
                ThreadPoolExecutor(max_workers=1) as pool:
            owner.execute("BEGIN IMMEDIATE")
            owner.execute("INSERT INTO entries VALUES ('A')")
            started = Future()
            pending = pool.submit(_request, paths.get("y", paths["x"]), plan, started)
            origin = started.result(timeout=10)
            remaining = origin + plan["hold_ms"] * 1_000_000 - monotonic_ns()
            if remaining > 0:
                sleep(remaining / 1e9)
            owner.execute("COMMIT")
            release = monotonic_ns()
            attempts, timeout = pending.result()
        files = snapshot(paths)
        return {"attempts": attempts, "timeout_ms": timeout, "release_ms": (release - origin) / 1e6,
                "files": files, "rows": sorted(k for rows in files.values() for k in rows)}
