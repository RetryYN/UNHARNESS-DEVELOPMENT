"""AT-02 rehearsal. Restore a trusted old export into a fresh, host-owned copy."""
import json
from pathlib import Path
import sqlite3

import trial


def _unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("duplicate field")
    return row


def _read(path, digest):
    data = path.read_bytes()
    if trial._digest(data) != digest:
        raise ValueError("wrong snapshot")
    return json.loads(data, object_pairs_hook=_unique)


def begin(site: Path, restored, backup: Path, pins):
    """Copy only non-sensitive settings and immutable receipt IDs until reconciliation."""
    if not restored or trial._current(site) != restored:
        raise ValueError("pack recovery not current")
    old = _read(backup, pins["backup"])
    path = site / "restored.sqlite"
    path.touch(exist_ok=False)
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute("""CREATE TABLE copies(scope TEXT PRIMARY KEY, settings TEXT, receipts TEXT,
                          backup TEXT, generation INTEGER, digest TEXT, applied INTEGER DEFAULT 0)""")
            db.execute("""CREATE TABLE allowed(scope TEXT, kind TEXT, key TEXT, value TEXT,
                          PRIMARY KEY(scope,kind,key))""")
            for scope, item in old["scopes"].items():
                generation, digest = pins["heads"].get(scope, (None, None))
                if type(generation) is not int:
                    generation = None
                db.execute("INSERT INTO copies VALUES(?,?,?,?,?,?,0)",
                           (scope, item["settings"], json.dumps(item["receipts"]),
                            pins["backup"], generation, digest))
        return db
    except BaseException:
        db.close()
        path.unlink()  # Created by this call. Leaving it would block every retry.
        raise


def reconcile(db, scope, backup, latest):
    """Each generation in this fixture has one event, including explicit no-change events."""
    row = db.execute("SELECT backup,generation,digest,applied FROM copies WHERE scope=?",
                     (scope,)).fetchone()
    if not row:
        return "held"
    source, head, digest, applied = row
    if applied:  # One fixed recovery point per copy.
        return "applied"
    try:
        old = _read(backup, source)
        log = _read(latest, digest)
        start = old["generation"]
        if (set(log) != {"scope", "backup", "events"} or log["scope"] != scope
                or log["backup"] != source or type(start) is not int or type(head) is not int
                or head < start or type(log["events"]) is not list or len(log["events"]) != head - start):
            return "held"
        # Filter in memory: erased bytes never enter the restored database or its journal.
        values = old["scopes"][scope]["values"]
        if (type(values) is not dict or not values.keys() <= {"grant", "version", "content"}
                or any(type(items) is not dict or any(type(v) is not str for v in items.values())
                       for items in values.values())):
            return "held"
        for generation, event in enumerate(log["events"], start + 1):
            if (type(event) is not list or len(event) != 3 or type(event[0]) is not int
                    or event[0] != generation):
                return "held"
            _, action, key = event
            if action == "unchanged" and key is None:
                continue
            kind = {"revoke": "grant", "withdraw": "version", "erase": "content"}[action]
            if type(key) is not str or key not in values[kind]:
                return "held"
            del values[kind][key]
    except (OSError, ValueError, KeyError, TypeError):
        return "held"
    with db:
        changed = db.execute("UPDATE copies SET applied=1 WHERE scope=? AND applied=0", (scope,))
        if changed.rowcount:
            db.executemany("INSERT INTO allowed VALUES(?,?,?,?)",
                           ((scope, kind, key, value) for kind, items in values.items()
                            for key, value in items.items()))
    return "applied"


def access(db, scope, kind, key):
    """Synthetic assignment, version selection or disclosure, scoped to this copy."""
    if db.execute("SELECT applied FROM copies WHERE scope=?", (scope,)).fetchone() != (1,):
        return "held", None
    row = db.execute("SELECT value FROM allowed WHERE scope=? AND kind=? AND key=?",
                     (scope, kind, key)).fetchone()
    return ("allowed", row[0]) if row else ("denied", None)
