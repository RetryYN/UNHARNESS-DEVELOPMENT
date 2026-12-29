"""Local supervisor rehearsal. One project per DB, no delivery or filesystem authority."""
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "unharness"))
sys.path.insert(0, str(ROOT / "tools"))
from allowance import count
from runtime import now_ms, transaction
from snapshot import portable


def scope(path):
    if not isinstance(path, str):
        raise ValueError("path")
    return "/".join(portable(part) for part in path.replace("\\", "/").split("/"))


def covers(parent, path):
    return parent == path or path.startswith(parent + "/")


class Desk:
    """The supervisor owns the work board, identity, clock and generation transitions."""
    def __init__(self, path, selector, clock=now_ms):
        self.path, self.selector, self.clock = path, selector, clock
        with transaction(path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS board(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), snapshot TEXT, capacity INTEGER,
                version INTEGER NOT NULL, publication TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS leases(
                request TEXT PRIMARY KEY, task TEXT, worker TEXT, generation INTEGER, target TEXT,
                paths TEXT, expires INTEGER, previous INTEGER, state TEXT, UNIQUE(task,generation))""")
            db.execute("""CREATE TABLE IF NOT EXISTS writes(
                task TEXT, generation INTEGER, path TEXT, value TEXT)""")
            db.execute("CREATE TABLE IF NOT EXISTS observed(tick INTEGER)")
            db.execute("INSERT INTO observed SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM observed)")

    def _advance(self, db):
        tick = self.clock()
        if not count(tick):
            return None
        now = db.execute("UPDATE observed SET tick=max(tick,?) RETURNING tick",
                         (tick,)).fetchone()[0]
        db.execute("UPDATE leases SET state='expired' WHERE state='pending' AND expires<=?", (now,))
        return now

    def _continues(self, board, lease):
        # This ledger owns the reservation. Recheck the remaining selection conditions
        # without treating the lease's own occupancy as a competing start.
        worker, task = lease["worker"], lease["task"]
        if worker not in board["workers"] or board["tasks"] is None:
            return False
        rows = [dict(row, state="open") if row["id"] == task and row["state"] == "reserved"
                else row for row in board["tasks"]]
        return not self.selector.start_blockers(dict(board, tasks=rows), task, worker, [worker])

    def publish(self, board, grants, free, capacity, version):
        """Host-only inputs, captured together. Paths include shared specs and generators."""
        with transaction(self.path) as db:
            self._advance(db)
            return self._publish(db, board, grants, free, capacity, version)

    def _publish(self, db, board, grants, free, capacity, version):
        if not count(capacity):
            raise ValueError("capacity")
        self.selector.validate(board)
        if not isinstance(free, list):
            raise ValueError("free")
        self.selector.available(board, free)
        publication = json.dumps([board, grants, free, capacity], sort_keys=True, allow_nan=False)
        policies = {}
        for task, grant in grants.items():
            paths = grant["paths"]
            if (not isinstance(paths, list) or not paths or not count(grant["until"])
                    or not re.fullmatch("[0-9a-f]{40}", grant["target"])):
                raise ValueError("grant")
            policies[task] = dict(grant, paths=sorted(set(map(scope, paths))))
        if not count(version) or not version:
            return "rejected"
        previous = db.execute("SELECT snapshot,version,publication FROM board").fetchone()
        if previous and version <= previous["version"]:
            if version == previous["version"] and publication == previous["publication"]:
                return "unchanged"
            return "rejected"
        old = json.loads(previous[0])[1] if previous else {}
        # An ended lease can still be completed, so losing a condition must also mark it.
        for lease in db.execute("""SELECT * FROM leases AS own WHERE state!='revoked' AND generation=(
                SELECT max(generation) FROM leases WHERE task=own.task)""").fetchall():
            policy = policies.get(lease["task"])
            if (not policy or policy["target"] != lease["target"]
                    or policy["until"] != old[lease["task"]]["until"]
                    or policy["paths"] != json.loads(lease["paths"])
                    or not self._continues(board, lease)):
                db.execute("UPDATE leases SET state='revoked' WHERE request=?", (lease["request"],))
        db.execute("INSERT OR REPLACE INTO board VALUES(1,?,?,?,?)",
                   (json.dumps([board, policies, free]), capacity, version, publication))
        return "published"

    def reserve(self, request, task, worker, target, expires, previous=0):
        with transaction(self.path) as db:
            now = self._advance(db)
            if (any(not isinstance(v, str) or not v or v != v.strip() for v in (request, task, worker, target))
                    or not count(expires) or not count(previous) or not count(previous+1)):
                return "invalid", None
            row = db.execute("SELECT * FROM leases WHERE request=?", (request,)).fetchone()
            if row:
                if tuple(row[k] for k in ("task", "worker", "target", "expires", "previous")) != (
                        task, worker, target, expires, previous):
                    return "request_conflict", None
                # A receipt only. It never renews a grant or enqueues another delivery.
                return "replay", row["generation"]
            snapshot = db.execute("SELECT snapshot,capacity FROM board").fetchone()
            if not snapshot or now is None:
                return "unavailable", None
            board, grants, free = json.loads(snapshot["snapshot"])
            policy = grants.get(task)
            if not policy or target != policy["target"] or worker not in free:
                return "outside_grant", None
            blocked = self.selector.start_blockers(board, task, worker, free)
            if blocked:
                return blocked[0]["reason"], None
            if not now < expires <= policy["until"]:
                return "deadline", None
            prior = db.execute("SELECT * FROM leases WHERE task=? ORDER BY generation DESC LIMIT 1",
                               (task,)).fetchone()
            if (prior["generation"] if prior else 0) != previous:
                return "stale", None
            active = db.execute("SELECT * FROM leases WHERE state='pending'").fetchall()
            for old in active:
                if old["task"] == task:
                    return "reserved", None
                if any(covers(a, b) or covers(b, a) for a in policy["paths"] for b in json.loads(old["paths"])):
                    return "overlap", old["task"]
            if any(old["worker"] == worker for old in active):
                return "worker_busy", None
            if len(active) >= snapshot["capacity"]:
                return "capacity", None
            db.execute("INSERT INTO leases VALUES(?,?,?,?,?,?,?,?,'pending')",
                       (request, task, worker, previous+1, target, json.dumps(policy["paths"]), expires, previous))
            return "reserved_once", previous+1

    def stop(self, task, generation):
        with transaction(self.path) as db:
            self._advance(db)
            if not count(generation):
                return 0
            return db.execute("""UPDATE leases SET state='stopped'
                WHERE task=? AND generation=? AND state='pending'""", (task, generation)).rowcount

    def write(self, task, generation, worker, target, path, value):
        """Commit a simulated write within the same transaction as the ownership check."""
        path = scope(path)
        with transaction(self.path) as db:
            now = self._advance(db)
            if not count(generation):
                return "stale"
            if now is None:
                return "unavailable"
            row = db.execute("SELECT * FROM leases WHERE task=? AND generation=?", (task, generation)).fetchone()
            if not row or row["worker"] != worker or row["target"] != target:
                return "stale"
            if row["state"] != "pending":
                return "expired" if row["state"] == "expired" else "stale"
            board, grants, _ = json.loads(db.execute("SELECT snapshot FROM board").fetchone()[0])
            policy = grants.get(task)
            if not policy or policy["target"] != target or not self._continues(board, row):
                return "outside_grant"
            if now >= min(row["expires"], policy["until"]):
                return "expired"
            if not all(any(covers(p, path) for p in paths) for paths in (policy["paths"], json.loads(row["paths"]))):
                return "outside_scope"
            db.execute("INSERT INTO writes VALUES(?,?,?,?)", (task, generation, path, value))
            return "written"
