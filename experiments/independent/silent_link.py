"""AT-33. One Linux host, silence on an open TCP connection and loss of the terminal's own monitor.

Every case runs in private user, PID and network namespaces. Each device has its own veth link, and
netem discards packets on that link only. No root, external address, host route or OS clock is touched.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import signal
import socket
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from failover import call, permit, reclaim_disabled, refund, request
from late_transfer import Fence
from link_trial import reload, terminal, tr
from transfer import Supervisor, rt

CASES = ("unguarded", "cancel-first", "request-first", "expired", "reply", "power", "monitor", "request-proved")
WAIT = 1.0  # The manager's own patience. TCP alone reports nothing in this time.
expect = tr.expect


class Device:
    """One simulated machine. The manager keeps the outer end of its link."""
    def __init__(self, name, subnet):
        self.near, self.far = "uh-near-" + name, "uh-far-" + name
        self.address = f"10.90.{subnet}.2"
        self.last = None
        home = os.open("/proc/thread-self/ns/net", os.O_RDONLY)
        os.unshare(os.CLONE_NEWNET)
        self.ns = os.open("/proc/thread-self/ns/net", os.O_RDONLY)
        os.setns(home)
        self.home = home
        self.sh(False, "ip", "link", "add", self.near, "type", "veth", "peer", "name", self.far)
        subprocess.run(["ip", "link", "set", self.far, "netns", f"/proc/self/fd/{self.ns}"],
                       check=True, pass_fds=(self.ns,))
        for inside, end, host in ((False, self.near, 1), (True, self.far, 2)):
            self.sh(inside, "ip", "addr", "add", f"10.90.{subnet}.{host}/30", "dev", end)
            self.sh(inside, "ip", "link", "set", end, "up")

    def sh(self, inside, *args):
        enter = (lambda: os.setns(self.ns)) if inside else None
        subprocess.run(args, check=True, preexec_fn=enter)

    def silence(self, *, outgoing=False, incoming=False):
        """Directions are the manager's. Dropped packets never produce an error or a reset."""
        for inside, end, wanted in ((False, self.near, outgoing), (True, self.far, incoming)):
            if wanted:
                self.sh(inside, "tc", "qdisc", "add", "dev", end, "root", "netem", "loss", "100%")

    def heal(self):
        for inside, end in ((False, self.near), (True, self.far)):
            # Restores the default queue. "del" fails where this direction was never cut.
            self.sh(inside, "tc", "qdisc", "replace", "dev", end, "root", "pfifo")
            self.sh(inside, "tc", "qdisc", "del", "dev", end, "root")

    def connect(self):
        # The terminal's socket belongs to its own network. Accept only our own client.
        os.setns(self.ns)
        try:
            listener = socket.socket()
        finally:
            os.setns(self.home)
        with listener:
            listener.settimeout(5)
            listener.bind((self.address, 0))
            listener.listen(1)
            client = socket.create_connection(listener.getsockname(), timeout=10)
            server, peer = listener.accept()
        expect(client.getsockname() == peer, "unexpected peer")
        server.setblocking(True)
        self.last = client
        return client, server


def quiet(sock, seconds=WAIT):
    """No reply, no close and no error. The kernel still calls the connection established."""
    expect(not select.select([sock], [], [], seconds)[0], "the link was not silent")
    return tcp(sock)


def tcp(sock):
    raw = sock.getsockopt(socket.IPPROTO_TCP, socket.TCP_INFO, 104)
    state, _, retransmits, *_ = raw[:8]
    return dict(established=state == 1, unacked=struct.unpack_from("5I", raw, 8)[4],
                retransmits=retransmits)


def family(pid):
    """Live descendants, read from outside the simulated machine."""
    found = []
    for task in Path(f"/proc/{pid}/task").iterdir():
        for child in map(int, (task / "children").read_text().split()):
            found += [child, *family(child)]
    return found


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


def until(done, reason, seconds=10):
    limit = time.monotonic() + seconds
    while not done():
        expect(time.monotonic() < limit, reason)
        time.sleep(0.01)


def observed(folder, t):
    log = folder / t.actor / "observed.jsonl"
    rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    expect(all(r[0] == t.operation and r[3] == ["tools/check_vmodel_docs.py"] for r in rows), "unrelated child")
    return rows


def run(folder, case):
    expect(case in CASES, "unsupported case")
    a, b = tr.tickets()
    left, right = Device("a", 1), Device("b", 2)
    owner = Supervisor(folder / "controller.db")
    end = rt.now_ms() + (2500 if case == "expired" else 60000)
    fresh = rt.now_ms() + 60000
    expect(owner.reserve(a, end) == "reserved", "reserve A")
    result = dict(case=case)

    @contextmanager
    def while_silent(second):
        """The slot stays closed and unrelated work on B continues during the outage."""
        def held():
            expect(owner.reserve(b, fresh, a) == "unconfirmed", "reassigned without proof")
        held()
        other = second("independent", b)()
        expect(other["state"] == "finished" and other["code"] == 0, "separate recovery")
        result["recovery"] = 1
        yield
        held()

    def second_run(second):
        expect(owner.reserve(b, fresh, a) == "reserved", "new assignment")
        expect(second("install", b, expires=fresh)() == "installed", "install B")
        start = lambda t, expiry: second("launch", t, expires=expiry)
        expect(owner.launch(b, "B", start) == "started", "start B")
        expect(start(b, fresh)() == "existing", "duplicate B")
        final = second("complete", b)()
        expect(final == dict(parent=0, child=0), "complete B")
        for role, code in final.items():
            owner.report(b, "B", role, code)

    def guarded(second):
        """The existing receive guard. The terminal asks the manager again before it starts anything."""
        (folder / "A").mkdir()
        fence = Fence(folder / "independent.db") if case == "request-proved" else None
        if fence:
            fence.install(a, end)
        expect(call(folder, a, end, "install", connect=left.connect) == "installed", "install A")
        mode = "guarded" if fence else "permit-lost"
        with request(folder, a, end, "launch", mode, connect=left.connect) as (client, packet, receive):
            left.silence(outgoing=True)

            def send(t, expiry):
                client.sendall(packet)
                return lambda: quiet(client)
            result["tcp"] = owner.launch(a, "A", send)
            if fence:
                expect(fence.stop(a, end), "withdraw independent authority")
            expect(owner.revoke(a), "withdraw A")
            with while_silent(second):
                expect(not observed(folder, a), "a lost request started work")
            if case == "expired":
                time.sleep(max(0, end - rt.now_ms() + 5) / 1000)
            if case == "cancel-first":
                # The next retransmission is at least as far away as the last interval. Use that gap.
                count = tcp(client)["retransmits"]
                until(lambda: tcp(client)["retransmits"] > count, "no retransmission")
                left.heal()
                proof = call(folder, a, end, "cancel", connect=left.connect)
                expect(tcp(client)["unacked"], "the old request was delivered before the cancellation")
                late = receive()
            else:
                left.heal()
                late = receive()  # Nothing was sent again. The kernel delivers the original bytes.
                if case in ("request-first", "request-proved"):
                    expect(late == dict(entered=a.encode(), expires=end), "handoff request")
                    expect(not permit(owner, a, "A", late), "permission after withdrawal")
                    late = "refused"
                if fence:
                    expect(call(folder, a, end, "disable", "lose-proof", connect=left.connect) is None,
                           "lost disable acknowledgement")
                    expect(owner.reserve(b, fresh, a) == "unconfirmed", "missing acknowledgement")
                    proof = call(folder, a, end, "disable", connect=left.connect)
                else:
                    proof = call(folder, a, end, "cancel", connect=left.connect)

        def reclaim():
            if fence:
                return reclaim_disabled(owner, a, "A", proof, fence)
            return refund(owner, a, "A", proof)

        result.update(late=late, returned=int(reclaim()))
        expect(not reclaim(), "duplicate refund")
        if result["returned"]:
            second_run(second)
        else:
            expect(owner.reserve(b, fresh, a) == "unconfirmed", "unproven release")

    def plain(second):
        """The earlier terminal has no second check. Only its exit records can release the slot."""
        lost = case in ("power", "monitor")
        # A PID namespace is this simulated machine's power switch: all its processes end at once.
        prefix = ("unshare", "--pid", "--fork", "--kill-child") if case == "power" else ()
        with terminal(folder, "A", "killed" if lost else "normal", connect=left.connect, prefix=prefix) as first:
            expect(first("install", a, expires=end)() == "installed", "install A")
            if not lost:
                left.silence(outgoing=case == "unguarded", incoming=case == "reply")
            box = []

            def send(t, expiry):
                box.append(first("launch", t, expires=expiry))
                return box[0] if lost else lambda: quiet(left.last)
            sent = owner.launch(a, "A", send)
            if lost:
                expect(sent == "started", "start A")
                parent, child = family(first.pid)[-2:]
                expect(alive(parent) and alive(child), "live work")
                if case == "power":
                    left.silence(outgoing=True, incoming=True)
                    os.kill(first.pid, signal.SIGKILL)
                    until(lambda: not alive(parent) and not alive(child), "processes outlived the machine")
                    result["tcp"] = quiet(left.last)
                    result["work_alive"] = False
                    with while_silent(second):
                        pass
                    left.heal()
                else:
                    os.kill(parent, signal.SIGSTOP)  # Hold the order: the monitor ends first.
                    os.kill(first.pid, signal.SIGKILL)
                    until(lambda: not alive(first.pid), "monitor")
                    result["work_alive"] = alive(parent) and alive(child)
                    with while_silent(second):
                        pass
                    os.kill(parent, signal.SIGCONT)
                    until(lambda: not alive(parent) and not alive(child), "orphans")
            else:
                result["tcp"] = sent
                if case == "unguarded":
                    expect(owner.revoke(a), "withdraw A")
                with while_silent(second):
                    expect(len(observed(folder, a)) == int(case == "reply"), "start during silence")
                left.heal()
                result["late"] = box[0]()
                expect(result["late"] == "started", "late reply")
                expect(first("launch", a, expires=end)() == "existing", "second start")
                if case == "reply":
                    expect(owner.revoke(a), "withdraw A")
                first("revoke", a)()
                code = first("parent_first", a)()["parent"]
                expect(owner.report(a, "A", "parent", code) == "pending", "live child")
                expect(owner.reserve(b, fresh, a) == "unconfirmed", "child still alive")
                code = first("orphan_exit", a)()["child"]
                expect(owner.report(a, "A", "child", code) == "closed", "two exits")
                second_run(second)
        if lost:
            # A fresh process on the same disk. The old command is delivered once more.
            again = subprocess.run([*tr.SCRIPT, "job", "A", a.operation], cwd=folder / "A", env={},
                                   capture_output=True, text=True, timeout=15, check=True)
            result["local_state"] = json.loads(again.stdout)["result"]["state"]
            saved = reload(folder, a, connect=left.connect)
            result["saved"] = len(saved)
            for role, code in saved.items():
                owner.report(a, "A", role, code)
            owner.revoke(a)
            expect(owner.reserve(b, fresh, a) == "unconfirmed", "released without two exits")

    with terminal(folder, "B", "normal", connect=right.connect) as second:
        (guarded if case in ("cancel-first", "request-first", "request-proved", "expired") else plain)(second)

    rows = [observed(folder, t) for t in (a, b)]
    if case == "unguarded":
        with rt.transaction(owner.path) as db:
            at = db.execute("SELECT at FROM event WHERE binding=? AND kind='revoke'", (a.encode(),)).fetchone()[0]
        result["started_after_revoke"] = rows[0][0][4] >= at
    result.update(starts=[len(r) for r in rows], settled=[owner.history(t).get("settle", 0) for t in (a, b)])
    return result


def isolated(case):
    """One process tree per case. Its end removes the links and every process inside."""
    done = subprocess.run(["unshare", "-Urnpf", "--kill-child", "--mount-proc",
                           sys.executable, "-I", "-B", __file__, case],
                          capture_output=True, text=True, timeout=90)
    if done.returncode:
        raise RuntimeError(done.stderr[-2000:])
    return json.loads(done.stdout)


def every(cases=CASES):
    """Cases share no namespace, ledger or link, so they can overlap."""
    with ThreadPoolExecutor(4) as workers:
        return list(workers.map(isolated, cases))


if __name__ == "__main__":
    if len(sys.argv) == 2:
        with TemporaryDirectory() as temp:
            print(json.dumps(run(Path(temp), sys.argv[1])))
    else:
        for row in every():
            print(json.dumps(row), flush=True)
