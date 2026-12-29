"""Independent receiver. No model, forecast or scoring inputs."""
import sqlite3
from contextlib import ExitStack, closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns


def insert(db, key):
    # Only BUSY at BEGIN is safe to replay here. Other phases/errors propagate.
    start = perf_counter_ns()
    try:
        db.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as exc:
        if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
            raise
        return False, perf_counter_ns() - start
    elapsed = perf_counter_ns() - start
    db.execute("INSERT INTO entries VALUES (?)", (key,))
    return True, elapsed


def snapshot(paths):
    rows = {}
    for label, path in paths.items():
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)) as reader:
            rows[label] = [row[0] for row in reader.execute("SELECT id FROM entries ORDER BY id")]
    return rows


def observe(plan):
    """release[i] = commit writer i after this many initial BEGIN attempts."""
    if set(plan) != {"keys", "files", "release"}:
        raise ValueError("expected an operation sheet only")
    keys, files, release = plan["keys"], plan["files"], plan["release"]
    if not isinstance(keys, str) or not isinstance(files, str) or not isinstance(release, list):
        raise ValueError("invalid operation types")
    size = len(keys)
    if (not 2 <= size <= 3 or len(set(keys)) != size or not set(keys) <= set("ABC")
            or len(files) != size or not set(files) <= set("xyz") or len(release) != size
            or any(type(end) is not int or not i <= end <= size
                   for i, end in enumerate(release, 1))):
        raise ValueError("invalid schedule")
    with TemporaryDirectory() as directory, ExitStack() as stack:
        paths = {name: Path(directory).resolve() / (name + ".db") for name in sorted(set(files))}
        clients = {}
        for key, name in zip(keys, files):
            db = stack.enter_context(closing(sqlite3.connect(
                paths[name], isolation_level=None, timeout=0)))
            db.execute("CREATE TABLE IF NOT EXISTS entries(id TEXT PRIMARY KEY)")
            clients[key] = db
        timeouts = [db.execute("PRAGMA busy_timeout").fetchone()[0] for db in clients.values()]
        journal = [db.execute("PRAGMA journal_mode").fetchone()[0] for db in clients.values()]

        started = datetime.now(timezone.utc).isoformat()
        first, retry, busy, begin_ns = {}, {}, [], {}
        for step, key in enumerate(keys, 1):
            ok, duration = insert(clients[key], key)
            begin_ns[key] = [duration]
            if not ok:
                busy.append(key)
                first[key] = "SQLITE_BUSY"
            for writer, end in zip(keys, release):
                if end == step and clients[writer].in_transaction:
                    clients[writer].execute("COMMIT")
                    first[writer] = "committed"

        before = snapshot(paths)
        for key in busy:
            ok, duration = insert(clients[key], key)
            begin_ns[key].append(duration)
            if ok:
                clients[key].execute("COMMIT")
            retry[key] = "committed" if ok else "SQLITE_BUSY"
        return {"started_utc": started, "journal": journal, "timeout_ms": timeouts,
                "begin_ns": begin_ns, "first": first, "busy": busy, "before_retry": before,
                "retry": retry, "final": snapshot(paths)}
