"""Offline handoff trial. CPython 3.12+. Independent child log and two local recipient processes."""
from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import platform
import sqlite3
import subprocess
import sys
import time
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "unharness"))
import runtime as rt
import handoff as h
from route import SAMPLE, compile_plan, read
from review import scope

IDENTITY = ("trial", "local", "migration", "worker")
# Fixed before execution. Do not copy the receiver's dispatch table to generate expectations.
MANIFEST = {"test": ("tools/check_vmodel_docs.py",),
            "recovery": ("-m", "unittest", "discover", "-s", "modules/design_cycle", "-p", "test_recovery.py")}
PROFILE = h.Scope("UNHARNESS", "migration", ".", "stdlib", platform.python_version(),
                  MANIFEST["test"], ("review", "monitor"))


def issue(db, name, step="test", profile=PROFILE, publish=True):
    control = rt.Control(db)
    plan = compile_plan(read(SAMPLE.parent / ("local.json" if step == "test" else "resume.json")))
    ticket = rt.Ticket(*IDENTITY, name, "run-" + name, rt.revision(plan), h.pin(profile, 1, rt.baseline()),
                       step, "local-1", "reservation-" + name, "pool-" + name)
    inputs = [dict(id="first", run=ticket.run, plan=ticket.plan, step=s,
                   start=i*3, delivered=i*3+1, received=i*3+2)
              for i, s in enumerate(scope(plan, step)) if s != step]
    control.publish(ticket, plan, dict(plan=ticket.plan, run=ticket.run, target=step,
                                      origin_ms=rt.now_ms()-120000, as_of=99, covered=list(plan["steps"]), attempts=inputs))
    control.register(ticket)
    control.limit(ticket, 1)
    control.grant(ticket, enabled=True, expires=rt.now_ms()+120000)
    if publish:
        h.observe(db, ticket, profile, 1)
    return ticket


def worker(path, name, mode, journal):
    """Inject process loss without substituting a child, command, exit code or database entry."""
    with rt.transaction(path) as db:
        ticket = db.execute("SELECT ticket FROM tasks WHERE op=?", (name,)).fetchone()[0]

    def log(event):
        with open(journal, "a") as out:
            print(json.dumps(event), file=out)

    def before(event, args):
        if event == "subprocess.Popen" and mode == "before":
            os._exit(80)

    def watch(code, offset, value):
        if code is rt.Receiver._wait.__code__:
            if mode == "finish":
                os._exit(82)
            return
        child = sys._getframe(1).f_locals["self"]
        if code is subprocess.Popen.__init__.__code__:
            log(dict(pid=child.pid, ticket=ticket, argv=child.args))
            if mode == "spawn":
                child.wait()  # Reap the actual job before terminating inside the launch transaction.
                os._exit(81)
        else:
            log(dict(pid=child.pid, code=value))

    sys.addaudithook(before)
    mon = sys.monitoring
    mon.use_tool_id(3, "observe local jobs")
    mon.register_callback(3, mon.events.PY_RETURN, watch)
    for fn in (subprocess.Popen.__init__, subprocess.Popen.wait, rt.Receiver._wait):
        mon.set_local_events(3, fn.__code__, mon.events.PY_RETURN)
    result = rt.Receiver(path, *IDENTITY).dispatch(name)
    if mode == "response":
        os._exit(83)
    print(json.dumps(result))


def dispatch(db, ticket, mode="normal"):
    journal = db.parent / (ticket.operation + ".jsonl")
    run = subprocess.run([sys.executable, "-B", __file__, "worker", db, ticket.operation, mode, journal],
                         text=True, capture_output=True, timeout=75)
    if run.returncode != {"before": 80, "spawn": 81, "finish": 82, "response": 83}.get(mode, 0):
        raise RuntimeError((mode, run.returncode, run.stderr))
    return json.loads(run.stdout) if not run.returncode else None


def journal(db, ticket):
    path = db.parent / (ticket.operation + ".jsonl")
    events = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    starts = [e for e in events if "argv" in e]
    checks = []
    if len(events) == 2 and len(starts) == 1:
        a, b = events
        if (a["pid"] == b["pid"] and a["argv"][:4] == [sys.executable, "-E", "-s", "-B"]
                and "code" in b):
            checks.append(dict(ticket=a["ticket"], command=a["argv"][4:], code=b["code"]))
    return len(starts), checks


def recipient(path, who):
    # One private DB per destination. Ignore repeat deliveries of this exact version.
    request = json.load(sys.stdin)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE IF NOT EXISTS seen(version TEXT PRIMARY KEY, receipt TEXT)")
        event = dict(request, recipient=who, received=rt.now_ms())
        db.execute("INSERT OR IGNORE INTO seen VALUES(?,?)", (request["received_version"], json.dumps(event)))
    os._exit(84)  # Loss after the destination has committed, before the sender sees a response.


def deliver(folder, view, who):
    row = view["attempt_ms"]
    if who not in row["recipients"]:
        raise ValueError("wrong recipient")
    request = {k: row[k] for k in ("plan", "run", "step", "id")}
    request["received_version"] = row["delivered_version"]
    result = subprocess.run([sys.executable, "-B", __file__, "recipient", folder / (who+".db"), who],
                            text=True, input=json.dumps(request), timeout=15)
    if result.returncode != 84:
        raise RuntimeError(result.returncode)


def recover(folder):
    events = []
    for who in PROFILE.recipients:
        path = folder / (who+".db")
        if path.exists():
            with closing(sqlite3.connect(path)) as db:
                for data, in db.execute("SELECT receipt FROM seen"):
                    event = json.loads(data)
                    if event["recipient"] != who:
                        raise ValueError("wrong recipient store")
                    events.append(event)
    return events


def trial(folder):
    db = folder / "host.db"
    stops = []
    for mode in ("before", "spawn", "finish"):
        t = issue(db, mode)
        dispatch(db, t, mode)
        initial, _ = journal(db, t)
        retry = dispatch(db, t)
        total, checks = journal(db, t)
        stops.append(dict(stop=mode, children=initial, extra=total-initial, receipt=retry["state"],
                          handoff=h.collect(db, t, checks, [])["state"]))
    restore = issue(db, "restore", "recovery", replace(PROFILE, command=MANIFEST["recovery"]))
    recovery = dispatch(db, restore)
    t = issue(db, "handoff")
    dispatch(db, t, "response")
    retry = dispatch(db, t)
    count, checks = journal(db, t)
    first = h.collect(db, t, checks, [])
    deliver(folder, first, "review")
    half = h.collect(db, t, checks, recover(folder))
    plan = compile_plan(read(SAMPLE.parent / "local.json"))
    rt.Control(db).publish(t, plan, half["snapshot"])
    deliver(folder, half, "review")
    deliver(folder, half, "monitor")
    events = recover(folder)
    # Publish on the next plan tick. The finer recipient times stay in the destination stores.
    tick = half["snapshot"]["origin_ms"] + (half["snapshot"]["as_of"] + 1) * 1000
    time.sleep(max(0, tick-rt.now_ms()+1) / 1000)
    last = h.collect(db, t, checks, events)
    rt.Control(db).publish(t, plan, last["snapshot"])
    applied = rt.route(plan, last["snapshot"])["steps"][t.step]["state"]
    if recovery["state"] != "finished" or recovery["code"] != 0 or last["state"] != "received":
        raise AssertionError((recovery, last))
    observations = [h.observations(v) for v in (first, half, last)]
    return (dict(stops=stops, independent_recovery=recovery["code"], children=count,
                 after_restart=retry["state"], records=len(events), applied=applied,
                 pending=[v["attempt_ms"]["pending_recipients"] for v in (first, half, last)]), observations)


if __name__ == "__main__":
    if sys.argv[1:2] == ["worker"]:
        worker(*sys.argv[2:])
    elif sys.argv[1:2] == ["recipient"]:
        recipient(*sys.argv[2:])
    else:
        with TemporaryDirectory() as tmp:
            summary, series = trial(Path(tmp))
            # Synthetic IDs only. Remove absolute timestamps before exporting snapshots.
            if sys.argv[1:2] == ["--receipts"]:
                zero = series[0][0]["delivered"]
                print(json.dumps([dict(item, delivered=0, received=None if item["received"] is None
                                       else item["received"]-zero) for row in series for item in row]))
            else:
                print(json.dumps(summary, indent=2))
