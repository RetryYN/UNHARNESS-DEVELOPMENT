"""AT-33. The manager on Windows, terminals A and B in WSL. Two kernels, two clocks, one PC.

    py -3.14 -B experiments/independent/cross_os.py RUNNER

RUNNER starts a command of this checkout in Linux and passes standard input through. The Linux side
listens on 127.0.0.1 for this run only, and accepts connections that carry the key sent over that input.
"""
from contextlib import contextmanager
import hmac
import json
from pathlib import Path
import secrets
import select
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import link_trial
from transfer import Supervisor, rt

tr = link_trial.tr
expect = tr.expect
CASES = ("after-reply", "before-reply")  # When the manager process is terminated.
KEY = 32
SYNC = 200


def exactly(sock, size):
    data = b""
    while len(data) < size and (part := sock.recv(size - len(data))):
        data += part
    return data


def serve():
    """Linux side. One monitor process and ledger for each device of each case."""
    key = sys.stdin.readline().strip().encode()
    expect(len(key) == KEY, "missing key")
    doors, running = {}, []
    with TemporaryDirectory() as tmp, socket.socket() as listener:
        for i, _ in enumerate(CASES):
            for actor in "AB":
                path = Path(tmp) / str(i) / actor
                path.mkdir(parents=True)
                control, remote = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                with remote:
                    running.append(subprocess.Popen(
                        [sys.executable, "-I", "-B", link_trial.__file__, actor, str(remote.fileno()), "normal"],
                        cwd=path, env={}, stdin=subprocess.DEVNULL, pass_fds=(remote.fileno(),)))
                doors[f"{actor}{i}".encode()] = control
        listener.bind(("127.0.0.1", 0))
        listener.listen(8)
        print(json.dumps(dict(port=listener.getsockname()[1], target=rt.baseline())), flush=True)
        while listener in select.select([listener, sys.stdin], [], [])[0]:
            peer, _ = listener.accept()
            with peer:
                peer.settimeout(5)
                try:
                    hello = exactly(peer, KEY + 2)
                    role = hello[KEY:]
                    if not hmac.compare_digest(hello[:KEY], key):
                        continue
                    if role == b"--":
                        while peer.recv(1):
                            peer.sendall(time.time_ns().to_bytes(8, "big"))
                    elif role == b"??":
                        rows = {p.parent.name + p.name: starts(p) for p in Path(tmp).glob("*/*")}
                        peer.sendall(json.dumps(rows).encode() + b"\n")
                    elif role in doors:
                        peer.setblocking(True)
                        socket.send_fds(doors[role], [b"+"], [peer.fileno()])
                except OSError:
                    continue
        for control in doors.values():
            control.close()
        print(json.dumps([proc.wait(timeout=12) for proc in running]), flush=True)


def starts(folder):
    log = folder / "observed.jsonl"
    rows = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    return [r[0] for r in rows if r[3] == ["tools/check_vmodel_docs.py"]]


def reach(port, key, role):
    client = socket.create_connection(("127.0.0.1", port), timeout=15)
    client.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    client.sendall((key + role).encode())
    return client


@contextmanager
def device(port, key, role):
    with reach(port, key, role) as client, client.makefile("rb") as wire:
        def send(action, t, **fields):
            frame = dict(action=action, ticket=json.loads(t.encode()), **fields)
            client.sendall(json.dumps(frame).encode() + b"\n")
            return lambda: json.loads(wire.readline() or '"disconnected"')
        yield send


def clock(port, key):
    """Bounds from the quickest exchange. The one-way delay is unknown, so half the trip is the error."""
    best = None
    with reach(port, key, "--") as client:
        for _ in range(SYNC):
            before, tick = time.time_ns(), time.perf_counter_ns()
            client.sendall(b"?")
            remote = int.from_bytes(exactly(client, 8), "big")
            trip = time.perf_counter_ns() - tick
            if best is None or trip < best[0]:
                best = trip, remote - (before + trip // 2)
    trip, offset = best
    return dict(offset_ms=round(offset / 1e6, 3), error_ms=round(trip / 2e6, 3))


def manager():
    """A separate Windows process. It is terminated by the test and never closes anything itself."""
    msg = json.loads(sys.stdin.readline())
    a, _ = tr.tickets()
    with device(msg["port"], msg["key"], msg["role"]) as first:
        def send(t, expiry):
            receive = first("launch", t, expires=expiry)

            def wait():
                if msg["case"] == "before-reply":
                    # Let the reply arrive in this process's buffer, unread.
                    tr.emit("sent")
                    time.sleep(60)
                return receive()
            return wait
        tr.emit(Supervisor(msg["db"]).launch(a, "A", send))
        time.sleep(60)


def scenario(folder, port, key, index, case):
    a, b = tr.tickets()
    db = folder / f"{case}.db"
    owner, end = Supervisor(db), rt.now_ms() + 60000
    row = dict(case=case)
    expect(owner.reserve(a, end) == "reserved", "reserve A")
    with device(port, key, f"A{index}") as first:
        expect(first("install", a, expires=end)() == "installed", "install A")
    with subprocess.Popen([sys.executable, "-B", __file__, "manager"], text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        print(json.dumps(dict(port=port, key=key, role=f"A{index}", case=case, db=str(db))),
              file=proc.stdin, flush=True)
        row["manager"] = json.loads(proc.stdout.readline())
        if case == "before-reply":
            time.sleep(2)
        proc.kill()
    owner = Supervisor(db)
    if row["manager"] not in ("started", "sent"):
        return dict(row, released=owner.reserve(b, end, a))
    expect(owner.launch(a, "A", None) == "reconcile", "uncertain send")
    expect(owner.reserve(b, end, a) == "unconfirmed", "no early retry")
    with device(port, key, f"B{index}") as second:
        other = second("independent", b)()
        expect(other["state"] == "finished" and other["code"] == 0, "separate recovery")
        with device(port, key, f"A{index}") as first:
            row["again"] = first("launch", a, expires=end)()
            if row["again"] != "existing":
                return row
            expect(owner.revoke(a) and first("revoke", a)(), "stop A")
            code = first("parent_first", a)()["parent"]
            expect(owner.report(a, "A", "parent", code) == "pending", "live child")
            expect(owner.reserve(b, end, a) == "unconfirmed", "child still alive")
            code = first("orphan_exit", a)()["child"]
            expect(owner.report(a, "A", "child", code) == "closed", "two exits")
        expect(owner.reserve(b, end, a) == "reserved", "new assignment")
        expect(second("install", b, expires=end)() == "installed", "install B")
        launch = lambda t, expiry: second("launch", t, expires=expiry)
        expect(owner.launch(b, "B", launch) == "started", "start B")
        expect(launch(b, end)() == "existing", "duplicate B")
        final = second("complete", b)()
        expect(final == dict(parent=0, child=0), "complete B")
        for role, code in final.items():
            owner.report(b, "B", role, code)
    return dict(row, recovery=1, settled=[owner.history(t).get("settle", 0) for t in (a, b)])


def run(runner):
    key = secrets.token_hex(KEY // 2)
    remote = [runner, "python3", "-B", "experiments/independent/cross_os.py", "serve"]
    with TemporaryDirectory() as tmp, subprocess.Popen(
            remote, cwd=rt.ROOT, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as far:
        print(key, file=far.stdin, flush=True)
        try:
            ready = json.loads(far.stdout.readline())
            port = ready["port"]
            result = dict(same_input=ready["target"] == rt.baseline(), clock=[clock(port, key)])
            result["cases"] = [scenario(Path(tmp), port, key, i, case) for i, case in enumerate(CASES)]
            result["clock"].append(clock(port, key))
            with reach(port, key, "??") as client, client.makefile("rb") as wire:
                seen = json.loads(wire.readline())
            for i, row in enumerate(result["cases"]):
                row["starts"] = [len(seen[f"{i}{actor}"]) for actor in "AB"]
        finally:
            far.stdin.close()
        result["terminals"] = json.loads(far.stdout.readline())
        expect(far.wait(timeout=20) == 0, "Linux side")
    # The bound that the terminals assume. A real pair of machines has to measure its own.
    known = all(abs(c["offset_ms"]) + c["error_ms"] < 500 for c in result["clock"])
    result["passed"] = (result["same_input"] and known and not any(result["terminals"]) and all(
        (c["starts"], c.get("settled"), c.get("recovery")) == ([1, 1], [1, 1], 1) for c in result["cases"]))
    return result


if __name__ == "__main__":
    if sys.argv[1:] == ["serve"]:
        serve()
    elif sys.argv[1:] == ["manager"]:
        manager()
    elif len(sys.argv) == 2:
        outcome = run(sys.argv[1])
        for case in outcome.pop("cases"):
            print(json.dumps(case))
        print(json.dumps(outcome))
        sys.exit(not outcome["passed"])
    else:
        sys.exit(__doc__)
