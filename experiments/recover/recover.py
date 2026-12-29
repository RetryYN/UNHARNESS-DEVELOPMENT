"""One trusted host and one project. Only simulated assignments and receipts."""
from dataclasses import dataclass
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "unharness"))
from allowance import count, tag
from runtime import now_ms, transaction


@dataclass(frozen=True)
class Assignment:
    operation: str
    target: str
    worker: str
    generation: int

    def __post_init__(self):
        if (not all(map(tag, (self.operation, self.target, self.worker)))
                or not count(self.generation) or self.generation not in (1, 2)):
            raise ValueError("invalid assignment")


@dataclass(frozen=True)
class Result:
    state: str
    assignment: Assignment | None = None
    reason: str | None = None
    receipt: int | None = None


def current(db, operation):
    row = db.execute("""SELECT * FROM assignments WHERE operation=?
                        ORDER BY generation DESC LIMIT 1""", (operation,)).fetchone()
    if not row:
        return None, None, {}
    order = Assignment(row["operation"], row["target"], row["worker"], row["generation"])
    facts = dict(db.execute("SELECT kind,id FROM facts WHERE operation=? AND generation=?",
                            (operation, order.generation)))
    return order, row, facts


def permitted(fact, row, seen, now):
    if fact in seen or "received" in seen:
        return False
    # Keep withdrawals even when their time is unknown.
    if fact in ("stop-requested", "stopped", "revoked"):
        return True
    # A matching result documents an earlier start. It cannot authorize a new one.
    if fact == "received" and "started" in seen:
        return True
    if now is None:
        return False
    invalid = "revoked" in seen or now >= row["expires"]
    if fact == "unused":
        # Only the receiver supplies this proof, after the old grant is fenced.
        return invalid and "started" not in seen
    if fact not in ("started", "received") or invalid or "stopped" in seen or "unused" in seen:
        return False
    return "stop-requested" not in seen and row["gate"] == "ready"


class Ledger:
    def __init__(self, path, clock=now_ms):
        self.path, self.clock = path, clock
        with transaction(path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS assignments(
                operation TEXT, target TEXT, worker TEXT, generation INTEGER CHECK(generation IN (1,2)),
                expires INTEGER, gate TEXT DEFAULT 'ready', successor TEXT, until_tick INTEGER,
                revision INTEGER NOT NULL DEFAULT 0, rejected INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(operation,generation))""")
            db.execute("""CREATE TABLE IF NOT EXISTS facts(
                id INTEGER PRIMARY KEY, operation TEXT, generation INTEGER, kind TEXT, tick INTEGER,
                UNIQUE(operation,generation,kind))""")
            db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS receipt ON facts(operation)
                          WHERE kind='received'""")
            db.execute("CREATE TABLE IF NOT EXISTS observed(tick INTEGER)")
            db.execute("INSERT INTO observed SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM observed)")

    def _time(self, db):
        now = self.clock()
        if not count(now) or now < db.execute("SELECT tick FROM observed").fetchone()[0]:
            return None
        db.execute("UPDATE observed SET tick=?", (now,))
        return now

    def register(self, order, expires):
        """Fixture only. One already delegated operation, never an upsert."""
        with transaction(self.path) as db:
            now = self._time(db)
            if order.generation != 1 or now is None or not count(expires) or now >= expires:
                raise ValueError("invalid initial grant")
            db.execute("""INSERT INTO assignments(operation,target,worker,generation,expires)
                          VALUES(?,?,?,1,?)""", (order.operation, order.target, order.worker, expires))

    def publish(self, order, gate, successor=None, until=0, *, revision):
        """Host replaces the current observation and optional authorized successor together."""
        if (not count(revision) or revision == 0
                or gate not in ("ready", "limited", "decision", "unavailable")
                or (successor is not None and not tag(successor)) or not count(until)):
            raise ValueError("invalid observation")
        with transaction(self.path) as db:
            # Even a replay observes host time. Never roll an expired offer back into use.
            now = self._time(db)
            live, row, _ = current(db, order.operation)
            if live != order or revision < row["revision"]:
                return False
            if revision == row["revision"]:
                return not row["rejected"] and (gate, successor, until) == (
                    row["gate"], row["successor"], row["until_tick"])
            if now is None and gate == "ready":
                # Neither the new offer nor a superseded one may authorize recovery.
                db.execute("""UPDATE assignments SET revision=?, rejected=1, successor=NULL,
                              gate=CASE WHEN gate='ready' THEN 'unavailable' ELSE gate END
                              WHERE operation=? AND generation=?""",
                           (revision, order.operation, order.generation))
                return False
            db.execute("""UPDATE assignments SET gate=?, successor=?, until_tick=?, revision=?, rejected=0
                          WHERE operation=? AND generation=?""",
                       (gate, successor, until, revision, order.operation, order.generation))
            return True

    def record(self, order, fact):
        """Simulate the receiver and supervisor. No fact can replace an earlier one."""
        with transaction(self.path) as db:
            now = self._time(db)
            live, row, seen = current(db, order.operation)
            if live != order or not permitted(fact, row, seen, now):
                return False
            db.execute("INSERT INTO facts(operation,generation,kind,tick) VALUES(?,?,?,?)",
                       (order.operation, order.generation, fact, now))
            return True

    def check(self, operation):
        """Poll by original operation ID. The new assignment row is the only issuance."""
        with transaction(self.path) as db:
            now = self._time(db)
            order, row, seen = current(db, operation)
            if not order:
                return Result("unavailable")
            if "received" in seen:
                return Result("received", order, receipt=seen["received"])
            if row["gate"] == "unavailable":
                return Result("unavailable", order)
            if now is None:
                return Result("clock-rollback", order)
            if row["gate"] != "ready":
                return Result(row["gate"], order)
            invalid = "revoked" in seen or now >= row["expires"]
            if "stopped" not in seen:
                if "stop-requested" in seen:
                    return Result("stopping", order, "stop-unconfirmed")
                if "started" in seen:
                    return Result("running", order)
                return Result("unreceived", order, "stop-unconfirmed" if invalid else None)
            if "started" in seen:
                return Result("stopped", order, "already-started")
            if not invalid:
                return Result("stopped", order, "still-valid")
            if "unused" not in seen:
                return Result("stopped", order, "execution-unknown")
            if order.generation != 1:
                return Result("stopped", order, "already-reassigned")
            worker = row["successor"]
            if not worker or worker == order.worker or now >= row["until_tick"]:
                return Result("stopped", order, "replacement")
            db.execute("""INSERT INTO assignments(operation,target,worker,generation,expires)
                          VALUES(?,?,?,2,?)""", (operation, order.target, worker, row["until_tick"]))
            return Result("reassigned", Assignment(operation, order.target, worker, 2))
