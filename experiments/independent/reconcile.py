"""AT-10/33. Disposable Linux trial, one supervised receiver per attempt.
Single host, separate supervisor and receiver ledgers. No listener or agent tools.
"""
import json
import os
from pathlib import Path
import select
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

from handoff_trial import rt
import handoff_trial as tr
from transfer import Supervisor, append, events, key as lane


def check(ok):
    if not ok:
        raise ValueError("unconfirmed attempt")


def worker(host, op, log):
    # Block before crossing the OS boundary. After the wait(), block only
    # once the child has been reaped, before committing the final result.
    def before(event, args):
        if event == "subprocess.Popen":
            check(args[1] == [sys.executable, "-E", "-s", "-B", *tr.MANIFEST["test"]])
            print(json.dumps(["gate", os.getpid()]), flush=True)
            if sys.stdin.readline() != "go\n":
                os._exit(80)

    def observe(frame, event, result):
        if event == "return" and frame.f_code is rt.Receiver._wait.__code__:
            child = frame.f_locals["child"]
            check(result == (child.returncode, "finished"))
            print(json.dumps(["exit", child.pid, child.returncode]), flush=True)
            sys.stdin.readline()
            os._exit(82)

    sys.addaudithook(before)
    sys.setprofile(observe)
    tr.worker(host, op, "normal", log)


def message(proc):
    check(select.select([proc.stdout], [], [], 20)[0])
    return json.loads(proc.stdout.readline())


def interrupt(folder, mode):
    """Only a supervisor-owned process blocked at a known safe point is killed."""
    check(mode in ("claim", "exit", "lost"))
    host = folder / "host.db"
    # Generation is fixed before dispatch. Never recover an older unobserved run.
    t = tr.issue(host, "op-" + uuid4().hex)
    with rt.transaction(host) as db:
        end = db.execute("SELECT expires FROM live WHERE binding=?", (t.encode(),)).fetchone()[0]
    manager = Supervisor(folder / "manager.db")
    check(manager.reserve(t, end) == "reserved")
    log = folder / (t.operation + ".jsonl")

    def send(ticket, expires):
        check(ticket == t and expires == end)
        proc = subprocess.Popen([sys.executable, "-B", __file__, "worker", host, t.operation, log],
                                text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        return lambda: observe(proc)

    def observe(proc):
        with proc:
            try:
                check(message(proc) == ["gate", proc.pid])
                with rt.transaction(manager.path) as db:
                    check(events(db, t) == {"reserve": 1, "send": 1} and rt.now_ms() < end)
                    append(db, t, "gate", proc.pid)
                    if mode != "claim":
                        append(db, t, "permit")
                if mode == "exit":
                    proc.stdin.write("go\n")
                    proc.stdin.flush()
                    event, child, code = message(proc)
                    check(event == "exit" and type(code) is int)
                    with rt.transaction(host) as db:
                        row = rt.existing(db, (t.namespace, t.actor, t.operation))
                        check(row["state"] == "running")
                    with rt.transaction(manager.path) as db:
                        append(db, t, "started", row["started"])
                        append(db, t, "pid", child)
                        append(db, t, "child", code)
                        append(db, t, "ended", rt.now_ms())
                proc.kill()
                status = proc.wait(timeout=5)
                check(status == -signal.SIGKILL)
                with rt.transaction(manager.path) as db:
                    append(db, t, "reaped", proc.pid)
                    append(db, t, "parent", status)
                    if mode == "claim":
                        # Positive evidence: a blocked receiver died before permission.
                        append(db, t, "fenced")
            finally:
                # EOF also unblocks a worker after an observation error.
                proc.stdin.close()

    manager.launch(t, t.actor, send)
    return t


def resolve(folder, t):
    """A private supervisor operation. No network input, command, retry or new grant."""
    host, manager = folder / "host.db", folder / "manager.db"
    if not (host.is_file() and manager.is_file()):
        return "pending"
    try:
        with rt.transaction(manager) as db:
            # One atomic write to two local rollback-journal databases.
            db.execute("ATTACH DATABASE ? AS host", (str(host),))
            for schema in ("main", "host"):
                check(db.execute(f"PRAGMA {schema}.journal_mode").fetchone()[0] == "delete")
            binding = t.encode()
            attempt = db.execute("""SELECT expires FROM attempt
                WHERE binding=? AND lane=? AND ns=? AND slot=? AND op=? AND generation=? AND reservation=?""",
                (binding, lane(t), t.namespace, t.pool, t.operation, t.assignment, t.reservation)).fetchone()
            check(attempt and t.step == "test")
            key = t.namespace, t.actor, t.operation
            row = db.execute("SELECT * FROM host.launches WHERE ns=? AND actor=? AND op=?", key).fetchone()
            check(row and row["reservation"] == t.reservation)
            proof = events(db, t)
            if "release" in proof:
                # Do not reapply a previous resolution to a restored pending row.
                if ("unused" in proof and row["state"] == "unused" and row["pool"] is None or
                        "settle" in proof and row["state"] == "finished" and row["code"] == proof["final"]):
                    return "recorded"
                return "pending"
            check(row["pool"] == t.pool and row["code"] is None and row["finished"] is None)
            check(rt.available_task(db, key, expected=t))
            live = db.execute("SELECT expires FROM host.live WHERE binding=?", (binding,)).fetchone()
            check(live and live[0] == attempt[0] and not rt.reason(db, t, owned=True))
            gate = proof["gate"]
            check(type(gate) is int and gate > 0)
            base = dict(reserve=1, send=1, gate=gate, reaped=gate, parent=-signal.SIGKILL)
            if row["state"] == "claimed":
                check(proof == dict(base, fenced=1) and row["started"] is None)
                check(not os.path.lexists(folder / (t.operation + ".jsonl")))
                db.execute("UPDATE host.live SET enabled=0 WHERE binding=?", (binding,))
                # Keep the original immutable ticket, reservation and operation.
                # A tombstone cannot be reissued or charged against the pool.
                db.execute("UPDATE host.launches SET state='unused',pool=NULL "
                           "WHERE ns=? AND actor=? AND op=?", key)
                append(db, t, "revoke")
                append(db, t, "unused")
                state = "unused"
            elif row["state"] == "running":
                pid, code, ended = proof["pid"], proof["child"], proof["ended"]
                check(all(type(v) is int for v in (pid, code, ended, row["started"])))
                check(pid > 0 and pid != gate and row["started"] <= ended <= rt.now_ms())
                check(proof == dict(base, permit=1, started=row["started"], pid=pid, child=code, ended=ended))
                # Cross-check the independent Popen and wait monitor against
                # the process observed at _wait return. Never infer success from absence.
                log = folder / (t.operation + ".jsonl")
                argv = [sys.executable, "-E", "-s", "-B", *tr.MANIFEST["test"]]
                # Compare this recorder's exact format. Decoding JSON first
                # would silently ignore conflicting duplicate keys.
                records = [dict(pid=pid, ticket=binding, argv=argv), dict(pid=pid, code=code)]
                expected = "".join(json.dumps(record) + "\n" for record in records).encode()
                check(not log.is_symlink() and log.is_file())
                with log.open("rb") as source:
                    check(source.read(len(expected) + 1) == expected)
                db.execute("UPDATE host.launches SET state='finished',finished=?,code=? "
                           "WHERE ns=? AND actor=? AND op=?", (ended, code, *key))
                append(db, t, "final", code)
                append(db, t, "settle")
                state = "finished"
            else:
                return "pending"
            check(rt.now_ms() < attempt[0])
            append(db, t, "release")
            return state
    except (ValueError, OSError, sqlite3.Error, TypeError, KeyError):
        return "pending"


def charges(folder, t):
    with rt.transaction(folder / "host.db") as db:
        return db.execute("SELECT COUNT(*) FROM launches WHERE ns=? AND pool=?",
                          (t.namespace, t.pool)).fetchone()[0]


def replay(folder, t):
    return tr.dispatch(folder / "host.db", t)


def trial(folder, mode):
    host = folder / "host.db"
    t = interrupt(folder, mode)
    before = replay(folder, t)
    starts, _ = tr.journal(host, t)
    result = resolve(folder, t)
    after = replay(folder, t)
    check(after["state"] == result and resolve(folder, t) == "recorded")
    total, checks = tr.journal(host, t)
    received = 0
    if result == "finished":
        view = tr.h.collect(host, t, checks, [])
        for who in tr.PROFILE.recipients:
            tr.deliver(folder, view, who)
        receipts = tr.recover(folder)
        check(tr.h.collect(host, t, checks, receipts)["state"] == "received")
        received = len(receipts)
    history = Supervisor(folder / "manager.db").history(t)
    return dict(before=before["state"], state=result, code=after["code"], starts=starts,
                extra=total-starts, charges=charges(folder, t), released=history.get("release", 0),
                settled=history.get("settle", 0), recipients=received)


if __name__ == "__main__":
    if sys.argv[1:2] == ["worker"]:
        worker(*sys.argv[2:])
    else:
        for case in ("claim", "exit"):
            with TemporaryDirectory() as tmp:
                print(json.dumps(trial(Path(tmp), case)))
