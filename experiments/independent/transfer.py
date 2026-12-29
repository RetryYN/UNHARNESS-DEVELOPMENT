"""AT-33, supervisor-only trial. One terminal, parent and child per attempt, one launch unit.
No authentication or network endpoint. The caller supplies a trusted terminal channel.
"""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "unharness"))
import runtime as rt


def key(ticket):
    return json.dumps([ticket.namespace, ticket.run, ticket.step])


def events(db, ticket):
    return dict(db.execute("SELECT kind,value FROM event WHERE binding=? ORDER BY seq", (ticket.encode(),)))


def append(db, ticket, kind, value=1):
    db.execute("INSERT INTO event(binding,kind,value,at) VALUES(?,?,?,?)", (ticket.encode(), kind, value, rt.now_ms()))


class Supervisor:
    """Single writer. A committed send can remain uncertain and must never be repeated."""
    def __init__(self, path):
        self.path = path
        with rt.transaction(path) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS attempt (
                seq INTEGER PRIMARY KEY, lane TEXT, ns TEXT, slot TEXT, op TEXT, generation TEXT,
                reservation TEXT, binding TEXT UNIQUE, expires INTEGER,
                UNIQUE(ns,op), UNIQUE(ns,reservation), UNIQUE(lane,generation))""")
            db.execute("""CREATE TABLE IF NOT EXISTS event (
                seq INTEGER PRIMARY KEY, binding TEXT, kind TEXT, value INTEGER, at INTEGER,
                UNIQUE(binding,kind))""")

    def history(self, t):
        with rt.transaction(self.path) as db:
            return events(db, t)

    def reserve(self, t, expires, previous=None):
        """A fresh host delegation, never a retry of a delayed client message."""
        binding = t.encode()
        with rt.transaction(self.path) as db:
            if type(expires) is not int or expires <= rt.now_ms():
                return "expired"
            if "revoke" in events(db, t):
                return "revoked"
            row = db.execute("SELECT binding FROM attempt WHERE lane=? ORDER BY seq DESC LIMIT 1",
                             (key(t),)).fetchone()
            if row:
                if previous is None or previous.encode() != row["binding"]:
                    return "stale"
                prior = events(db, previous)
                if "release" not in prior:
                    return "unconfirmed"
                if prior.get("final") == 0 or (previous.plan, previous.target) != (t.plan, t.target):
                    return "inapplicable"
            elif previous is not None:
                return "stale"
            busy = db.execute("""SELECT 1 FROM attempt a WHERE ns=? AND slot=? AND NOT EXISTS
                                 (SELECT 1 FROM event e WHERE e.binding=a.binding AND kind='release')""",
                              (t.namespace, t.pool)).fetchone()
            if busy:
                return "busy"
            if not db.execute("INSERT OR IGNORE INTO attempt VALUES(NULL,?,?,?,?,?,?,?,?)",
                              (key(t), t.namespace, t.pool, t.operation, t.assignment, t.reservation,
                               binding, expires)).rowcount:
                return "reused"
            append(db, t, "reserve")
            return "reserved"

    def revoke(self, t, *, send_history_intact=True):
        with rt.transaction(self.path) as db:
            seen = events(db, t)
            if "release" in seen or "revoke" in seen:
                return False
            append(db, t, "revoke")
            # An older supervisor snapshot can omit a committed send and permission.
            if send_history_intact is True and "reserve" in seen and "send" not in seen:
                append(db, t, "release")  # No launch permission left the supervisor.
            return True

    def launch(self, t, peer, send, *, ordered=True):
        """Use the actual terminal identity, never a name suggested by the caller's message.
        send hands off the small local command only. Its callback waits for the response
        outside the transaction. Missing receive order on a replay never authorizes work.
        """
        if ordered is not True or t.actor != peer:
            return "reconcile"
        with rt.transaction(self.path) as db:
            row = db.execute("SELECT expires FROM attempt WHERE binding=?", (t.encode(),)).fetchone()
            seen = events(db, t)
            if not row or "release" in seen or "revoke" in seen:
                return "stale"
            if "send" in seen:
                return "reconcile"
            if row["expires"] <= rt.now_ms():
                return "expired"
            append(db, t, "send")
        # Serialize the handoff with withdrawal. A crash between transactions leaves the
        # conservative send intent intact. The terminal checks the same deadline itself.
        with rt.transaction(self.path) as db:
            found = events(db, t)
            if "revoke" in found or "release" in found or row["expires"] <= rt.now_ms():
                return "reconcile"
            receive = send(t, row["expires"])
        return receive()

    def report(self, t, peer, role, code):
        """Independent process supervisor wait results. Exit order does not change the verdict."""
        if t.actor != peer or role not in ("parent", "child") or type(code) is not int:
            return "mismatch"
        with rt.transaction(self.path) as db:
            seen = events(db, t)
            if "send" not in seen:
                return "mismatch"
            if "unused" in seen:
                # A refunded reservation cannot be settled by a late exit.
                return "conflict"
            if role in seen:
                if seen[role] == code:
                    return "duplicate"
                if "final" not in seen and "conflict" not in seen:
                    append(db, t, "conflict", code)
                return "conflict"
            append(db, t, role, code)
            seen[role] = code
            if "conflict" in seen:
                return "reconcile"
            if "parent" not in seen or "child" not in seen:
                return "pending"
            append(db, t, "final", seen["parent"] or seen["child"])
            append(db, t, "release")
            append(db, t, "settle", 1)  # One observed child launch. No token or monetary settlement.
            return "closed"
