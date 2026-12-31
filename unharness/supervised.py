"""Opt-in Linux host for runtime.py and mcp_stdio.py. See experiments/independent/protocol.md."""
from contextlib import closing
import ctypes
import json
import os
from pathlib import Path
import secrets
import signal
import sqlite3
import subprocess
import sys

import runtime as rt


def check(test):
    if not test:
        raise ValueError("supervision evidence unavailable")


def key(t):
    return t.namespace, t.actor, t.operation


def grant_end(db, t):
    row = db.execute("SELECT expires FROM live WHERE binding=? AND enabled=1", (t.encode(),)).fetchone()
    check(row is not None)
    return row[0]


# Receiver-to-supervisor exit code. The supervisor still validates both ledgers.
_RECOVER_EXITED = 75

# The receiver is trusted. This pair detects a missing or separately restored
# record, not two databases rolled back together. No external side effects.
SCHEMAS = ("main", "observer")
RECORD = """watch_record (
    ns TEXT, actor TEXT, op TEXT, reservation TEXT, owner TEXT, receiver INTEGER,
    ticket TEXT, expires INTEGER, phase TEXT, child INTEGER, started INTEGER,
    ended INTEGER, code INTEGER, outcome TEXT, reaped INTEGER,
    PRIMARY KEY(ns,actor,op), UNIQUE(ns,reservation))"""
WHERE = " WHERE ns=? AND actor=? AND op=?"


class Watch:
    def __init__(self, path, owner, receiver):
        self.path = Path(path).resolve(strict=True)
        self.side = self.path.with_name(self.path.name + ".watch")
        self.owner = owner
        self.receiver = receiver
        self.pending_exits = set()

    def initialize(self, db):
        if db.execute("SELECT 1 FROM main.sqlite_schema WHERE name='watch_pair'").fetchone():
            return  # rt.transaction has already verified the pair.
        check(not os.path.lexists(self.side))
        check(db.execute("PRAGMA main.journal_mode").fetchone()[0] == "delete")
        db.execute("ATTACH DATABASE ? AS observer", (str(self.side),))
        check(db.execute("PRAGMA observer.journal_mode").fetchone()[0] == "delete")
        check(not db.execute("SELECT 1 FROM observer.sqlite_schema").fetchone())
        pair = secrets.token_hex(16)
        for s in SCHEMAS:
            db.execute(f"CREATE TABLE {s}.watch_pair(id TEXT PRIMARY KEY)")
            db.execute(f"INSERT INTO {s}.watch_pair VALUES (?)", (pair,))
            db.execute(f"CREATE TABLE {s}." + RECORD)
        db.execute("CREATE INDEX main.watch_owner ON watch_record(owner)")

    def record(self, db, t, phase=None):
        a, b = [db.execute(f"SELECT * FROM {s}.watch_record" + WHERE, key(t)).fetchone()
                for s in SCHEMAS]
        check(a and a == b and a["ticket"] == t.encode() and a["reservation"] == t.reservation
              and a["owner"] == self.owner and a["receiver"] == self.receiver
              and a["reaped"] is None and (not phase or a["phase"] == phase))
        return a

    @staticmethod
    def write(db, t, update, *values):
        for s in SCHEMAS:
            check(db.execute(f"UPDATE {s}.watch_record SET " + update + WHERE,
                             (*values, *key(t))).rowcount == 1)

    def claim(self, db, t):
        self.initialize(db)
        args = (*key(t), t.reservation, self.owner, self.receiver, t.encode(), grant_end(db, t))
        for s in SCHEMAS:
            db.execute(f"""INSERT INTO {s}.watch_record
                (ns,actor,op,reservation,owner,receiver,ticket,expires,phase)
                VALUES(?,?,?,?,?,?,?,?,'waiting')""", args)

    def permit(self, t):
        with rt.transaction(self.path) as db:
            self.record(db, t, "waiting")
            self.write(db, t, "phase='permitted'")

    def cancel(self, db, t):
        # Called only by the owning worker when its recheck failed before Popen.
        self.record(db, t, "permitted")
        for s in SCHEMAS:
            check(db.execute(f"DELETE FROM {s}.watch_record" + WHERE, key(t)).rowcount == 1)

    def require_permit(self, db, t):
        proof = self.record(db, t, "permitted")
        row = db.execute("SELECT * FROM launches" + WHERE, key(t)).fetchone()
        check(row and row["state"] == "claimed" and row["pool"] == t.pool
              and row["reservation"] == t.reservation and row["started"] is None
              and proof["expires"] == grant_end(db, t) > rt.now_ms())

    def started(self, db, t, child, started):
        check(child.args == [sys.executable, "-E", "-s", "-B", *rt.COMMANDS[t.step]])
        self.write(db, t, "phase='started',child=?,started=?", child.pid, started)

    def exited(self, t, child, code, state):
        check(type(code) is int and child.returncode == code)
        with rt.transaction(self.path) as db:
            proof = self.record(db, t, "started")
            check(proof["child"] == child.pid)
            self.write(db, t, "phase='exited',ended=?,code=?,outcome=?", rt.now_ms(), code, state)
        self.pending_exits.add(key(t))

    def settled(self, t):
        self.pending_exits.discard(key(t))

    def recover(self, process, orphans):
        # Only the actual parent can reap this receiver. No user-supplied PID,
        # timestamp, operation ID or "not found" result can stand in for wait().
        check(process.pid == self.receiver)
        code = process.wait()
        check(code in (_RECOVER_EXITED, -signal.SIGKILL))
        if code == _RECOVER_EXITED:
            # The write transaction rechecks both ledgers, authority and evidence.
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
                tickets = self._pending(db, clean=True)
        else:
            with rt.transaction(self.path) as db:
                tickets = self._pending(db, clean=False)
        for ticket in tickets:
            try:
                self._resolve(process, rt.Ticket(**json.loads(ticket[0])), orphans)
            except (ValueError, KeyError, TypeError, OSError, sqlite3.Error):
                # Conflicting evidence affects only this operation.
                continue

    def _pending(self, db, *, clean):
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='watch_record'").fetchone():
            return []
        return db.execute("""SELECT w.ticket FROM watch_record w
            JOIN launches l USING(ns,actor,op)
            WHERE w.owner=? AND w.receiver=? AND w.reaped IS NULL
              AND l.state IN ('running','claimed') AND (NOT ? OR w.phase='exited')""",
            (self.owner, self.receiver, clean)).fetchall()

    def _resolve(self, process, t, orphans):
        check(process.pid == self.receiver)
        code = process.wait()
        check(code in (_RECOVER_EXITED, -signal.SIGKILL))
        with rt.transaction(self.path) as db:
            proof = self.record(db, t)
            if code == _RECOVER_EXITED and proof["phase"] != "exited":
                return
            row = db.execute("SELECT * FROM launches" + WHERE, key(t)).fetchone()
            check(row and row["reservation"] == t.reservation and row["pool"] == t.pool
                  and row["code"] is None and row["finished"] is None)
            check(rt.available_task(db, key(t), expected=t)
                  and proof["expires"] == grant_end(db, t) and not rt.reason(db, t, owned=True))
            if row["state"] == "claimed" and proof["phase"] == "waiting":
                check(row["started"] is None and all(proof[k] is None for k in
                      ("started", "child", "ended", "outcome", "code")))
                check(db.execute("UPDATE live SET enabled=0 WHERE binding=?", (t.encode(),)).rowcount == 1)
                db.execute("UPDATE launches SET state='unused',pool=NULL" + WHERE, key(t))
            elif row["state"] == "running" and proof["phase"] == "started":
                # The kernel transferred the still-running job to this very
                # supervisor. A stale PID without a matching wait is never enough.
                check(proof["child"] > 0 and row["started"] == proof["started"]
                      and orphans.get(proof["child"]) == -signal.SIGKILL)
                ended = rt.now_ms()
                check(row["started"] <= ended)
                db.execute("UPDATE launches SET state='stopped',finished=?,code=?" + WHERE,
                           (ended, -signal.SIGKILL, *key(t)))
                self.write(db, t, "phase='exited',ended=?,code=?,outcome='stopped'", ended, -signal.SIGKILL)
            elif row["state"] == "running" and proof["phase"] == "exited":
                check(proof["outcome"] in ("finished", "stopped", "timeout") and type(proof["code"]) is int
                      and proof["child"] > 0 and proof["child"] != self.receiver
                      and row["started"] == proof["started"] <= proof["ended"] <= rt.now_ms())
                db.execute("UPDATE launches SET state=?,finished=?,code=?" + WHERE,
                           (proof["outcome"], proof["ended"], proof["code"], *key(t)))
            else:
                return
            check(rt.now_ms() < proof["expires"])
            self.write(db, t, "reaped=?", code)


def receive(owner):
    path = sys.argv[1]
    watch = Watch(path, owner, os.getpid())
    if len(sys.argv) == 7 and sys.argv[-1] == "stdio-v2":
        from mcp_stdio import serve
        serve(rt.Receiver(path, *sys.argv[2:6], witness=watch))
    else:
        rt.main(witness=watch)
    if watch.pending_exits:
        raise SystemExit(_RECOVER_EXITED)


def supervise(args):
    if sys.platform != "linux" or len(args) < 6:
        raise SystemExit("Linux: supervised.py DB TENANT CONTRACT PROJECT ACTOR dispatch|status|stdio|stdio-v2 [OP]")
    # Only this dedicated launcher is a Linux subreaper. The receiver gets
    # its own session. Never signal a PID or group obtained from a database.
    prctl = ctypes.CDLL(None, use_errno=True).prctl
    prctl.argtypes = (ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong)
    if prctl(36, 1, 0, 0, 0) != 0:  # PR_SET_CHILD_SUBREAPER, linux/prctl.h
        raise OSError(ctypes.get_errno(), "cannot supervise orphaned checks")
    owner = secrets.token_hex(16)
    with subprocess.Popen([sys.executable, "-E", "-s", "-B", __file__, "--receiver", owner, *args],
                          close_fds=True, start_new_session=True) as worker:
        # Hold the dead leader until cleanup is sent. Its group ID cannot
        # be recycled while the receiver is still waitable.
        death = os.waitid(os.P_PID, worker.pid, os.WEXITED | os.WNOWAIT)
        if death.si_code != os.CLD_EXITED or death.si_status not in (0, _RECOVER_EXITED):
            try:
                os.killpg(worker.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        code = worker.wait()
        orphans = {}
        while True:
            try:
                pid, status = os.waitpid(-worker.pid, 0)
            except ChildProcessError:
                break
            orphans[pid] = os.waitstatus_to_exitcode(status)
        if code == -signal.SIGKILL:
            Watch(args[0], owner, worker.pid).recover(worker, orphans)
        elif code == _RECOVER_EXITED:
            try:
                Watch(args[0], owner, worker.pid).recover(worker, orphans)
            except (ValueError, OSError, sqlite3.Error):
                # Preserve the published response when discovery cannot run.
                pass
        return 0 if code == _RECOVER_EXITED else (128 - code if code < 0 else code)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--receiver"]:
        del sys.argv[1]
        receive(sys.argv.pop(1))
    else:
        sys.exit(supervise(sys.argv[1:]))
