"""Linux, CPython 3.12+. Two simulated devices on private pipes, no TCP or external services."""
from contextlib import contextmanager
import ctypes
from dataclasses import replace
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from transfer import Supervisor, rt
from route import SAMPLE, compile_plan, read
from review import scope

SCRIPT = [sys.executable, "-I", "-B", str(Path(__file__).resolve())]
PLAN = compile_plan(read(SAMPLE.parent / "local.json"))
LOCAL = Path("terminal.db")


def tickets():
    a = rt.Ticket("trial", "offline", "migration", "A", "op1", "run1", rt.revision(PLAN),
                  rt.baseline(), "test", "g1", "reservation-1", "same-slot")
    return a, replace(a, actor="B", operation="op2", assignment="g2", reservation="reservation-2")


def expect(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def read_json(pipe, timeout=8):
    if not select.select([pipe], [], [], timeout)[0]:
        raise TimeoutError("trial pipe")
    return json.loads(pipe.readline())


def emit(data):
    print(json.dumps(data), flush=True)


def job(actor, operation):
    # Stop our own real child as soon as it is spawned: a slow commit must not let it
    # exit first. Hold it at the start of the runtime wait. The process under test and
    # its command remain unchanged. No PID from a client is signalled.
    held = []

    def stop(code, offset, result):
        if sys._getframe(2).f_code is not rt.Receiver.dispatch.__code__:
            return
        child = sys._getframe(1).f_locals["self"]
        try:
            os.kill(child.pid, signal.SIGSTOP)
            _, status = os.waitpid(child.pid, os.WUNTRACED)
            if not os.WIFSTOPPED(status):
                child.returncode = os.waitstatus_to_exitcode(status)  # Already reaped here.
            expect(os.WIFSTOPPED(status), "child exited before stop")
            held.append(child)
        except BaseException as error:
            # The receiver does not own the child yet, and it turns an OSError into a result.
            # If this kill fails too, the endpoint adopts and removes the child.
            try:
                child.kill()
                child.wait()
            finally:
                raise RuntimeError(f"child not held: {error}") from error

    def pause(code, offset):
        child = sys._getframe(1).f_locals["child"]
        expect(held == [child] and os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is None,
               "child not held")
        with open("observed.jsonl", "a") as log:
            print(json.dumps([operation, os.getpid(), child.pid, child.args[4:], rt.now_ms()]), file=log)
        emit(dict(child=child.pid))
        mode = sys.stdin.readline().strip()
        if mode == "child_first":
            child.kill()
            emit(dict(child=child.wait(timeout=3)))
            mode = sys.stdin.readline().strip()
        if mode == "complete" and child.returncode is None:
            os.kill(child.pid, signal.SIGCONT)
        elif mode not in ("complete", "expire"):
            child.kill()

    mon = sys.monitoring
    mon.use_tool_id(3, "AT-33 wait")
    mon.register_callback(3, mon.events.PY_START, pause)
    mon.set_local_events(3, rt.Receiver._wait.__code__, mon.events.PY_START)
    mon.register_callback(3, mon.events.PY_RETURN, stop)
    mon.set_local_events(3, subprocess.Popen.__init__.__code__, mon.events.PY_RETURN)
    result = rt.Receiver(LOCAL, "trial", "offline", "migration", actor).dispatch(operation)
    emit(dict(result=result))


def install(t, expires):
    # Trusted test setup. This channel represents the independently installed grant.
    control = rt.Control(LOCAL)
    rows = [dict(id="first", run=t.run, plan=t.plan, step=s, start=i*3, delivered=i*3+1, received=i*3+2)
            for i, s in enumerate(scope(PLAN, t.step)) if s != t.step]
    control.publish(t, PLAN, dict(plan=t.plan, run=t.run, target=t.step, as_of=99,
                                  covered=list(PLAN["steps"]), attempts=rows))
    control.register(t)
    control.limit(t, 1)
    control.grant(t, enabled=True, expires=expires)


def terminal_evidence(t, exits=None):
    """Observer-owned receipts, separate from runtime state. A restart never infers an exit."""
    with rt.transaction(LOCAL) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS observed_exit (
            ticket TEXT, role TEXT, code INTEGER, PRIMARY KEY(ticket,role))""")
        if exits:
            for role, status in exits.items():
                db.execute("INSERT OR IGNORE INTO observed_exit VALUES(?,?,?)", (t.encode(), role, status))
        saved = dict(db.execute("SELECT role,code FROM observed_exit WHERE ticket=?", (t.encode(),)))
        if exits is not None:
            expect(saved == exits, "conflicting terminal observations")
        return saved


def endpoint(actor):
    # Same orphan adoption as modules/design_cycle/child_trial.py. Affects only this endpoint.
    expect(ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) == 0, "Linux subreaper")
    control = rt.Control(LOCAL)
    proc = child = None
    exits = {}
    assigned = None
    try:
        for line in sys.stdin:
            msg = json.loads(line)
            t = rt.Ticket(**msg["ticket"])
            action = msg["action"]
            if actor != t.actor:
                emit("wrong_device")
            elif action == "install" and assigned is None:
                install(t, msg["expires"])
                assigned = t
                emit("installed")
            elif action == "install":
                emit("existing")
            elif action == "independent":
                from handoff_trial import issue, PROFILE, MANIFEST, IDENTITY
                other = issue(LOCAL, "restore", "recovery", replace(PROFILE, command=MANIFEST["recovery"]))
                emit(rt.Receiver(LOCAL, *IDENTITY).dispatch(other.operation))
            elif t != assigned:
                emit("wrong_binding")
            elif action == "launch":
                with rt.transaction(LOCAL) as db:
                    live = db.execute("SELECT * FROM live WHERE ns=? AND run=? AND step=?",
                                      (t.namespace, t.run, t.step)).fetchone()
                    prior = rt.existing(db, (t.namespace, t.actor, t.operation))
                if (not live or not live["enabled"] or live["binding"] != t.encode()
                        or live["expires"] != msg["expires"] or live["expires"] <= rt.now_ms()):
                    emit("stale")
                elif prior:
                    emit("existing")
                else:
                    proc = subprocess.Popen([*SCRIPT, "job", actor, t.operation], env={},
                                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
                    ready = read_json(proc.stdout)
                    child = ready.get("child")
                    emit("started" if child else ready["result"]["state"])
            elif action == "revoke":
                emit(control.revoke(t))
            elif action == "parent_first":
                proc.terminate()
                exits["parent"] = proc.wait(timeout=3)
                # waitpid(0 result) independently proves this live child was adopted.
                expect(os.waitpid(child, os.WNOHANG) == (0, 0), "child not alive")
                emit(terminal_evidence(t, exits))
            elif action == "orphan_exit":
                expect(proc.returncode is not None and "child" not in exits, "orphan ownership")
                os.kill(child, signal.SIGKILL)
                _, status = os.waitpid(child, 0)
                exits["child"] = os.waitstatus_to_exitcode(status)
                emit(terminal_evidence(t, exits))
            elif action in ("child_first", "complete", "expire"):
                print(action, file=proc.stdin, flush=True)
                receipt = read_json(proc.stdout)
                if action == "child_first":
                    expect(proc.poll() is None, "parent not alive")
                    exits.update(receipt)
                else:
                    exits["parent"] = proc.wait(timeout=3)
                    exits["child"] = receipt["result"]["code"]
                emit(terminal_evidence(t, exits))
            elif action == "status":
                emit(terminal_evidence(t, exits))
            else:
                raise ValueError("unknown test command")
    finally:
        if proc:
            proc.stdin.close()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
            proc.stdout.close()
        # The job has ended. Whatever remains was adopted here, even if it was never reported.
        children = Path(f"/proc/self/task/{os.getpid()}/children")
        while pids := children.read_text().split():
            for pid in map(int, pids):
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)


@contextmanager
def terminal(folder, name):
    wd = folder / name
    wd.mkdir()
    with subprocess.Popen([*SCRIPT, "endpoint", name], cwd=wd, env={}, text=True,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as proc:
        def call(action, t, *, defer=False, **fields):
            msg = dict(action=action, ticket=json.loads(t.encode()), **fields)
            print(json.dumps(msg), file=proc.stdin, flush=True)
            if defer:
                return lambda: read_json(proc.stdout)
            return read_json(proc.stdout)
        try:
            yield call
        finally:
            proc.stdin.close()
            expect(proc.wait(timeout=10) == 0, "terminal failure")


def interrupted_dispatch():
    """A separate real management process with its own SQLite connection."""
    message = json.loads(sys.stdin.readline())
    ticket = rt.Ticket(**message["ticket"])

    def forward(t, deadline):
        emit(dict(ticket=json.loads(t.encode()), expires=deadline))
        return receive

    def receive():
        if sys.stdin.readline().strip() == "lost":
            os._exit(83)  # response lost, then controller exits
        return "submitted"

    Supervisor("supervisor.db").launch(ticket, "B", forward)
    os._exit(84)  # controller exits without reporting the result


def run(folder, order):
    a, b = tickets()
    path = folder / "supervisor.db"
    manager = Supervisor(path)
    until = rt.now_ms()+60000
    with terminal(folder, "B") as second:
        with terminal(folder, "A") as first:
            expect(manager.reserve(a, until) == "reserved", "reservation A")
            expect(first("install", a, expires=until) == "installed", "grant A")
            launch_a = lambda t, until: first("launch", t, expires=until, defer=True)
            launch_b = lambda t, until: second("launch", t, expires=until, defer=True)
            expect(manager.launch(a, "A", launch_a) == "started", "first dispatch")
            expect(manager.reserve(b, until, a) == "unconfirmed", "no exit yet")
            expect(manager.launch(b, "B", launch_b) == "stale", "no permit")
            expect(launch_b(b, until)() == "wrong_binding", "no local grant")
            if order == "parent_first":
                expect(manager.revoke(a) and first("revoke", a), "stop A")
            partial = first(order, a)
            role, code = next(iter(partial.items()))
            expect(manager.report(a, "A", role, code) == "pending", "first report")
            if order == "child_first":
                expect(manager.revoke(a) and first("revoke", a), "late stop A")
            expect(launch_a(a, until)() == "stale", "old launch")
            expect(manager.reserve(b, until, a) == "unconfirmed", "only one process confirmed")
            auxiliary = second("independent", b)
            expect(auxiliary["state"] == "finished" and auxiliary["code"] == 0, "independent recovery")
            first("orphan_exit" if order == "parent_first" else "complete", a)  # discard last exit report
        manager = Supervisor(path)
        expect(manager.reserve(b, until, a) == "unconfirmed", "lost exit report")
        expect(not {"release", "settle", "final"} & manager.history(a).keys(), "premature settlement")
        # The old endpoint has exited. Read the durable evidence from a fresh process.
        def reload(ticket):
            return json.loads(subprocess.check_output([*SCRIPT, "receipts"], cwd=folder/"A", env={},
                                                       text=True, input=ticket.encode(), timeout=5))
        expect(not reload(replace(a, assignment="other")), "wrong generation")
        exits = reload(a)
        expect(set(exits) == {"parent", "child"}, "lost observations")
        for side, status in exits.items():
            manager.report(a, "A", side, status)
        expect(manager.reserve(b, until, a) == "reserved", "new delegation")
        expect(second("install", b, expires=until) == "installed", "grant B")
        expect(second("launch", a, expires=until) == "wrong_device", "wrong peer")
        expect(second("launch", replace(b, assignment="g1"), expires=until) == "wrong_binding", "stale generation")
        expect(not manager.revoke(a), "late release of A")
        expect(manager.report(a, "A", role, code+1) == "conflict", "late changed result")
        with subprocess.Popen([*SCRIPT, "manager"], cwd=folder, env={}, text=True,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as link:
            print(json.dumps(dict(ticket=json.loads(b.encode()))), file=link.stdin, flush=True)
            request = read_json(link.stdout)
            expect(launch_b(rt.Ticket(**request["ticket"]), request["expires"])() == "started",
                   "second dispatch")
            # The manager is still waiting on B's reply. An unrelated reservation must
            # proceed in the very same supervisor DB, before we return that reply.
            other = replace(a, run="other", pool="other", operation="extra", reservation="separate")
            expect(manager.reserve(other, until) == "reserved" and manager.revoke(other), "blocked other slot")
            lost = order == "parent_first"
            print("lost" if lost else "started", file=link.stdin, flush=True)
            expect(link.wait(timeout=5) == (83 if lost else 84), "controller interruption")
        manager = Supervisor(path)
        expect(manager.launch(b, "B", launch_b) == "reconcile", "lost response")
        expect(launch_b(b, until)() == "existing", "duplicate terminal delivery")
        final = second("complete", b)
        expect(final == dict(parent=0, child=0), "B completion")
        for side, status in final.items():
            manager.report(b, "B", side, status)
        expect(manager.report(a, "A", role, code) == "duplicate", "old generation")
        expect(manager.history(b).get("final") == 0, "no late overwrite")
    return dict(inspect(folder, a, b, order), restored_after_exit=len(exits))


def inspect(folder, a, b, order):
    counts = {}
    released = None
    early = recoveries = 0
    for t in (a, b):
        wd = folder / t.actor
        observed = [json.loads(x) for x in (wd / "observed.jsonl").read_text().splitlines()]
        with rt.transaction(wd / LOCAL) as db:
            rows = db.execute("SELECT op,reservation FROM launches WHERE actor=?", (t.actor,)).fetchall()
            recoveries += db.execute("SELECT count(*) FROM launches WHERE op='restore' AND state='finished' AND code=0").fetchone()[0]
        expect([tuple(r) for r in rows] == [(t.operation, t.reservation)], "local launch")
        expect(len(observed) == 1 and observed[0][0] == t.operation and
               observed[0][3] == ["tools/check_vmodel_docs.py"], "child count or command")
        with rt.transaction(folder / "supervisor.db") as db:
            events = db.execute("SELECT kind,at,value FROM event WHERE binding=? ORDER BY seq",
                                (t.encode(),)).fetchall()
        counts[t.actor] = {kind: sum(r["kind"] == kind for r in events)
                           for kind in ("send", "final", "release", "settle")}
        expect(all(n == 1 for n in counts[t.actor].values()), "durable counts")
        if t == a:
            released = events[-1]["at"]
        else:
            early += sum(row[4] < released for row in observed)
    expect(not early and recoveries == 1, "early reassignment or recovery mismatch")
    return dict(order=order, independent_recovery=recoveries, early_reassignments=early, observed=counts)


if __name__ == "__main__":
    if sys.argv[1:2] == ["endpoint"]:
        endpoint(sys.argv[2])
    elif sys.argv[1:2] == ["receipts"]:
        emit(terminal_evidence(rt.Ticket(**json.load(sys.stdin))))
    elif sys.argv[1:2] == ["manager"]:
        interrupted_dispatch()
    elif sys.argv[1:2] == ["job"]:
        job(*sys.argv[2:])
    else:
        for mode in ("parent_first", "child_first"):
            with TemporaryDirectory() as tmp:
                print(json.dumps(run(Path(tmp), mode)))
