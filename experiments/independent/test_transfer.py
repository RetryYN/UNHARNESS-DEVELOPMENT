"""AT-33. Real Unix waits plus deterministic controls at the coordinator transaction boundary."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import fields, replace
from itertools import permutations
import json
from pathlib import Path
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from unittest import TestCase, skipUnless
from unittest.mock import patch

from transfer_trial import Supervisor, rt, run, terminal, tickets


SETUP = """
import os, signal, subprocess, sys, time
sys.path.insert(0, sys.argv[1])
import transfer_trial as tr
"""
# Hold every commit until the real check exits, or for two seconds.
SLOW_COMMIT = """
from contextlib import contextmanager
commit = tr.rt.transaction

@contextmanager
def slow(path, **kwargs):
    with commit(path, **kwargs) as db:
        yield db
        until = time.monotonic() + 2
        while time.monotonic() < until:
            try:
                if os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                    break
            except ChildProcessError:
                break
            time.sleep(0.02)

tr.rt.transaction = slow
"""
JOB = """
tr.job("A", sys.argv[-1])
"""
# The stop at spawn is never delivered.
MISSED_STOP = """
mon = sys.monitoring
register = mon.register_callback
mon.register_callback = lambda tool, event, call: event == mon.events.PY_RETURN or register(tool, event, call)
"""
# The check is stopped and alive, but was not recorded as held.
UNRECORDED_STOP = """
mon = sys.monitoring
register = mon.register_callback

def unrecorded(code, offset, result):
    if sys._getframe(2).f_code is tr.rt.Receiver.dispatch.__code__:
        child = sys._getframe(1).f_locals["self"]
        os.kill(child.pid, signal.SIGSTOP)
        os.waitpid(child.pid, os.WUNTRACED)

mon.register_callback = lambda tool, event, call: register(
    tool, event, unrecorded if event == mon.events.PY_RETURN else call)
"""
# The stop is recorded, then the check exits before the runtime waits for it.
EXIT_AFTER_STOP = """
wait = os.waitpid

def exited(pid, options):
    found = wait(pid, options)
    if options & os.WUNTRACED:
        os.kill(pid, signal.SIGKILL)
        os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
    return found

os.waitpid = exited
"""
# Neither the stop nor the kill of an unconfirmed check succeeds inside the job.
DOUBLE_FAULT = """
wait = os.waitpid

def lost(pid, options):
    if options & os.WUNTRACED:
        raise PermissionError("stop unconfirmed")
    return wait(pid, options)

def refused(self):
    print("kill refused", file=sys.stderr)  # The final error names only the lost stop.
    raise PermissionError("kill refused")

os.waitpid, subprocess.Popen.kill = lost, refused
"""
# Run the real endpoint with a replaced job. Report and remove any process it leaves.
ENDPOINT = """
tr.SCRIPT = [sys.executable, "-I", "-B", "-c", sys.argv[2], sys.argv[1]]
try:
    tr.endpoint("A")
finally:
    with open(f"/proc/self/task/{os.getpid()}/children") as children:
        left = children.read().split()
    for pid in left:
        os.kill(int(pid), signal.SIGKILL)
    tr.emit(dict(left=len(left)))
"""
# The stop is sent, but its confirmation fails. Report whether the real check outlives the job.
LOST_STOP = """
wait, spawned = os.waitpid, []

def lost(pid, options):
    if options & os.WUNTRACED:
        spawned.append(pid)
        raise PermissionError("stop unconfirmed")
    return wait(pid, options)

os.waitpid = lost
try:
    tr.job("A", sys.argv[-1])
finally:
    try:
        os.waitid(os.P_ALL, 0, os.WEXITED | os.WNOHANG)
        print("left")
        os.kill(spawned[0], 9)
    except ChildProcessError:
        print("reaped")
"""


class Controls(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.gate = Supervisor(self.folder / "host.db")
        self.a, self.b = tickets()
        self.until = rt.now_ms() + 60000
        self.assertEqual(self.gate.reserve(self.a, self.until), "reserved")

    def test_unconfirmed_or_mismatched_results(self):
        m, a, b = self.gate, self.a, self.b
        self.assertEqual(m.launch(a, "A", lambda *_: lambda: True), True)
        self.assertEqual(m.report(a, "A", "parent", -15), "pending")
        for f in fields(a):
            other = replace(a, **{f.name: "recovery" if f.name == "step" else "changed"})
            with self.subTest(key=f.name):
                if f.name == "unit":
                    with self.assertRaises(ValueError):
                        m.report(other, "A", "child", 0)
                else:
                    self.assertEqual(m.report(other, "A", "child", 0), "mismatch")
        self.assertEqual(m.report(a, "B", "child", 0), "mismatch")
        self.assertEqual(m.report(a, "A", "child", None), "mismatch")
        self.assertEqual(m.reserve(b, self.until, a), "unconfirmed")
        self.assertNotIn("settle", m.history(a))
        self.assertEqual(m.report(a, "A", "child", -9), "closed")
        for name in ("assignment", "operation", "reservation"):
            reused = replace(b, **{name: getattr(a, name)})
            self.assertEqual(m.reserve(reused, self.until, a), "reused")

    def test_conflicting_exit_before_finalization(self):
        m, a = self.gate, self.a
        m.launch(a, "A", lambda *_: lambda: True)
        self.assertEqual(m.report(a, "A", "child", 0), "pending")
        self.assertEqual(m.report(a, "A", "child", -9), "conflict")
        self.assertEqual(m.report(a, "A", "parent", -15), "reconcile")
        self.assertEqual(m.reserve(self.b, self.until, a), "unconfirmed")
        self.assertNotIn("settle", m.history(a))

    def test_simultaneous_orders(self):
        # Finish, retry, revoke share a timestamp. Test receipt order, not wall-clock order.
        for i, order in enumerate(permutations(("finish", "retry", "revoke"))):
            with self.subTest(order=order), patch.object(rt, "now_ms", return_value=1000):
                m, a, b = Supervisor(self.folder/f"{i}.db"), self.a, self.b
                m.reserve(a, 2000)
                m.launch(a, "A", lambda *_: lambda: True)
                m.report(a, "A", "child", -9)
                sent = []
                for kind in order:
                    if kind == "finish":
                        m.report(a, "A", "parent", -15)
                        m.reserve(b, 2000, a)  # independently approved new attempt
                    elif kind == "retry":
                        self.assertEqual(m.launch(b, "B", lambda *_: self.fail(), ordered=None), "reconcile")
                        m.launch(b, "B", lambda *_: lambda: sent.append(b))
                    else:
                        m.revoke(b)
                self.assertEqual(sent, [b] if order == ("finish", "retry", "revoke") else [])
                self.assertEqual(m.launch(b, "B", lambda *_: self.fail()), "stale")

    def test_withdrawal_and_fresh_reservation(self):
        m, a = self.gate, self.a
        m.revoke(a)
        replacement = self.b
        self.assertEqual(m.reserve(replacement, self.until, a), "reserved")
        self.assertFalse(m.revoke(a))
        self.assertEqual(m.launch(a, "A", lambda *_: self.fail()), "stale")
        self.assertEqual(m.history(replacement), {"reserve": 1})
        self.assertNotIn("settle", m.history(a))

    def test_withdrawal_while_waiting_for_reply(self):
        m, a = self.gate, self.a

        def receive():
            self.assertTrue(m.revoke(a))
            self.assertEqual(m.reserve(self.b, self.until, a), "unconfirmed")
            return "late"

        self.assertEqual(m.launch(a, "A", lambda *_: receive), "late")
        self.assertEqual(m.launch(a, "A", lambda *_: self.fail()), "stale")
        self.assertNotIn("release", m.history(a))
        self.assertNotIn("settle", m.history(a))

    def test_concurrent_dispatch_and_release(self):
        m, a = self.gate, self.a
        with ThreadPoolExecutor(max_workers=6) as pool:
            attempts = list(pool.map(lambda _: m.launch(a, "A", lambda *_: lambda: "sent"), range(9)))
            self.assertEqual(attempts.count("sent"), 1)
            out = list(pool.map(lambda role: m.report(a, "A", role, 0), ["child", "parent"]*5))
            self.assertEqual(out.count("closed"), 1)
        self.assertEqual(m.reserve(self.b, self.until, a), "inapplicable")
        self.assertEqual(m.history(a)["settle"], 1)


@skipUnless(sys.platform == "linux" and hasattr(sys, "monitoring"), "Linux with CPython 3.12+")
class LocalTrial(TestCase):
    def test_lost_reports_and_reassignment(self):
        for mode in ("parent_first", "child_first"):
            with self.subTest(mode=mode), TemporaryDirectory() as folder:
                result = run(Path(folder), mode)
                self.assertEqual(result["early_reassignments"], 0)
                self.assertEqual(result["observed"]["B"]["send"], 1)
                self.assertEqual(result["restored_after_exit"], 2)

    def job(self, script):
        a, _ = tickets()
        with TemporaryDirectory() as folder, terminal(Path(folder), "A") as device:
            device("install", a, expires=rt.now_ms() + 30000)
            return subprocess.run([sys.executable, "-I", "-B", "-c", SETUP + script, str(Path(__file__).resolve().parent),
                                   a.operation], cwd=Path(folder) / "A", env={}, input="complete\n", text=True,
                                  capture_output=True, timeout=20)

    def test_a_slow_commit_does_not_let_the_check_finish_first(self):
        done = self.job(SLOW_COMMIT + JOB)
        self.assertEqual(done.returncode, 0, done.stderr)
        paused, ended = map(json.loads, done.stdout.splitlines())
        self.assertGreater(paused["child"], 0)
        self.assertEqual((ended["result"]["state"], ended["result"]["code"]), ("finished", 0))

    def test_a_missed_stop_is_not_a_pass(self):
        done = self.job(SLOW_COMMIT + MISSED_STOP + JOB)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn("child not held", done.stderr)
        self.assertEqual(done.stdout, "")

    def test_each_hold_condition_is_required(self):
        for label, fault in (("not recorded", UNRECORDED_STOP), ("already exited", EXIT_AFTER_STOP)):
            with self.subTest(label):
                done = self.job(fault + JOB)
                self.assertNotEqual(done.returncode, 0, done.stdout)
                self.assertIn("child not held", done.stderr)
                self.assertEqual(done.stdout, "")

    def test_endpoint_removes_a_check_the_job_could_not_kill(self):
        a, _ = tickets()
        until = rt.now_ms() + 30000
        lines = [json.dumps(dict(action=action, ticket=json.loads(a.encode()), expires=until)) + "\n"
                 for action in ("install", "launch")]
        with TemporaryDirectory() as folder:
            done = subprocess.run([sys.executable, "-I", "-B", "-c", SETUP + ENDPOINT,
                                   str(Path(__file__).resolve().parent), SETUP + DOUBLE_FAULT + JOB],
                                  cwd=folder, env={}, input="".join(lines), text=True,
                                  capture_output=True, timeout=20)
        self.assertEqual([json.loads(line) for line in done.stdout.splitlines()], ["installed", dict(left=0)],
                         done.stderr)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("child not held: stop unconfirmed", done.stderr)
        self.assertIn("kill refused", done.stderr)

    def test_a_failed_stop_leaves_no_check_and_no_result(self):
        done = self.job(SLOW_COMMIT + LOST_STOP)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn("stop unconfirmed", done.stderr)
        self.assertEqual(done.stdout.split(), ["reaped"])

    def test_stale_ready(self):
        a, _ = tickets()
        with TemporaryDirectory() as folder, terminal(Path(folder), "A") as device:
            until = rt.now_ms() + 30000
            device("install", a, expires=until)
            self.assertTrue(device("revoke", a))
            self.assertEqual(device("install", a, expires=until), "existing")
            self.assertEqual(device("launch", a, expires=until), "stale")
            self.assertFalse((Path(folder) / "A" / "observed.jsonl").exists())

    def test_expiry_is_not_an_exit(self):
        a, b = tickets()
        with TemporaryDirectory() as folder, terminal(Path(folder), "A") as device:
            m = Supervisor(Path(folder) / "host.db")
            until = rt.now_ms() + 1800
            m.reserve(a, until)
            device("install", a, expires=until)
            start = lambda t, deadline: device("launch", t, expires=deadline, defer=True)
            self.assertEqual(m.launch(a, "A", start), "started")
            time.sleep(max(0, until-rt.now_ms()+5)/1000)
            self.assertEqual(start(a, until)(), "stale")
            self.assertEqual(m.reserve(b, until+10000, a), "unconfirmed")
            self.assertNotIn("settle", m.history(a))
            # Let the actual receiver notice its expired assignment and kill its direct child.
            result = device("expire", a)
            self.assertEqual(result["child"], -signal.SIGKILL)
            for role, code in result.items():
                m.report(a, "A", role, code)
            self.assertEqual(m.history(a)["settle"], 1)
            self.assertEqual(m.reserve(b, until+10000, a), "reserved")
