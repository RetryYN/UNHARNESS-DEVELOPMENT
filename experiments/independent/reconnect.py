"""AT-10/11/70, real local stdio peers. No remote endpoint or production state.
Use Python 3.12+ on Linux with the optional mcp dependency. See protocol.md.
"""
import argparse
from contextlib import closing, contextmanager
from dataclasses import replace
from importlib.metadata import version
from itertools import count
import json
from pathlib import Path
import select
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory, TemporaryFile
import time

from observe_runtime import IDENTITY, PROBE, checkout

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "compatibility"))
from mcp_probe import CLIENT, LEGACY, META, MODERN


# Pause at a *committed* boundary without changing the command, its return or the ledger.
# A receiver is killed only before Popen or after _wait has reaped the child.
PAUSE = """
import sys, time, threading, sqlite3
from contextlib import closing
from pathlib import Path
stage, op, signal, release = sys.argv[1:5]
sys.argv = sys.argv[:1] + sys.argv[5:]
program, db = sys.argv[2:4]
def pause(frame, event, arg):
    if frame.f_code.co_filename != program:
        return
    name = frame.f_code.co_name
    value = None
    if stage == "claim" and name == "transaction" and event == "call":
        with closing(sqlite3.connect(Path(db).as_uri() + '?mode=ro', uri=True)) as reader:
            if reader.execute("SELECT state FROM launches WHERE op=?", (op,)).fetchone() != ("claimed",):
                return
    elif stage == "active" and name == "_wait" and event == "call":
        value = frame.f_locals["child"].pid
    elif stage == "exit" and name == "_wait" and event == "return":
        value = frame.f_locals["child"].returncode
    elif stage == "reply" and name == "dispatch" and event == "return" and "self" in frame.f_locals:
        value = arg["state"]
    else:
        return
    sys.setprofile(None)
    threading.setprofile(None)
    tmp = Path(signal + ".tmp")
    tmp.write_text(str(value))
    tmp.rename(signal)
    deadline = time.monotonic() + 30
    while not Path(release).exists():
        if time.monotonic() > deadline:
            raise TimeoutError("observer lost")
        time.sleep(.005)
sys.setprofile(pause)
threading.setprofile(pause)
"""


class Wire:
    """One independent stdio client per server, including a fresh request id space."""
    def __init__(self, proc):
        self.p, self.ids = proc, count(1)

    def send(self, method, params, *, notify=False):
        req = dict(jsonrpc="2.0", method=method, params=params)
        if not notify:
            req["id"] = next(self.ids)
        self.p.stdin.write(json.dumps(req) + "\n")
        self.p.stdin.flush()
        return req.get("id")

    def request(self, method, params):
        index = self.send(method, params)
        if not select.select([self.p.stdout], [], [], 15)[0]:
            raise TimeoutError(method)
        row = json.loads(self.p.stdout.readline())
        if row.get("id") != index or row.get("jsonrpc") != "2.0":
            raise ValueError(row)
        return row

    def hello(self, requested=LEGACY):
        msg = self.request("initialize", dict(protocolVersion=requested, capabilities={}, clientInfo=CLIENT))
        actual = msg["result"]["protocolVersion"]
        if actual == requested:
            self.send("notifications/initialized", {}, notify=True)
        return actual

    def call(self, op, action="dispatch", **extra):
        row = self.request("tools/call", dict(name=action, arguments={"operation": op}, **extra))
        if "error" in row:
            return {"error": row["error"]["code"]}
        result = row["result"]
        if result.get("isError"):
            return {"error": "tool"}
        return result["structuredContent"]


def observe(folder, options):
    root = folder / "checkout"
    tree = checkout(root, options.ref, options.worktree, repo=getattr(options, "repo", None))
    sys.path.insert(0, str(root / "unharness"))
    import runtime as rt
    from process_plan import compile_plan

    db = folder / "control.db"
    control = rt.Control(db)
    plan = compile_plan(json.loads((root / "docs/design/examples/local.json").read_text()))
    target = rt.baseline()
    result = dict(tree=tree, target=target, python=sys.version.split()[0], sdk=version("mcp"),
                  legacy=LEGACY, modern=MODERN, cases={}, versions={})

    def issue(op):
        t = rt.Ticket(*IDENTITY, op, "run-" + op, rt.revision(plan), target, "test",
                      "worker", "reservation-" + op, "pool-" + op)
        rows = [dict(id="first", run=t.run, plan=t.plan, step=k, start=3*i, delivered=3*i+1, received=3*i+2)
                for i, k in enumerate(("scope", "spec", "red", "build"))]
        control.register(t)
        control.publish(t, plan, dict(run=t.run, plan=t.plan, target="test", as_of=20,
                                      covered=list(plan["steps"]), attempts=rows))
        control.limit(t, 1)
        control.grant(t, enabled=True, expires=rt.now_ms() + 120_000)
        return t

    def records(op):
        with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            ledger = [dict(r) for r in conn.execute(
                "SELECT state,started,finished,code FROM launches WHERE op=?", (op,))]
            bound = conn.execute("SELECT COUNT(*) FROM tasks WHERE op=?", (op,)).fetchone()[0]
        log = folder / (op + ".jsonl")
        events = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return dict(registrations=bound, ledger=ledger, starts=[pid for tag, pid, _ in events if tag == "__init__"],
                    exits=[[pid, code] for tag, pid, code in events if tag == "wait"])

    def command(op, *args, pause=None):
        prefix = ["-c", PROBE] if not pause else ["-c", PAUSE + PROBE, pause, op,
                                                  str(folder / (op + ".signal")), str(folder / (op + ".go"))]
        return [sys.executable, "-B", *prefix, str(folder / (op + ".jsonl")), str(root / "unharness/runtime.py"),
                str(db), *IDENTITY, *args]

    def cli(op, action="dispatch"):
        return json.loads(subprocess.check_output(command(op, action, op), cwd=root, timeout=15))

    @contextmanager
    def peer(op, *args, pause=None):
        with TemporaryFile() as log, subprocess.Popen(
                command(op, *args, pause=pause), cwd=root, text=True,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log) as p:
            client = Wire(p)
            try:
                yield client
            finally:
                p.stdin.close()
                if pause:
                    (folder / (op + ".go")).touch()
                try:
                    p.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait()
                    raise
                log.seek(0)
                errors = log.read()
                client.broken_pipe = b"BrokenPipeError" in errors
                if p.returncode and not pause:
                    raise RuntimeError(errors[-1200:])

    def reconnect(wire):
        if wire.hello() != LEGACY:
            raise ValueError("unexpected negotiation")

    def interrupt(op, entry, stage, stop_host=False):
        ticket = issue(op)
        args = ["stdio"] if entry == "mcp" else ["dispatch", op]
        with peer(op, *args, pause=stage) as client:
            if entry == "mcp":
                reconnect(client)
                client.send("tools/call", dict(name="dispatch", arguments={"operation": op}))
            marker = folder / (op + ".signal")
            deadline = time.monotonic() + 15
            while not marker.exists():
                if client.p.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("boundary not observed: " + op)
                time.sleep(.002)
            value = marker.read_text()
            before = records(op)
            if stop_host:
                client.p.kill()
                client.p.wait(timeout=5)
            else:
                client.p.stdout.close()
                client.p.stdin.close()
            if stage == "active":
                # Read only the child still owned by the waiting receiver.
                if before["starts"] != [int(value)]:
                    raise RuntimeError("child identity mismatch")
                value = Path("/proc", value, "stat").read_text().split(") ")[1][0]
            during = cli(op)
        with peer(op, "stdio") as other:
            reconnect(other)
            status = other.call(op, "status")
            replay = other.call(op)
            final = cli(op, "status")
            control.set_history(ticket, readable=False)
            denied = [other.call(op, "status"), other.call(op), cli(op), cli(op, "status")]
        result["cases"][op] = dict(entry=entry, phase=stage, killed=stop_host, signal=value,
                                   before=before, interrupted_exit=client.p.returncode,
                                   broken_pipe=client.broken_pipe, during=during,
                                   status=status, replay=replay, final=final, denied=denied, after=records(op))

    interrupt("mcp-claim", "mcp", "claim")
    interrupt("mcp-active", "mcp", "active")
    interrupt("mcp-reply", "mcp", "reply")
    interrupt("cli-reply", "cli", "reply")
    interrupt("lost-claim", "mcp", "claim", True)
    interrupt("lost-exit", "mcp", "exit", True)

    op = "protocol"
    ticket = issue(op)
    versions = result["versions"]
    for method in ("server/discover", "tools/list", "tools/call"):
        with peer(op, "stdio") as other:
            if method == "tools/call":
                versions[method] = other.call(op, _meta=META)
            else:
                reply = other.request(method, {"_meta": META})
                versions[method] = reply.get("error", {}).get("code", "response")
    with peer(op, "stdio") as other:
        versions["fallback"] = other.hello("2099-01-01")
    versions["direct_effect"] = records(op)
    with peer(op, "stdio") as other:
        reconnect(other)
        versions["tools"] = [s["name"] for s in other.request("tools/list", {})["result"]["tools"]]
        versions["mixed"] = other.call(op, _meta=META)
        versions["mixed_effect"] = records(op)
        versions["legacy"] = other.call(op, _meta={"progressToken": 37})
        versions["mixed_status"] = other.call(op, "status", _meta=META)
        versions["legacy_status"] = other.call(op, "status")
    try:
        control.register(replace(ticket, target="different"))
        versions["different"] = "accepted"
    except ValueError:
        versions["different"] = "rejected"
    versions["final"] = records(op)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, help="source Git repository for --ref")
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--ref", default="HEAD")
    choice.add_argument("--worktree", action="store_true")
    with TemporaryDirectory(prefix="f012-") as tmp:
        print(json.dumps(observe(Path(tmp), parser.parse_args()), indent=2))
