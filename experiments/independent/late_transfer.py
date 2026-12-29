"""AT-10/32/33. One host, one protected reservation, no real grants or external peers."""
from contextlib import closing, ExitStack
import json
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from failover import Supervisor, call, expect, permit, refund, request, rt, terminal, tr

CASES = ("unsafe-delay", "withdrawn", "expired", "confirmed-exits",
         "unsafe-restore", "restored", "missing", "before-send", "unused")


class Fence:
    """Single-use authority outside the three restored databases, not a backup of any of them."""
    def __init__(self, path):
        self.path = path

    def install(self, ticket, expiry):
        # Only the initial fixture owner can provision this. A restart must not mint a new record.
        self.path.touch(exist_ok=False)
        with closing(self.connect()) as db, db:
            db.execute("CREATE TABLE guard(binding TEXT PRIMARY KEY, expiry INTEGER, state TEXT)")
            db.execute("INSERT INTO guard VALUES(?,?,'ready')", (ticket.encode(), expiry))

    def connect(self):
        return sqlite3.connect(self.path.absolute().as_uri()+"?mode=rw", uri=True)

    def move(self, t, expiry, transitions, *, live=False):
        if type(expiry) is not int:
            return False
        try:
            with closing(self.connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if live and rt.now_ms() >= expiry:
                    return False
                for old, new in transitions:
                    if db.execute("UPDATE guard SET state=? WHERE binding=? AND expiry=? AND state=?",
                                  (new, t.encode(), expiry, old)).rowcount:
                        return True
        except sqlite3.Error:
            return False
        return False

    def issue(self, t, expiry):
        return self.move(t, expiry, [("ready", "issued")], live=True)

    def take(self, t, expiry):
        return self.move(t, expiry, [("issued", "taken")], live=True)

    def stop(self, t, expiry):
        return self.move(t, expiry, [("ready", "unused"), ("issued", "held"), ("taken", "held")])

    def release(self, t, expiry):
        return self.move(t, expiry, [("unused", "returned")])


def admit(t, expiry):
    """A's receiver, after the last byte of the permission arrived on the private connection."""
    fence = Fence(Path("../independent.db"))
    # Consume the right durably before spawning. A failure after this commit cannot grant a retry.
    if not fence.take(t, expiry):
        return tr.emit("held")
    with ExitStack() as stack:
        try:
            with closing(fence.connect()) as db, db:
                # Serialize withdrawal with actual child creation, not with the duration of the job.
                db.execute("BEGIN IMMEDIATE")
                current = db.execute("SELECT state FROM guard WHERE binding=? AND expiry=?",
                                     (t.encode(), expiry)).fetchone()
                if current != ("taken",) or rt.now_ms() >= expiry:
                    return tr.emit("held")
                proc = stack.enter_context(subprocess.Popen(
                    [*tr.SCRIPT, "job", t.actor, t.operation], env={}, text=True,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE))
                if "child" not in tr.read_json(proc.stdout):
                    return tr.emit("held")
        except sqlite3.Error:
            return tr.emit("held")
        tr.emit("started")
        expect(sys.stdin.buffer.readline() == b"stop\n", "expected withdrawal")
        # The existing monitor releases its pause. The real Receiver notices local revocation.
        print("expire", file=proc.stdin, flush=True)
        result = tr.read_json(proc.stdout)["result"]
        expect(result["state"] == "stopped" and result["code"] < 0, "withdrawal did not stop A")
        tr.emit(dict(parent=proc.wait(timeout=5), child=result["code"]))


def send_decision(client, t, end, before_last=lambda: None):
    data = json.dumps(dict(permit=t.encode(), expires=end)).encode()+b"\n"
    mid = len(data)//2
    client.sendall(data[:mid])
    before_last()
    client.sendall(data[mid:])


def starts(folder, t):
    log = folder/t.actor/"observed.jsonl"
    rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    expect(all(row[0] == t.operation and row[3] == ["tools/check_vmodel_docs.py"] for row in rows),
           "unrelated child")
    return len(rows)


def run(folder, case):
    expect(case in CASES, "unsupported case")
    a, b = tr.tickets()
    (folder/"A").mkdir()
    owner = Supervisor(folder/"controller.db")
    fence = Fence(folder/"independent.db")
    end = rt.now_ms()+(1800 if case == "expired" else 60000)
    guarded = not case.startswith("unsafe-")
    restore = case in ("unsafe-restore", "restored", "missing", "before-send")
    missing = case in ("missing", "before-send")
    if guarded:
        fence.install(a, end)
    expect(owner.reserve(a, end) == "reserved", "reserve A")
    expect(call(folder, a, end, "install") == "installed", "install A")
    copies = [folder/"A"/tr.LOCAL, folder/"A"/"witness.db", owner.path]

    def rewind():
        for p in copies:
            shutil.copyfile(p.with_suffix(".saved"), p)

    def withdraw():
        if guarded:
            expect(fence.stop(a, end) == (not missing), "authority withdrawal")
        expect(owner.revoke(a, send_history_intact=not restore), "local withdrawal")

    def return_once(proof):
        return refund(owner, a, "A", proof, before_release=fence.release if guarded else None)

    # Quiescent snapshots: A is installed but has not crossed its gate. Save the
    # supervisor on either side of send intent and before writing the permission.
    for p in (copies if case == "before-send" else copies[:2]):
        shutil.copyfile(p, p.with_suffix(".saved"))
    mode = "guarded" if guarded else "killed"
    exits = replay = None
    with request(folder, a, end, "launch", mode) as (client, packet, receive):
        def send(t, expiry):
            if case == "unused":
                client.sendall(packet[:len(packet)//2])
                client.shutdown(socket.SHUT_WR)
            else:
                client.sendall(packet)
            return receive
        entered = owner.launch(a, "A", send)
        if case != "before-send":
            shutil.copyfile(owner.path, owner.path.with_suffix(".saved"))
        if case == "unused":
            expect(entered is None, "partial request reached the receiver")
        else:
            expect(permit(owner, a, "A", entered), "permission")
            if guarded:
                expect(fence.issue(a, end), "persist independent permission")

            def delay():
                if case in ("withdrawn", "unsafe-delay"):
                    withdraw()  # Intentionally do not deliver local invalidation to A yet.
                if case == "expired":
                    time.sleep(max(0, end-rt.now_ms()+5)/1000)

            send_decision(client, a, end, delay)
            first = receive()
            if not guarded:
                expect(first is None, "negative control lost its response")
            elif case in ("expired", "withdrawn"):
                expect(first == "held", "old permit accepted")
            else:
                expect(first == "started", "expected live child")
                if not restore:
                    withdraw()
                expect(call(folder, a, end, "cancel") == "unknown", "not provably unused")
                client.sendall(b"stop\n")
                exits = receive()
                expect(exits["parent"] == 0 and exits["child"] < 0, "missing actual exit")

    if restore:
        rewind()
        owner = Supervisor(owner.path)
        expected = {"reserve": 1} if case == "before-send" else {"reserve": 1, "send": 1}
        expect(owner.history(a) == expected, "permission not rolled back")
        if missing:
            fence.path.rename(folder/"offline.db")
        # Redeliver the original bytes to restored A before a fresh local cancellation.
        if guarded:
            with request(folder, a, end, "launch", mode) as (client, packet, receive):
                client.sendall(packet)
                expect(receive() == entered, "local entry did not rewind")
                send_decision(client, a, end)
                replay = receive()
                expect(replay == "held", "second launch")
            rewind()  # Also test the false unused report from the same snapshot.
    if case not in ("withdrawn", "unsafe-delay", "confirmed-exits"):
        withdraw()
    proof = call(folder, a, end, "cancel")
    misleading = restore and proof == dict(fenced=a.encode(), expires=end)
    expect(misleading == restore, "missing false proof from restored terminal")
    returned = int(return_once(proof))
    expect(not return_once(proof), "duplicate refund")
    fresh = rt.now_ms()+60000
    if case == "confirmed-exits":
        expect(owner.report(a, "A", "parent", exits["parent"]) == "pending", "missing child")
        expect(owner.reserve(b, fresh, a) == "unconfirmed", "one exit is not enough")
        expect(owner.report(a, "A", "child", exits["child"]) == "closed", "two exits")
    with terminal(folder, "B", "normal") as second:
        other = second("independent", b)()
        expect(other["state"] == "finished" and other["code"] == 0, "separate recovery")
        if returned or case == "confirmed-exits":
            expect(owner.reserve(b, fresh, a) == "reserved", "new assignment")
            expect(second("install", b, expires=fresh)() == "installed", "install B")
            launch = lambda t, deadline: second("launch", t, expires=deadline)
            expect(owner.launch(b, "B", launch) == "started", "start B")
            expect(launch(b, fresh)() == "existing", "duplicate B")
            expect(not owner.revoke(a), "late withdrawal")
            final = second("complete", b)()
            expect(final == {"parent": 0, "child": 0}, "complete B")
            for role, code in final.items():
                owner.report(b, "B", role, code)
        else:
            expect(owner.reserve(b, fresh, a) == "unconfirmed", "unsafe reassignment")
    settled = [owner.history(t).get("settle", 0) for t in (a, b)]
    if case == "unused":
        rewind()
        expect(owner.revoke(a, send_history_intact=False), "restored supervisor")
        proof = call(folder, a, end, "cancel")
        expect(isinstance(proof, dict) and not return_once(proof), "refund after rollback")
        expect(owner.reserve(b, fresh, a) == "unconfirmed", "second assignment after rollback")
    return dict(case=case, starts=[starts(folder, t) for t in (a, b)], returned=returned,
                settled=settled, recovery=1, misleading_proof=misleading, replay=replay)


if __name__ == "__main__":
    for name in CASES:
        with TemporaryDirectory() as tmp:
            print(json.dumps(run(Path(tmp), name)))
