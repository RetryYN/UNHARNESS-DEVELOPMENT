"""AT-10, 32, 33. A disposable receive guard for single-host, trusted TCP peers.
Keep the existing common receiver. The guard must see every launch for this grant.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import shutil
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
from link_trial import pair, terminal, tr, valid_for
from transfer import Supervisor, append, events, rt

expect = tr.expect


def permit(owner, t, peer, receipt):
    """Record the terminal handoff before returning a one-shot reply on this channel."""
    with rt.transaction(owner.path) as db:
        row = db.execute("SELECT expires FROM attempt WHERE binding=?", (t.encode(),)).fetchone()
        if (peer != t.actor or not row or events(db, t) != {"reserve": 1, "send": 1}
                or row["expires"] <= rt.now_ms() or not isinstance(receipt, dict)
                or type(receipt.get("expires")) is not int
                or receipt != dict(entered=t.encode(), expires=row["expires"])):
            return False
        append(db, t, "permit")
        return True


def refund(owner, t, peer, proof, *, before_release=None):
    """Only the trusted supervisor calls this with evidence from the original terminal."""
    return _refund(owner, t, peer, proof, "fenced", before_release)


def reclaim_disabled(owner, t, peer, proof, fence):
    """An entered grant needs a positive no-permission record outside the restore set."""
    return _refund(owner, t, peer, proof, "disabled", getattr(fence, "release", None))


def _refund(owner, t, peer, proof, kind, before_release):
    if kind == "disabled" and not callable(before_release):
        return False
    with rt.transaction(owner.path) as db:
        row = db.execute("SELECT expires FROM attempt WHERE binding=?", (t.encode(),)).fetchone()
        seen = events(db, t)
        if (peer != t.actor or not row or set(seen) != {"reserve", "send", "revoke"}
                or not isinstance(proof, dict) or type(proof.get("expires")) is not int
                or proof != {kind: t.encode(), "expires": row["expires"]}):
            return False
        if before_release is not None and before_release(t, row["expires"]) is not True:
            return False
        append(db, t, "unused")
        append(db, t, "release")
        return True


def transition(t, expiry, action, bound):
    """The launch and cancellation workers contend for the same durable capability."""
    with rt.transaction(tr.LOCAL) as db:
        # Preserve the witness outside of the runtime restore set. All contenders
        # use the same primary write lock. Both DBs are local, in rollback journal mode.
        gate = None
        if Path("witness.db").is_file():
            db.execute("ATTACH DATABASE 'witness.db' AS witness")
            gate = db.execute("SELECT phase FROM witness.gate WHERE binding=? AND expiry=?",
                              (t.encode(), expiry)).fetchone()
        live = db.execute("SELECT enabled FROM live WHERE ns=? AND run=? AND step=? "
                          "AND binding=? AND expires=?",
                          (t.namespace, t.run, t.step, t.encode(), expiry)).fetchone()
        if not live:
            return "unknown"
        if action == "launch":
            if not gate or gate["phase"] != "ready" or not live["enabled"]:
                return "fenced"
            if not valid_for(rt.now_ms() - 500, expiry, bound):
                return "clock"
            db.execute("UPDATE witness.gate SET phase='entered' WHERE binding=?", (t.encode(),))
            return "entered"

        # Disable late arrivals even if a non-start cannot be proved.
        db.execute("UPDATE live SET enabled=0 WHERE binding=?", (t.encode(),))
        if (not gate
                or not rt.available_task(db, (t.namespace, t.actor, t.operation), expected=t)
                or db.execute("SELECT 1 FROM launches WHERE ns=? AND ((actor=? AND op=?) OR reservation=?)",
                              (t.namespace, t.actor, t.operation, t.reservation)).fetchone()):
            return "unknown"
        if action == "disable":
            # Retain entered across retries. Disabled is never a standalone non-use receipt.
            return dict(disabled=t.encode(), expires=expiry) if gate["phase"] == "entered" else "unknown"
        if gate["phase"] not in ("ready", "fenced"):
            return "unknown"
        db.execute("UPDATE witness.gate SET phase='fenced' WHERE binding=?", (t.encode(),))
        return dict(fenced=t.encode(), expires=expiry)


def worker(mode):
    # Single request, on a socket inherited from the test. No listening service.
    frame = sys.stdin.buffer.readline()
    if not frame.endswith(b"\n"):
        return
    msg = json.loads(frame)
    t, end, action = rt.Ticket(**msg["ticket"]), msg["expires"], msg["action"]
    expect(t.actor == "A" and t.step == "test", "unrecognized fixture")
    if action == "install":
        tr.install(t, end)
        with rt.transaction("witness.db") as db:
            db.execute("CREATE TABLE gate(binding TEXT PRIMARY KEY, expiry INTEGER, phase TEXT)")
            db.execute("INSERT INTO gate VALUES(?,?,'ready')", (t.encode(), end))
        tr.emit("installed")
        return
    expect(action in ("launch", "cancel", "disable"), "unsupported action")
    reply = transition(t, end, action, None if mode == "unknown-clock" else 500)
    if mode == "lose-proof" and action in ("cancel", "disable"):
        os._exit(81)  # commit succeeded, no reply
    if reply != "entered":
        tr.emit(reply)
        return
    if mode == "handoff":
        os._exit(82)  # no evidence about the OS boundary
    expect(mode in ("killed", "permit-lost", "negative-control", "guarded"), "unexpected handoff")
    if mode != "negative-control":
        tr.emit(dict(entered=t.encode(), expires=end))
        decision = sys.stdin.buffer.readline()
        if not decision:
            return
        expect(json.loads(decision) == dict(permit=t.encode(), expires=end), "missing supervisor permit")
        if mode == "guarded":
            from late_transfer import admit
            return admit(t, end)
    with subprocess.Popen([*tr.SCRIPT, "job", t.actor, t.operation], env={}, text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        try:
            expect("child" in tr.read_json(proc.stdout), "check must have started")
            # The existing fixture kills and waits for its own stopped child first.
            print("child_first", file=proc.stdin, flush=True)
            expect(tr.read_json(proc.stdout)["child"] < 0, "abnormal child exit")
            proc.kill()
            expect(proc.wait(timeout=5) < 0, "abnormal parent exit")
        finally:
            proc.stdin.close()
    os._exit(83)  # terminal monitor disappears without saving any exit record


@contextmanager
def request(folder, t, end, action, mode="normal", *, connect=pair):
    """A fresh process and loopback connection each time, no external target."""
    client, peer = connect()
    packet = json.dumps(dict(ticket=json.loads(t.encode()), expires=end, action=action)).encode() + b"\n"
    with client, peer, subprocess.Popen([sys.executable, "-I", "-B", __file__, mode],
                                        cwd=folder/t.actor, env={}, stdin=peer, stdout=peer) as proc:
        peer.close()
        try:
            with client.makefile("rb") as wire:
                def receive():
                    reply = wire.readline()
                    return json.loads(reply) if reply else None
                yield client, packet, receive
        finally:
            client.close()
            expect(proc.wait(timeout=8) == {"lose-proof": 81, "handoff": 82, "killed": 83, "negative-control": 83}.get(mode, 0),
                   "unexpected terminal exit")


def call(folder, t, end, action, mode="normal", *, connect=pair):
    with request(folder, t, end, action, mode, connect=connect) as (client, packet, receive):
        client.sendall(packet)
        return receive()


def run(folder, mode):
    a, b = tr.tickets()
    (folder/"A").mkdir()
    owner, end = Supervisor(folder/"controller.db"), rt.now_ms() + 60000
    expect(owner.reserve(a, end) == "reserved", "reserve A")
    expect(call(folder, a, end, "install") == "installed", "grant A")
    restore = mode in ("rollback", "joint-rollback", "negative-control")
    if restore or mode == "stalled":
        shutil.copyfile(folder/"A"/tr.LOCAL, folder/"before.db")
    if mode in ("joint-rollback", "negative-control"):
        shutil.copyfile(folder/"A"/"witness.db", folder/"before-witness.db")
    delivery = "killed" if mode in ("rollback", "joint-rollback") else mode
    complete = delivery in ("handoff", "killed", "permit-lost", "unknown-clock", "negative-control")
    with terminal(folder, "B", "normal") as second, request(folder, a, end, "launch", delivery) as wire:
        client, packet, receive = wire
        mid = len(packet) // 2

        def send(t, expiry):
            expect((t, expiry) == (a, end), "wrong dispatch")
            client.sendall(packet if complete else packet[:mid])
            if mode == "stalled":
                return lambda: select.select([client], [], [], 0.05)[0]
            if not complete:
                client.shutdown(socket.SHUT_WR)
            if delivery in ("killed", "permit-lost"):
                def acknowledge():
                    expect(permit(owner, t, "A", receive()), "supervisor handoff")
                    if delivery == "permit-lost":
                        client.shutdown(socket.SHUT_WR)
                        return receive()
                    reply = dict(permit=t.encode(), expires=expiry)
                    client.sendall(json.dumps(reply).encode() + b"\n")
                    return receive()
                return acknowledge
            return receive

        result = owner.launch(a, "A", send)
        expect(result == "clock" if mode == "unknown-clock" else not result, "unexpected response")
        if restore:
            # Delivery has closed. Exercise a local restore with and without independent evidence.
            shutil.copyfile(folder/"before.db", folder/"A"/tr.LOCAL)
            if mode in ("joint-rollback", "negative-control"):
                shutil.copyfile(folder/"before-witness.db", folder/"A"/"witness.db")
        owner = Supervisor(owner.path)
        expect(owner.launch(a, "A", send) == "reconcile", "no automatic rerun")
        expect(owner.revoke(a), "manager withdrawal")
        expect(owner.reserve(b, end, a) == "unconfirmed", "premature release")
        if mode == "missing":
            (folder/"A"/"witness.db").rename(folder/"offline.db")
        expect(call(folder, a, end, "cancel", "lose-proof") is None, "reply loss")
        expect(owner.reserve(b, end, a) == "unconfirmed", "proof not received")
        other = second("independent", b)()
        expect(other["state"] == "finished" and other["code"] == 0, "separate recovery")
        proof = call(folder, a, end, "cancel")
        if mode in ("joint-rollback", "negative-control"):
            expect(proof == dict(fenced=a.encode(), expires=end), "rollback should mislead the terminal")
        refunded = refund(owner, a, "A", proof)
        owner = Supervisor(owner.path)
        expect(not refund(owner, a, "A", proof), "duplicate refund")
        if refunded:
            expect(owner.reserve(b, end, a) == "reserved", "fresh delegation")
            expect(second("install", b, expires=end)() == "installed", "install B")
            launch = lambda t, expiry: second("launch", t, expires=expiry)
            start = owner.launch(b, "B", launch)
            expect(start == "started", f"launch B: {start}")
            expect(launch(b, end)() == "existing", "duplicate B")
        else:
            expect(owner.reserve(b, end, a) == "unconfirmed", "unproven release")
        if mode == "stalled":
            # Rewind the main DB to an enabled grant while B is running, then
            # let the still-connected, delayed A request reach the receive guard.
            shutil.copyfile(folder/"before.db", folder/"A"/tr.LOCAL)
            client.sendall(packet[mid:])
            late = receive()
        else:
            late = call(folder, a, end, "launch")
        expect(late == "fenced", "late request")
        if refunded:
            final = second("complete", b)()
            expect(final == {"parent": 0, "child": 0}, "complete B")
            for role, code in final.items():
                owner.report(b, "B", role, code)
            expect(owner.history(b).get("final") == 0, "final B")
    starts = []
    for t in (a, b):
        wd = folder/t.actor
        with rt.transaction(wd/tr.LOCAL) as db:
            count = db.execute("SELECT count(*) FROM launches WHERE actor=?", (t.actor,)).fetchone()[0]
        log = wd/"observed.jsonl"
        rows = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
        missing = int(restore and t == a)
        expect(len(rows) == count + missing and all(
            r[0] == t.operation and r[3] == ["tools/check_vmodel_docs.py"] for r in rows
        ), "terminal observations")
        starts.append(len(rows))
    state = owner.history(a)
    expect(("release" in state) == refunded and "final" not in state, "wrong treatment of A")
    if mode == "permit-lost":
        expect("permit" in state and not starts[0], "uncertain permit")
    ambiguous = bool(starts[0] and refunded)
    expect(ambiguous == (mode == "negative-control"), "unexpected refund of started work")
    return dict(mode=mode, starts=starts, returned=state.get("unused", 0), late=late,
                settled=[owner.history(t).get("settle", 0) for t in (a, b)], recovery=int(other["code"] == 0),
                permit=state.get("permit", 0), unsafe_return=ambiguous)


if __name__ == "__main__":
    if len(sys.argv) == 2:
        worker(sys.argv[1])
    else:
        for case in ("partial", "stalled", "unknown-clock", "missing", "handoff", "permit-lost",
                     "killed", "rollback", "joint-rollback", "negative-control"):
            with TemporaryDirectory() as tmp:
                print(json.dumps(run(Path(tmp), case)))
