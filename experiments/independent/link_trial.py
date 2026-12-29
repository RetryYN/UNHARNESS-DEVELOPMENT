"""AT-33. Real loopback TCP on one Linux host, no external peer or persistent listener."""
from contextlib import contextmanager
from dataclasses import replace
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
import transfer_trial as tr
from transfer import Supervisor, rt


def valid_for(local, expiry, bound):
    """Provisional receive-time check only. A missing bound cannot prove remaining time."""
    return type(bound) is int and bound >= 0 and local + bound < expiry


def pair():
    # Close the listener before passing either socket to the trial. Accept only our own client.
    with socket.socket() as listener:
        listener.settimeout(5)
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        client = socket.create_connection(listener.getsockname(), timeout=10)
        server, peer = listener.accept()
    if client.getsockname() != peer:
        client.close()
        server.close()
        raise RuntimeError("unexpected peer")
    server.setblocking(True)
    return client, server


def frames(wire):
    """A killed Windows peer resets the connection where Linux closes it. Both only end this link."""
    try:
        yield from wire
    except ConnectionResetError:
        return


def monitor(actor, control, mode):
    """Reuse the terminal's dispatch, stop, adoption and receipt logic without a network service."""
    save = tr.terminal_evidence

    def intercept(t, exits=None):
        # Only interrupt after the OS has reaped both real processes.
        complete = exits and set(exits) == {"parent", "child"}
        if complete and mode == "before":
            os._exit(85)
        result = save(t, exits)
        if complete and mode == "after":
            os._exit(86)
        return result

    def connections():
        while True:
            _, fds, *_ = socket.recv_fds(control, 1, 1)
            if not fds:
                return
            with socket.socket(fileno=fds[0]) as peer, peer.makefile("rb") as wire:
                for frame in frames(wire):
                    if not frame.endswith(b"\n"):
                        break
                    msg = json.loads(frame)
                    if msg["action"] == "launch":
                        # Inject a known offset on this clock only. Preserve the real runtime clock.
                        now = rt.now_ms() + (-500 if actor == "A" else 500)
                        if not valid_for(now, msg["expires"], 500):
                            peer.sendall(b'"clock"\n')
                            continue

                    def respond(data):
                        try:
                            if msg.get("drop"):
                                peer.shutdown(socket.SHUT_WR)
                            else:
                                peer.sendall(json.dumps(data).encode() + b"\n")
                        except (BrokenPipeError, ConnectionResetError):
                            pass  # The reply is lost. Work and its records stay with this terminal.

                    tr.emit = respond
                    yield frame

    tr.terminal_evidence = intercept
    sys.stdin = connections()
    tr.endpoint(actor)


@contextmanager
def terminal(folder, actor, mode, *, connect=pair, prefix=()):
    """The private descriptor channel installs sockets only. All test frames travel over TCP.
    A trial can supply its own isolated route, or a wrapper that owns the terminal's processes."""
    path = folder / actor
    path.mkdir()
    control, remote = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    program = [*prefix, sys.executable, "-I", "-B", __file__, actor, str(remote.fileno()), mode]
    with control, remote, subprocess.Popen(program, cwd=path, env={}, pass_fds=(remote.fileno(),)) as proc:
        remote.close()
        client = wire = None

        def close():
            nonlocal wire, client
            if client:
                wire.close()
                client.close()
                client = wire = None

        def send(action, t, *, partial=False, **fields):
            nonlocal wire, client
            if not client:
                client, server = connect()
                with server:
                    socket.send_fds(control, [b"+"], [server.fileno()])
                wire = client.makefile("rb")
            packet = json.dumps(dict(action=action, ticket=json.loads(t.encode()), **fields)).encode()
            if partial:
                client.sendall(packet[:len(packet)//2])
                client.shutdown(socket.SHUT_WR)
            else:
                client.sendall(packet + b"\n")

            def receive():
                line = wire.readline()
                if line:
                    return json.loads(line)
                close()
                return "disconnected"
            return receive

        send.pid = proc.pid
        try:
            yield send
        finally:
            close()
            control.close()
            tr.expect(proc.wait(timeout=12) == {"before": 85, "after": 86, "killed": -9}.get(mode, 0), "terminal exit")


def reload(folder, t, *, connect=pair):
    """Fresh observer process over a new loopback connection, read only the original ticket."""
    client, peer = connect()
    with client, peer, subprocess.Popen([*tr.SCRIPT, "receipts"], cwd=folder/t.actor, env={},
                                        stdin=peer, stdout=peer) as proc:
        peer.close()
        client.sendall(t.encode().encode())
        client.shutdown(socket.SHUT_WR)
        with client.makefile("rb") as wire:
            result = json.loads(wire.readline())
        tr.expect(proc.wait(timeout=5) == 0, "read terminal receipt")
        return result


def run(folder, mode):
    a, b = tr.tickets()
    db = folder/"control.db"
    host, until = Supervisor(db), rt.now_ms() + 60000
    partial = mode == "partial"
    expect = tr.expect
    with terminal(folder, "B", "normal") as second:
        with terminal(folder, "A", mode) as first:
            expect(host.reserve(a, until) == "reserved", "reserve")
            expect(first("install", a, expires=until)() == "installed", "install")
            send = lambda t, end: first("launch", t, expires=end, drop=True, partial=partial)
            expect(host.launch(a, "A", send) == "disconnected", "lost dispatch")
            host = Supervisor(db)
            expect(host.launch(a, "A", send) == "reconcile", "uncertain send")
            expect(host.reserve(b, until, a) == "unconfirmed", "no early retry")
            # Work on B can continue while the supervisor has no channel to A.
            aux = second("independent", b)()
            expect(aux["state"] == "finished" and aux["code"] == 0, "recovery")
            retry = None
            if not partial:
                retry = first("launch", a, expires=until)()
                expect(retry == "existing", "duplicate frame")
                expect(host.revoke(a) and first("revoke", a)(), "stop A")
                parent = first("parent_first", a)()
                expect(host.report(a, "A", "parent", parent["parent"]) == "pending", "live child")
                expect(host.reserve(b, until, a) == "unconfirmed", "child still alive")
                expect(first("orphan_exit", a)() == "disconnected", "monitor loss")
        host = Supervisor(db)
        expect(host.reserve(b, until, a) == "unconfirmed", "before restart")
        expect(not reload(folder, replace(a, assignment="old")), "stale receipt")
        saved = reload(folder, a)
        for role, code in saved.items():
            host.report(a, "A", role, code)
        if mode == "after":
            expect(host.reserve(b, until, a) == "reserved", "reassign")
            expect(second("install", b, expires=until)() == "installed", "new grant")
            launch = lambda t, end: second("launch", t, expires=end)
            expect(host.launch(b, "B", launch) == "started", "start B")
            expect(launch(b, until)() == "existing", "duplicate B")
            result = second("complete", b)()
            expect(result == dict(parent=0, child=0), "B completed")
            for role, code in result.items():
                host.report(b, "B", role, code)
        else:
            expect(host.reserve(b, until, a) == "unconfirmed", "incomplete proof")
            expect(not {"settle", "final", "release"} & host.history(a).keys(), "premature release")
    starts = []
    for t in (a, b):
        log = folder/t.actor/"observed.jsonl"
        observed = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
        with rt.transaction(folder/t.actor/tr.LOCAL) as local:
            launches = local.execute("SELECT count(*) FROM launches WHERE actor=?", (t.actor,)).fetchone()[0]
        expect(len(observed) == launches and all(
            r[0] == t.operation and r[3] == ["tools/check_vmodel_docs.py"] for r in observed
        ), "terminal evidence mismatch")
        starts.append(launches)
    with rt.transaction(folder/"B"/tr.LOCAL) as db_b:
        recovered = db_b.execute("SELECT count(*) FROM launches WHERE op='restore' AND state='finished' AND code=0").fetchone()[0]
    return dict(mode=mode, starts=starts, settled=[host.history(t).get("settle", 0) for t in (a,b)],
                saved=len(saved), recovery=recovered, retry=retry)


if __name__ == "__main__":
    if len(sys.argv) == 4:
        with socket.socket(fileno=int(sys.argv[2])) as incoming:
            monitor(sys.argv[1], incoming, sys.argv[3])
    else:
        for case in ("partial", "before", "after"):
            with TemporaryDirectory() as temp:
                print(json.dumps(run(Path(temp), case)))
