"""Exercise real Linux CLI and stdio receivers. Failure injection lives only here."""
from concurrent.futures import ThreadPoolExecutor
import ctypes
from dataclasses import replace
from importlib.util import find_spec
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import patch

import handoff_trial as tr
from handoff_trial import rt
from reconnect import LEGACY, META, Wire
import supervised as host


_PTRACE_TRACEME = 0
_PTRACE_DETACH = 17


def _proc_state(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return ""
    return stat.rsplit(")", 1)[1].split()[0]


def instrument():
    # Only called inside the disposable receiver started by this test.
    owner, path = sys.argv[2], Path(sys.argv[3])
    del sys.argv[1:3]
    stage = path.stem
    yield_child = os.environ.get("SUPERVISED_TEST_YIELD_CHILD") == "1"
    with rt.transaction(path) as db:
        binding = db.execute("SELECT ticket FROM tasks WHERE op='job'").fetchone()[0]

    ptrace = None
    if stage in ("active", "stopped", "timeout"):
        libc = ctypes.CDLL(None, use_errno=True)
        ptrace = libc.ptrace
        ptrace.argtypes = (ctypes.c_ulong, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
        ptrace.restype = ctypes.c_long
        original_execute_child = subprocess.Popen._execute_child

        def traced_execute_child(self, args, executable, preexec_fn, *rest, **kwargs):
            def trace_child():
                if preexec_fn is not None:
                    preexec_fn()
                if ptrace(_PTRACE_TRACEME, 0, None, None) != 0:
                    raise OSError(ctypes.get_errno(), "ptrace(PTRACE_TRACEME) failed")

            return original_execute_child(self, args, executable, trace_child, *rest, **kwargs)

        subprocess.Popen._execute_child = traced_execute_child

    def stop():
        os.kill(os.getpid(), signal.SIGKILL)

    def log(item):
        with (path.parent / "job.jsonl").open("a") as stream:
            print(json.dumps(item), file=stream)

    def before(code, *_):
        if code is rt.Receiver._wait.__code__:
            if stage == "active":
                stop()
            return
        if stage == "before":
            stop()

    def after(code, offset, result):
        current = sys._getframe(1).f_locals
        if code is subprocess.Popen.__init__.__code__:
            child = current["self"]
            log(dict(pid=child.pid, ticket=binding, argv=child.args))
            if stage in ("active", "stopped", "timeout"):
                if yield_child:
                    deadline = time.monotonic() + 5.0
                    while _proc_state(child.pid) in ("R", "S", "D") and time.monotonic() < deadline:
                        os.sched_yield()
                # Child paused at execve via PTRACE_TRACEME before running user code.
                traced = os.waitid(os.P_PID, child.pid, os.WSTOPPED)
                if traced.si_code != os.CLD_TRAPPED:
                    raise RuntimeError(f"child was not trapped at exec: {traced.si_code}")
                if ptrace(_PTRACE_DETACH, child.pid, None, signal.SIGSTOP) != 0:
                    raise RuntimeError(f"ptrace(PTRACE_DETACH) failed: {ctypes.get_errno()}")
                stopped = os.waitid(os.P_PID, child.pid, os.WSTOPPED)
                if stopped.si_code != os.CLD_STOPPED:
                    raise RuntimeError(f"child was not paused: {stopped.si_code}")
            if stage == "spawn":
                child.wait()
                stop()
        elif code is subprocess.Popen.wait.__code__:
            log(dict(pid=current["self"].pid, code=result))
        elif code is host.Watch.permit.__code__:
            if stage == "permitted":
                stop()
            if stage == "revoke":
                rt.Control(path).revoke(current["t"])
        elif code is rt.Receiver._wait.__code__:
            if stage == "unrecorded":
                stop()
        elif code is host.Watch.exited.__code__:
            if stage == "tamper":
                with sqlite3.connect(str(path) + ".watch") as db:
                    db.execute("UPDATE watch_record SET child=child+1")
            if stage == "hidden":
                rt.Control(path).set_history(current["t"], readable=False)
            if stage == "revoked":
                rt.Control(path).revoke(current["t"])
            if stage in ("exit", "stopped", "timeout", "tamper", "hidden", "expired", "revoked"):
                stop()

    mon = sys.monitoring
    mon.use_tool_id(3, "fault boundaries")
    mon.register_callback(3, mon.events.PY_START, before)
    mon.register_callback(3, mon.events.PY_RETURN, after)
    for fn in (subprocess.Popen.__init__, subprocess.Popen.wait, rt.Receiver._wait,
               host.Watch.permit, host.Watch.exited):
        mon.set_local_events(3, fn.__code__, mon.events.PY_RETURN)
    for fn in (host.Watch.permit, rt.Receiver._wait):
        mon.set_local_events(3, fn.__code__, mon.events.PY_RETURN | mon.events.PY_START)
    if stage in ("stopped", "timeout"):
        # Inject a forced stop at the wait boundary, using the real child exit.
        def stop_child(self, child, ticket):
            child.kill()
            return child.wait(), stage

        rt.Receiver._wait = stop_child
    if stage in ("settlement-claimed", "settlement-busy", "settlement-unrecorded", "settlement-mismatch"):
        original_exit = rt.Receiver._record_exit

        def busy(receiver, ticket, started, code, state):
            if ticket.operation != "job":
                return original_exit(receiver, ticket, started, code, state)
            if stage == "settlement-mismatch":
                with sqlite3.connect(str(path) + ".watch") as db:
                    db.execute("UPDATE watch_record SET child=child+1")
            with sqlite3.connect(path, isolation_level=None) as holder:
                holder.execute("BEGIN EXCLUSIVE")
                try:
                    return original_exit(receiver, ticket, started, code, state)
                finally:
                    holder.rollback()

        rt.Receiver._record_exit = busy
        if stage == "settlement-unrecorded":
            def missing_exit(watch, ticket, *args):
                watch.pending_exits.add(host.key(ticket))

            host.Watch.exited = missing_exit
        if stage == "settlement-claimed":
            dispatch = rt.Receiver.dispatch

            def mixed(receiver, operation):
                result = dispatch(receiver, operation)
                with patch.object(receiver.witness, "permit", side_effect=OSError("permit unavailable")):
                    dispatch(receiver, "other")
                return result

            rt.Receiver.dispatch = mixed
    host.receive(owner)


@unittest.skipUnless(sys.platform == "linux" and hasattr(sys, "monitoring"), "Linux CPython 3.12+")
class Supervised(unittest.TestCase):
    def new(self, stage):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / (stage + ".db")
        self.ticket = tr.issue(self.path, "job")
        self.args = [str(self.path), *tr.IDENTITY]
        self.cli = [sys.executable, "-B", host.__file__, *self.args]

    def call(self, *action):
        return json.loads(subprocess.check_output([*self.cli, *action], timeout=20))

    def fault(self, entry="cli"):
        python = os.environ["MCP_V2_PYTHON"] if entry == "stdio-v2" else sys.executable
        self.receiver_python = python
        cmd = [python, "-B", __file__, "--observe", *self.args]
        if entry == "cli":
            run = subprocess.run([*cmd, "dispatch", "job"], capture_output=True, timeout=20)
            self.assertEqual(run.returncode, 137, run.stderr[-1200:])
            self.assertFalse(run.stdout)
        else:
            with subprocess.Popen([*cmd, entry], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True) as process:
                try:
                    wire = Wire(process)
                    if entry == "stdio":
                        self.assertEqual(wire.hello(), LEGACY)
                    args = dict(name="dispatch", arguments={"operation": "job"})
                    if entry == "stdio-v2":
                        args["_meta"] = META
                    wire.send("tools/call", args)
                    self.assertEqual(process.wait(timeout=25), 137)
                    self.assertEqual(process.stdout.read(), "")
                finally:
                    if process.poll() is None:
                        process.kill()

    def verify(self, state, starts):
        receipt = self.call("status", "job")
        self.assertEqual(receipt["state"], state)
        self.assertEqual(self.call("dispatch", "job"), receipt)
        with rt.transaction(self.path) as db:
            rows = db.execute("SELECT pool,state FROM launches").fetchall()
            self.assertEqual([tuple(r) for r in rows],
                             [(None if state == "unused" else self.ticket.pool,
                               "running" if state == "not_found" else state)])
        journal = self.root / "job.jsonl"
        events = [json.loads(line) for line in journal.read_text().splitlines()] if journal.exists() else []
        self.assertEqual(sum("argv" in event for event in events), starts)
        if state == "finished":
            self.assertEqual(receipt["code"], 0)
            launch, exit_event = events
            self.assertEqual(exit_event, dict(pid=launch["pid"], code=0))
            self.assertEqual(launch["argv"][:4], [self.receiver_python, "-E", "-s", "-B"])
            checks = [dict(ticket=launch["ticket"], command=launch["argv"][4:], code=exit_event["code"])]
            obs = tr.h.collect(self.path, self.ticket, checks, [])
            for who in tr.PROFILE.recipients:
                tr.deliver(self.root, obs, who)
            receipts = tr.recover(self.root)
            self.assertEqual(len(receipts), 2)
            self.assertEqual(tr.h.collect(self.path, self.ticket, checks, receipts)["state"], "received")

    def test_reap_live_child_in_private_group(self):
        self.new("active")
        self.fault()
        self.verify("stopped", 1)
        launch = json.loads((self.root / "job.jsonl").read_text())
        with rt.transaction(self.path) as db:
            row = db.execute("SELECT child,code,reaped FROM watch_record").fetchone()
            self.assertEqual(tuple(row), (launch["pid"], -signal.SIGKILL, -signal.SIGKILL))
        with self.assertRaises(ProcessLookupError):
            os.kill(launch["pid"], 0)

    def test_clean_exit_after_busy_settlement(self):
        for stage in ("settlement-busy", "settlement-unrecorded", "settlement-mismatch"):
            with self.subTest(stage=stage):
                self.new(stage)
                self.receiver_python = sys.executable
                reply = subprocess.run([sys.executable, "-B", __file__, "--observe", *self.args,
                                        "dispatch", "job"], capture_output=True, timeout=30)
                self.assertEqual(reply.returncode, 0, reply.stderr)
                self.assertEqual(json.loads(reply.stdout), {"state": "reconcile"})
                self.assertEqual((self.root / "recovery").read_text(), str(host._RECOVER_EXITED))
                expected = "finished" if stage == "settlement-busy" else "running"
                self.verify(expected, 1)
                with rt.transaction(self.path) as db:
                    row=db.execute("SELECT pool,state FROM launches").fetchone()
                    self.assertEqual(tuple(row), (self.ticket.pool, expected))
                    main=db.execute("SELECT phase,reaped FROM watch_record").fetchone()
                    self.assertEqual(main["phase"], "started" if stage == "settlement-unrecorded" else "exited")
                    self.assertEqual(main["reaped"], host._RECOVER_EXITED if expected == "finished" else None)

    def test_clean_exit_does_not_release_another_claim(self):
        self.new("settlement-claimed")
        other = tr.issue(self.path, "other")
        reply = subprocess.check_output([sys.executable, "-B", __file__, "--observe", *self.args,
                                         "dispatch", "job"], timeout=30)
        self.assertEqual(json.loads(reply), {"state": "reconcile"})
        self.assertEqual(self.call("status", "job")["state"], "finished")
        with rt.transaction(self.path) as db:
            claim = db.execute("SELECT state,pool,started FROM launches WHERE op='other'").fetchone()
            self.assertEqual(tuple(claim), ("claimed", other.pool, None))
            proof = db.execute("SELECT phase,reaped,child FROM watch_record WHERE op='other'").fetchone()
            self.assertEqual(tuple(proof), ("waiting", None, None))
            reaped, = db.execute("SELECT reaped FROM watch_record WHERE op='job'").fetchone()
            self.assertEqual(reaped, host._RECOVER_EXITED)
        events = [json.loads(line) for line in (self.root / "job.jsonl").read_text().splitlines()]
        self.assertEqual(sum("argv" in event for event in events), 1)

    def test_finished_dispatch_needs_no_recovery(self):
        self.new("settled")
        reply = subprocess.check_output([sys.executable, "-B", __file__, "--observe", *self.args,
                                         "dispatch", "job"], timeout=30)
        self.assertEqual(json.loads(reply)["state"], "finished")
        self.assertFalse((self.root / "recovery").exists())

    @unittest.skipUnless(find_spec("mcp"), "optional MCP")
    def test_stdio_mixed_success_and_pending_exit(self):
        entries = [("stdio", sys.executable)]
        if os.environ.get("MCP_V2_PYTHON"):
            entries.append(("stdio-v2", os.environ["MCP_V2_PYTHON"]))
        for entry, python in entries:
            with self.subTest(entry=entry):
                self.new("settlement-busy")
                other = tr.issue(self.path, "other")
                cmd = [python, "-B", __file__, "--observe", *self.args, entry]
                process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
                try:
                    wire = Wire(process)
                    extras = {"_meta": META} if entry == "stdio-v2" else {}
                    if entry == "stdio":
                        self.assertEqual(wire.hello(), LEGACY)
                    self.assertEqual(wire.call("job", **extras), {"state": "reconcile"})
                    self.assertEqual(wire.call("other", **extras)["state"], "finished")
                    self.assertEqual(wire.call("job", **extras)["state"], "running")
                    process.stdin.close()
                    self.assertEqual(process.wait(timeout=30), 0)
                finally:
                    if process.poll() is None:
                        process.kill()
                        process.wait()
                    process.stdout.close()
                for op,pool,reaped in (("job",self.ticket.pool,host._RECOVER_EXITED),("other",other.pool,None)):
                    receipt = self.call("status",op)
                    self.assertEqual(receipt["state"], "finished")
                    self.assertEqual(self.call("dispatch",op), receipt)
                    with rt.transaction(self.path) as db:
                        self.assertEqual(tuple(db.execute("SELECT pool,state,code FROM launches WHERE op=?", (op,)).fetchone()),
                                         (pool, "finished", 0))
                        proof=db.execute("SELECT phase,reaped FROM watch_record WHERE op=?", (op,)).fetchone()
                        self.assertEqual(tuple(proof), ("exited",reaped))
                events = [json.loads(line) for line in (self.root / "job.jsonl").read_text().splitlines()]
                self.assertEqual(sum("argv" in event for event in events), 2)

    def test_cli_boundaries(self):
        for stage, state, starts in (("before", "unused", 0), ("permitted", "claimed", 0),
                                     ("spawn", "claimed", 1), ("unrecorded", "running", 1),
                                     ("exit", "finished", 1)):
            with self.subTest(stage=stage):
                self.new(stage)
                self.fault()
                self.verify(state, starts)

    def test_recover_recorded_stop_or_timeout(self):
        for state in ("stopped", "timeout"):
            with self.subTest(state=state):
                self.new(state)
                self.fault()
                self.verify(state, 1)
                receipt = self.call("status", "job")
                self.assertEqual(receipt["code"], -signal.SIGKILL)
                with rt.transaction(self.path) as db:
                    proof = db.execute("SELECT phase,outcome,ended,code,reaped FROM watch_record").fetchone()
                    self.assertEqual(tuple(proof), ("exited", state, receipt["finished"],
                                                   -signal.SIGKILL, -signal.SIGKILL))

    def test_exec_pause_prevents_preemption_race_for_active_and_forced_stop(self):
        for stage, expected in (("active", "stopped"), ("stopped", "stopped"), ("timeout", "timeout")):
            with self.subTest(stage=stage):
                self.new(stage)
                with patch.dict(os.environ, {"SUPERVISED_TEST_YIELD_CHILD": "1"}):
                    self.fault()
                self.verify(expected, 1)
                if stage in ("stopped", "timeout"):
                    self.assertEqual(self.call("status", "job")["code"], -signal.SIGKILL)

    def test_recover_exited_waits_through_transient_exclusive_lock(self):
        self.new("recover-busy")
        process = subprocess.Popen([sys.executable, "-c", f"raise SystemExit({host._RECOVER_EXITED})"])
        self.addCleanup(process.wait)
        watch = host.Watch(self.path, "owner-busy", process.pid)
        started_ms = rt.now_ms()
        with rt.transaction(self.path) as db:
            watch.claim(db, self.ticket)
            db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'claimed',NULL,NULL,NULL)",
                       (*host.key(self.ticket), self.ticket.pool, self.ticket.reservation))
        watch.permit(self.ticket)
        fake_child = type("Child", (), {
            "args": [sys.executable, "-E", "-s", "-B", *rt.COMMANDS[self.ticket.step]],
            "pid": process.pid + 1,
            "returncode": 0,
        })()
        with rt.transaction(self.path) as db:
            watch.started(db, self.ticket, fake_child, started_ms)
            db.execute("UPDATE launches SET state='running',started=?" + host.WHERE,
                       (started_ms, *host.key(self.ticket)))
        watch.exited(self.ticket, fake_child, 0, "finished")

        locked = threading.Event()

        def hold_lock():
            holder = sqlite3.connect(self.path, isolation_level=None)
            try:
                holder.execute("BEGIN EXCLUSIVE")
                locked.set()
                time.sleep(1.2)
            finally:
                holder.rollback()
                holder.close()

        thread = threading.Thread(target=hold_lock)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.assertTrue(locked.wait(timeout=5))
        watch.recover(process, {})
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        with rt.transaction(self.path) as db:
            launch = db.execute("SELECT state,code FROM launches" + host.WHERE,
                                host.key(self.ticket)).fetchone()
            proof = db.execute("SELECT phase,reaped FROM watch_record" + host.WHERE,
                               host.key(self.ticket)).fetchone()
        self.assertEqual(tuple(launch), ("finished", 0))
        self.assertEqual(tuple(proof), ("exited", host._RECOVER_EXITED))

    def test_missing_authority_or_disagreeing_pid_never_promotes(self):
        for stage in ("tamper", "hidden", "expired", "revoked"):
            with self.subTest(stage=stage):
                self.new(stage)
                self.fault()
                self.verify("not_found" if stage == "hidden" else "running", 1)

    def test_late_revocation_rolls_back_only_unstarted_attempt(self):
        self.new("revoke")
        run = subprocess.check_output([sys.executable, "-B", __file__, "--observe", *self.args,
                                       "dispatch", "job"], timeout=20)
        self.assertEqual(json.loads(run), dict(state="held", reason="authority"))
        self.assertEqual(tr.journal(self.path, self.ticket)[0], 0)
        with rt.transaction(self.path) as db:
            for table in ("watch_record", "launches"):
                self.assertFalse(db.execute("SELECT 1 FROM " + table).fetchone())
        self.assertEqual(self.call("status", "job"), {"state": "not_found"})

    def test_unused_only_allows_a_new_ticket(self):
        self.new("before")
        self.fault()
        control = rt.Control(self.path)
        control.grant(self.ticket, enabled=True, expires=rt.now_ms()+60000)
        self.verify("unused", 0)
        next_ticket = replace(self.ticket, operation="next", reservation="new", assignment="worker-2")
        control.register(next_ticket)
        control.grant(next_ticket, enabled=True, expires=rt.now_ms()+60000)
        with ThreadPoolExecutor(4) as pool:
            rows = list(pool.map(lambda _: self.call("dispatch", "next"), range(4)))
        self.assertIn("finished", {r["state"] for r in rows})
        self.assertEqual(self.call("dispatch", "job")["state"], "unused")
        with rt.transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM launches WHERE pool IS NOT NULL").fetchone()[0], 1)

    def test_one_sided_rollback_cannot_charge_twice(self):
        self.new("restore")
        snapshot = self.path.read_bytes()
        self.assertEqual(self.call("dispatch", "job")["code"], 0)
        self.path.write_bytes(snapshot)
        self.assertEqual(self.call("dispatch", "job"), dict(state="reconcile"))
        self.assertEqual(self.call("status", "job"), dict(state="reconcile"))

    def test_rollback_cannot_spend_same_pool_with_a_fresh_operation(self):
        self.new("other")
        seed = tr.issue(self.path, "seed")
        self.assertEqual(self.call("dispatch", seed.operation)["code"], 0)
        control = rt.Control(self.path)
        new = replace(self.ticket, operation="second", reservation="other")
        control.register(new)
        old = self.path.read_bytes()
        self.assertEqual(self.call("dispatch", "job")["code"], 0)
        self.path.write_bytes(old)
        with self.assertRaises(sqlite3.DatabaseError):
            control.grant(new, enabled=True, expires=rt.now_ms()+60000)
        self.assertEqual(self.call("dispatch", new.operation), dict(state="reconcile"))

    def test_rollback_cannot_reopen_hidden_history(self):
        for side in (False, True):
            with self.subTest(side=side):
                self.new("mask")
                self.assertEqual(self.call("dispatch", "job")["code"], 0)
                target = Path(str(self.path)+".watch") if side else self.path
                old = target.read_bytes()
                rt.Control(self.path).set_history(self.ticket, readable=False)
                self.assertEqual(self.call("status", "job"), dict(state="not_found"))
                target.write_bytes(old)
                for verb in ("status", "dispatch"):
                    self.assertEqual(self.call(verb, "job"), dict(state="reconcile"))
                    self.assertEqual(self.call(verb, "unknown"), dict(state="reconcile"))

    @unittest.skipUnless(find_spec("mcp"), "optional MCP")
    def test_stdio_loss_and_cross_transport_replay(self):
        entries = ["stdio"]
        if os.environ.get("MCP_V2_PYTHON"):
            entries.append("stdio-v2")
        for entry in entries:
            for stage, state, starts in (("before", "unused", 0), ("permitted", "claimed", 0),
                                         ("exit", "finished", 1), ("active", "stopped", 1)):
                with self.subTest(transport=entry, stage=stage):
                    self.new(stage)
                    self.fault(entry)
                    self.verify(state, starts)


def observe(args):
    # Run the same supervisor with a test-only receiver bootstrap.
    host.__file__ = __file__
    path = Path(args[0])
    if path.stem.startswith("settlement-") or path.stem == "settled":
        original = host.Watch.recover

        def record_recovery(watch, process, orphans):
            (path.parent / "recovery").write_text(str(process.wait()))
            return original(watch, process, orphans)

        with patch.object(host.Watch, "recover", record_recovery):
            return host.supervise(args)
    if path.stem != "expired":
        return host.supervise(args)

    recover = host.Watch.recover

    def recover_after_expiry(watch, process, orphans):
        # Move only the supervisor's clock after the receiver has died.
        # Startup and child-exit recording retain the ordinary grant lifetime.
        with rt.transaction(path) as db:
            expiry, = db.execute("SELECT expires FROM watch_record").fetchone()
        with patch.object(rt, "now_ms", return_value=expiry):
            return recover(watch, process, orphans)

    with patch.object(host.Watch, "recover", recover_after_expiry):
        return host.supervise(args)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--receiver"]:
        instrument()
    elif sys.argv[1:2] == ["--observe"]:
        sys.exit(observe(sys.argv[2:]))
    else:
        unittest.main()
