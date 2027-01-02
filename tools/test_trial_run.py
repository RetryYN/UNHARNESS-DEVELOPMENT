"""Real processes of short Python scripts. No AI, network or quota is used."""
from contextlib import contextmanager, suppress
import ctypes
import hashlib
import itertools
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

import trial_run

WINDOWS = trial_run.WINDOWS


def spawn(*args, **options):
    created = time.time()
    process = subprocess.Popen(*args, **options)
    process.created, process.ended = created, 0
    def wait():
        process.wait()
        process.ended = time.time()
    process.waiter = threading.Thread(target=wait, daemon=True)
    process.waiter.start()
    return process


class StandIn:
    """Elsewhere trial_run starts nothing. This lets its other parts be tested. It knows nothing of descendants."""
    process, proof = None, False

    def __init__(self, limit):
        pass

    def start(self, cmd, files, cwd, env, gate):
        if gate():
            self.wall, self.asked = time.time(), time.monotonic()
            self.process = spawn(cmd, stdin=files[0], stdout=files[1], stderr=files[2], cwd=cwd, env=env,
                                 start_new_session=True)
            self.up = time.time(), time.monotonic()

    def stamps(self):
        return self.process.created, self.process.ended

    def over(self, seconds=0):
        self.process.waiter.join(seconds)
        return not self.process.waiter.is_alive()

    def left(self):
        return self.process.waiter.is_alive()

    def code(self):
        return self.process.returncode

    def memory(self):
        return None

    def kill(self):
        if self.process and StandIn.left(self):
            with suppress(ProcessLookupError):
                os.killpg(self.process.pid, signal.SIGKILL)

    def close(self, *names):
        StandIn.kill(self)
        return True


REFUSES = trial_run.Tree is None
trial_run.Tree = trial_run.Tree or StandIn
RULES = dict.fromkeys("xyz", [("quota", "out", "LIMIT", None), ("answer", "out", "DONE", [0])])
DONE, LIMIT, LONG = "print('DONE')", "print('LIMIT'); sys.exit(7)", "time.sleep(60)"
MARK = "open(sys.argv[1], 'w').close()\n"
# Writes to argv[1] until argv[2] exists, 60 s at most.
BEAT = """
end = time.time() + 60
while time.time() < end and not os.path.exists(sys.argv[2]):
    with open(sys.argv[1], "a") as file: file.write(".")
    time.sleep(.02)
"""
CHILD = f"""
subprocess.Popen([sys.executable, "-c", {"import os, sys, time" + BEAT!r}, *sys.argv[1:]], start_new_session=True)
while not os.path.exists(sys.argv[1]): time.sleep(.01)
"""


def python(code, *args):
    return [sys.executable, "-c", "import os, subprocess, sys, time\n" + code, *map(str, args)]


def until(check):
    end = time.monotonic() + 60
    while not check():
        if time.monotonic() > end:
            raise AssertionError("nothing came")
        time.sleep(.01)


def hooked(**hooks):
    """hook(tree, call) stands in for a method of the tree. tree.cmd tells which job it is."""
    base = trial_run.Tree
    def wrap(name, hook):
        def method(self, *args):
            if name == "start":
                self.cmd = " ".join(args[0])
            return hook(self, lambda: getattr(base, name)(self, *args))
        return method
    hooks.setdefault("start", lambda tree, call: call())
    return mock.patch.object(trial_run, "Tree", type("Hooked", (base,), {
        name: wrap(name, hook) for name, hook in hooks.items()}))


def creation(before=lambda line: None, after=lambda line: None):
    """Hold up a thread right around the call that starts a CLI: after the last check, or before it returns."""
    place, name = (trial_run.KERNEL, "CreateProcessW") if WINDOWS else (sys.modules[__name__], "spawn")
    real = getattr(place, name)
    def create(*args, **options):
        line = args[1].value if WINDOWS else " ".join(args[0])
        before(line)
        try:
            return real(*args, **options)
        finally:
            after(line)
    return mock.patch.object(place, name, create)


def same_as_recorded(test, folder, runs):
    """What the Futures and read() tell. Nothing runs any more, and no handle is left."""
    rows = [run.future.result(30) for run in runs]
    found = trial_run.read(folder)["received"] if runs else {}
    for run, row in zip(runs, rows):
        test.assertEqual(row["state"], found.get(row["id"], dict(state="unsettled"))["state"])
        if run.tree and WINDOWS:
            test.assertEqual([None] * 4, [run.tree.job, run.tree.timer, run.tree.thread, run.tree.process])
        elif run.tree:
            until(run.tree.over)


def recording(step):
    """step(id or None, name of the file, call) stands in for the writing of a record."""
    real = trial_run.put
    return mock.patch.object(trial_run, "put", lambda path, data: step(
        data.get("id"), path.name, lambda: real(path, data)))


class TrialRun(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.at = Path(folder.name)
        self.folder = self.at / "trial"
        self.go = threading.Event()
        self.addCleanup(self.go.set)
        self.held = set()

    def hold(self, name):
        """Until the test says go."""
        self.held.add(name)
        self.assertTrue(self.go.wait(60))

    def trial(self, slots=3, rules=RULES, name="trial"):
        return trial_run.Trial(self.at / name, rules, slots)

    def submit(self, trial, id, family="x", code=DONE, *args, limit=60, **options):
        return trial.submit(id, family, python(code, *args), limit, **options)

    def one(self, code=DONE, *args, name="trial", **options):
        with self.trial(name=name) as trial:
            return self.submit(trial, "a", "x", code, *args, **options).result()

    def still(self, path):
        time.sleep(.2)
        size = path.stat().st_size
        time.sleep(.4)
        return path.stat().st_size == size

    @contextmanager
    def held_at(self, step):
        """The job whose code has the word "hold" stops at this step, until self.go."""
        wait = lambda found: self.hold(step) if found else None
        hook = lambda tree, call: (wait("hold" in tree.cmd), call())[1]
        real = trial_run.judge
        def judge(rules, code, folder):
            wait(step == "judge" and b"hold" in (folder / "out").read_bytes())
            return real(rules, code, folder)
        def record(id, name, call):
            wait(id == "hold" and f"record {name}" == f"{step}.json")
            return call()
        with hooked(**{step: hook} if hasattr(trial_run.Tree, step) else {}), recording(record), \
                mock.patch.object(trial_run, "judge", judge), creation(
                before=lambda line: wait(step == "before" and "hold" in line),
                after=lambda line: wait(step == "after" and "hold" in line)):
            yield

    def test_others_go_on(self):
        """Whatever one job is held up at: the others start, are stopped in time, and are received meanwhile."""
        for step in ("record start", "start", "before", "after", "stamps", "over", "code", "kill", "left", "memory",
                     "judge", "close", "record end"):
            self.go.clear()
            self.held.clear()
            with self.subTest(step), self.held_at(step), self.trial(4, name=step) as trial:
                late = self.submit(trial, "late", "y", LONG, limit=.6)
                hold = self.submit(trial, "hold", "x", "print('DONE hold')")
                until(lambda: self.held)
                rows = [job.result(30) for job in (
                    late, self.submit(trial, "ok", "y"), self.submit(trial, "limit", "z", LIMIT))]
                self.assertEqual(["timeout", "answered", "quota"], [row["state"] for row in rows])
                self.assertLess(rows[0]["ended"] - rows[0]["began"], 1.6)
                self.assertFalse(hold.done())
                self.go.set()
                self.assertEqual("answered", hold.result(30)["state"])

    def test_an_ended_cli_has_no_slot(self):
        for step in "record start", "code", "kill", "left", "memory", "judge", "close", "record end":
            self.go.clear()
            self.held.clear()
            with self.subTest(step), self.held_at(step), self.trial(1, name=step) as trial:
                hold = self.submit(trial, "hold", "x", "print('DONE hold')")
                until(lambda: self.held)
                same = self.submit(trial, "same", "x")
                other = self.submit(trial, "other", "y", start_by=time.monotonic() + 30)
                self.assertEqual("answered", other.result(20)["state"])
                self.assertFalse(hold.done())
                if "record" in step:  # To record it holds up nobody, not even its family.
                    self.assertEqual("answered", same.result(20)["state"])
                else:
                    self.assertFalse(same.done())
                self.go.set()
                self.assertEqual("answered", same.result(30)["state"])

    def test_a_stopped_cli_has_no_slot(self):
        """Although nobody knows yet whether its descendants are gone."""
        with self.held_at("left"), self.trial(1) as trial:
            hold = self.submit(trial, "hold", "x", "'hold'\n" + LONG, limit=.3)
            self.assertEqual("answered", self.submit(trial, "other", "y").result(30)["state"])
            self.assertFalse(hold.done())
            self.go.set()
            self.assertEqual("timeout", hold.result()["state"])

    def test_quota_and_a_start_of_its_family(self):
        """The quota is found before the last check, or after the start: never in between."""
        for step, expected in ("start", "held"), ("before", "answered"), ("after", "answered"):
            self.go.clear()
            self.held.clear()
            with self.subTest(step), self.held_at(step), self.trial(3, name=step) as trial:
                end = self.at / f"end {step}"
                first = self.submit(trial, "first", "x", BEAT + LIMIT, self.at / f"beat {step}", end)
                new = self.submit(trial, "hold", "x", "'hold'\n" + MARK + DONE, self.at / f"new {step}")
                until(lambda: self.held)
                end.touch()
                if step == "start":  # Nothing was asked of the system yet.
                    self.assertEqual("quota", first.result(30)["state"])
                else:
                    until(lambda: trial.runs[0].pending)
                    time.sleep(.3)
                    self.assertEqual((set(), False), (trial.held, first.done()))
                self.assertEqual("answered", self.submit(trial, "other", "y").result(30)["state"])
                self.go.set()
                self.assertEqual(["quota", expected], [first.result(30)["state"], new.result(30)["state"]])
                self.assertEqual(expected == "answered", (self.at / f"new {step}").exists())
                self.assertEqual("held", self.submit(trial, "next", "x").result(30)["state"])
                self.assertEqual("answered", self.submit(trial, "last", "y").result(30)["state"])

    def test_an_end_that_its_thread_has_not_noticed(self):
        """The last check of the next one sees it, or fails to see anything. The next one waits without a slot."""
        for name in "seen", "blind":
            self.go.clear()
            self.held.clear()
            def over(tree, call):
                if "first" in tree.cmd:
                    if threading.current_thread() is tree.owner:
                        self.hold("over")
                    elif name == "blind":
                        raise OSError
                return call()
            base = trial_run.Tree
            def start(tree, call):
                tree.owner = threading.current_thread()
                return call()
            with self.subTest(name), hooked(over=over, start=start), self.trial(2, name=name) as trial:
                first = self.submit(trial, "first", "x", "'first'\n" + LIMIT)
                until(lambda: self.held and base.over(trial.runs[0].tree))
                new = self.submit(trial, "new", "x", MARK, self.at / "new")
                until(lambda: trial.runs[0].pending and trial.runs[1].waits)
                self.assertEqual((name == "blind", False), (trial.runs[0].slot, trial.runs[1].slot))
                self.assertFalse(trial.runs[1].turn.is_set())
                self.assertEqual("answered", self.submit(trial, "other", "y").result(30)["state"])
                self.assertFalse(new.done() or first.done())
                self.go.set()
                self.assertEqual(["quota", "held"], [first.result()["state"], new.result()["state"]])
            self.assertFalse((self.at / "new").exists())

    def test_one_that_runs_goes_on_after_a_quota(self):
        """Also if all files of the trial that could tell of the quota are gone."""
        end = self.at / "end"
        with self.trial(2) as trial:
            first = self.submit(trial, "first", "x", BEAT + DONE, self.at / "beat", end)
            until((self.at / "beat").exists)
            row = self.submit(trial, "limit", "x", LIMIT).result()
            self.assertEqual("quota", row["state"])
            for path in Path(row["folder"]).iterdir():
                path.unlink()
            self.assertEqual("held", self.submit(trial, "next", "x").result()["state"])
            self.assertEqual("answered", self.submit(trial, "other", "y").result()["state"])
            end.touch()
            self.assertEqual("answered", first.result()["state"])

    def test_states(self):
        now, here = time.monotonic(), self.at
        cases = dict(
            answered=(DONE, {}), failed=(DONE + "; sys.exit(3)", {}), silent=("", {}),
            forever=(DONE, dict(limit=1e300, start_by=10 ** 400)), integer=(DONE, dict(limit=10 ** 300)),
            late=("print('DONE', flush=True)\n" + LONG, dict(limit=1)),
            limit=("print('LIMIT', flush=True)\n" + LONG, dict(family="y", limit=1)), past=(DONE, dict(start_by=now)),
            long_ago=(DONE, dict(start_by=-10 ** 400)),
            no_stdin=(DONE, dict(stdin=here / "no")), no_folder=(DONE, dict(cwd=here / "no")))
        with self.trial(len(cases)) as trial:
            jobs = {id: self.submit(trial, id, options.pop("family", "x"), code, **options)
                    for id, (code, options) in cases.items()}
            jobs["no_cli"] = trial.submit("no_cli", "x", [str(here / "no")], 9)
            jobs["limit"].result()
            jobs["after_limit"] = self.submit(trial, "after_limit", "y")
            rows = {id: job.result() for id, job in jobs.items()}
        none = "not_started", None, None
        self.assertEqual(dict(
            answered=("answered", "answer", 0), failed=("unknown", None, 3), silent=("unknown", None, 0),
            forever=("answered", "answer", 0), integer=("answered", "answer", 0), late=("timeout", None, None),
            limit=("timeout", "quota", None), past=none, long_ago=none, no_stdin=none, no_folder=none, no_cli=none,
            after_limit=("held", None, None)),
            {id: (row["state"], row["evidence"], row["code"]) for id, row in rows.items()})
        self.assertEqual(["too late", "FileNotFoundError"], [rows[id]["error"] for id in ("past", "no_stdin")])
        found = trial_run.read(self.folder)
        self.assertEqual(({*rows}, [], True), ({*found["received"]}, found["unsettled"], found["complete"]))
        for id, row in rows.items():  # What is read later is what was returned.
            self.assertEqual(row, {name: found["received"][id][name] for name in row if name != "folder"} | {
                "folder": str(self.folder / found["received"][id]["job"])})

    def test_slot_of_one_that_cannot_start(self):
        with self.trial(1) as trial:
            for n in range(2):
                row = trial.submit(f"no {n}", "x", [str(self.at / "no")], 9).result()
                self.assertEqual("not_started", row["state"])
                self.assertEqual("answered", self.submit(trial, f"{n}").result()["state"])

    def test_same_as_popen(self):
        code = """
print(ascii((sys.argv[2:], sorted(os.environ.items()), os.getcwd(), sys.stdin.buffer.read())))
sys.stderr.buffer.write(bytes(range(256)))
sys.stderr.flush(); os._exit(int(sys.argv[1]))"""
        (self.at / "in").write_bytes(b"a\r\n\x00\xff\x1a")
        root = {name: os.environ[name] for name in ("SYSTEMROOT", "LD_LIBRARY_PATH") if name in os.environ}
        cases = [*itertools.product(
            ([], ["", 'a "b" c', "\\", 'x\\"', "日本 *"], ["%PATH%", "$HOME", "a\nb", "\U0001f600"]),
            (None, {}, root, root | {"Name": "日本 \U0001f600", "EMPTY": "", "lower": "a=b"}), (None, self.at),
            (os.devnull, self.at / "in"))]
        with self.trial(8) as trial:
            jobs = [self.submit(trial, str(n), "x", code, [0, 3, 255][n % 3], *args, env=env, cwd=cwd, stdin=stdin)
                    for n, (args, env, cwd, stdin) in enumerate(cases)]
            for n, ((args, env, cwd, stdin), job) in enumerate(zip(cases, jobs)):
                with self.subTest(n), open(stdin, "rb") as file:
                    direct = subprocess.run(python(code, [0, 3, 255][n % 3], *args), env=env, cwd=cwd, stdin=file,
                                            capture_output=True)
                    row = job.result()
                    self.assertEqual(
                        (direct.returncode, direct.stdout, direct.stderr),
                        (row["code"], *[Path(row["folder"], name).read_bytes() for name in ("out", "err")]))

    def test_bounds_of_time(self):
        """On clocks of its own. The limit is 10 and start_by is 5. seen: when this thread looks again."""
        for created, end, seen, step, expected in (
                (0, 9.988, 0, 0, "unknown"), (0, 9.988, 99, 0, "unknown"), (0, 10, 0, 0, "timeout"),
                (0, 10, 99, 0, "timeout"), (0, 10.012, 99, 0, "timeout"), (0, math.inf, 0, 0, "timeout"),
                (3, 12.99, 99, 0, "unknown"), (3, 13, 99, 0, "timeout"), (4.99, 5.5, 99, 0, "unknown"),
                (5, 5.5, 99, 0, "timeout"), (5, math.inf, 5, 0, "timeout"),
                # Somebody sets the clock. Then what may have been in time as well as late is neither.
                (0, 8, 99, 1.1, "unsettled"), (0, 8, 99, .9, "unknown"), (0, 9.5, 99, -.4, "unknown"),
                (0, 9.5, 99, .25, "unsettled"), (0, 9.8, 99, .5, "unsettled"), (0, 10.2, 99, -.5, "unsettled"),
                (0, 10.2, 99, .1, "timeout"),
                (0, 6, 99, 2, "unknown"), (0, 6, 99, 5, "unsettled"), (0, 6, 99, -3, "unknown"),
                (0, 8, 8, 3600, "unknown"), (0, 8, 8, -3600, "unknown"), (0, 12, 99, -3600, "unsettled"),
                (0, 12, 99, 3600, "timeout"), (0, math.inf, 0, -3600, "timeout"), (0, math.inf, 0, 3600, "timeout")):
            now, late = [max(seen, created)], [seen == 0 and end < 10]
            base = 2 ** 20  # So that the sums are exact.
            wall = lambda at: at + base + step * (at >= 7 or seen > 7)
            def over(seconds=0):  # It comes back too early, as a wait may.
                now[0] = max(now[0], min(now[0] + (seconds / 2 if seconds > .001 else seconds), end))
                found = now[0] >= end
                if late[0] and not found and not seconds:  # This thread is held up right after a look.
                    now[0], late[0] = 99, False
                return found
            tree = SimpleNamespace(wall=base, asked=0, stamps=lambda: (created + base, end + base + step * (end >= 7)),
                                   over=over, code=lambda: 0, up=(created + base, created), proof=False)
            run = SimpleNamespace(tree=tree, slot=True, stop=False, limit=10, start_by=math.inf if step else 5,
                                  row=dict.fromkeys(("error", "ended")))
            trial = SimpleNamespace(stop=False, _mark=lambda *_, **__: None)
            with self.subTest(created=created, end=end, seen=seen, step=step), \
                    mock.patch.object(trial_run, "monotonic", lambda: now[0]), \
                    mock.patch.object(trial_run, "time", lambda: wall(now[0])):
                trial_run.Trial._watch(trial, run)
                self.assertEqual((expected, "the clock was set" if expected == "unsettled" else None),
                                 (run.row["state"], run.row["error"]))
                if end < 10:  # The system saw it end in time. Nothing that comes later changes that.
                    tree.proof, now[0], late[0] = True, max(seen, created), False
                    run.row = dict.fromkeys(("error", "ended"))
                    trial_run.Trial._watch(trial, run)
                    self.assertEqual("timeout" if created >= run.start_by else "unknown", run.row["state"])
                if end == math.inf:  # It is stopped neither early nor late.
                    self.assertAlmostEqual(5 if created == 5 else 10, now[0], delta=.001)
        # The same for start_by: the clock is set by step between the last check at 4 and the first look at 6.
        for created, step, expected in (
                (4.5, .4, False), (4.5, .6, None), (5.5, .4, True), (5.5, .6, None), (4.5, 9, None)):
            with self.subTest(created=created, step=step):
                least, most = trial_run.span(SimpleNamespace(wall=4, asked=4), created - 4, (6 + step, 6))
                self.assertEqual(expected, trial_run.reached((4 + least, 4 + most), 5))
        # One of the two bounds is enough to be late. One that may have started too late is stopped at once.
        # The last one: the clock was set only after the start.
        for created, end, up, now, start_by, expected in (
                (6, 15.8, .5, 99, 5, "timeout"), (5.5, 17, .5, 99, 5.5, "timeout"), (5, 0, .5, 7, 5, "unsettled"),
                (4.5, 9, 0, 99, 5, "unknown")):
            tree = SimpleNamespace(wall=4, asked=4, stamps=lambda: (created, end), code=lambda: 0,
                                   up=(now + up, now), proof=False,
                                   over=lambda seconds=0: bool(end) or self.assertEqual(0, seconds))
            run = SimpleNamespace(tree=tree, stop=False, limit=10, start_by=start_by,
                                  row=dict.fromkeys(("error", "ended")))
            with self.subTest(end=end, start_by=start_by), mock.patch.object(trial_run, "monotonic", lambda: now), \
                    mock.patch.object(trial_run, "time", lambda: now + .5):
                trial_run.Trial._watch(SimpleNamespace(stop=False, _mark=lambda *_, **__: None), run)
                self.assertEqual(expected, run.row["state"])

        for now, expected in (4.999, None), (5, "not_started"):  # The last check before a start.
            run = SimpleNamespace(family="x", start_by=5, stop=False, row={})
            with mock.patch.object(trial_run, "monotonic", lambda: now):
                self.assertEqual(expected, trial_run.Trial._refused(
                    SimpleNamespace(stop=False, held=set(), lost=0, slots=1), run))

    def test_held_up_around_the_start_and_the_end(self):
        """The system knows when it was: only a start or an end that was really late is late."""
        pause = lambda line: time.sleep(1.5)
        for name, hooks, code, options, expected in (
                ("a", dict(before=pause), DONE, dict(start_by=1), "timeout"),
                ("b", dict(before=pause), DONE, dict(limit=1), "answered"),
                ("c", dict(after=pause), DONE, dict(start_by=1), "answered"),
                ("d", dict(after=pause), DONE, dict(limit=1), "answered"),
                ("e", dict(after=pause), "time.sleep(1.2)\n" + DONE, dict(limit=1), "timeout")):
            if "start_by" in options:
                options["start_by"] += time.monotonic()
            with self.subTest(name), creation(**hooks):
                row = self.one(code, name=name, **options)
                self.assertEqual((expected, True), (row["state"], row["stopped"]))

    def test_late_before_the_start(self):
        """While it waits for a slot, and while its start is recorded."""
        end = self.at / "end"
        with recording(lambda id, name, call: (call(), time.sleep(id == "c" and name == "start.json"))), \
                self.trial(1) as trial:
            first = self.submit(trial, "a", "x", BEAT + DONE, self.at / "beat", end)
            until((self.at / "beat").exists)
            row = self.submit(trial, "b", "y", start_by=time.monotonic() + .2).result(30)
            self.assertEqual(("not_started", "too late", False), (row["state"], row["error"], first.done()))
            end.touch()
            first.result()
            row = self.submit(trial, "c", "x", MARK, self.at / "c", start_by=time.monotonic() + .7).result()
            self.assertEqual(("not_started", "too late"), (row["state"], row["error"]))
        self.assertFalse((self.at / "c").exists())

    def test_what_cannot_be_confirmed(self):
        def broken(tree, call):
            raise KeyboardInterrupt
        looks = []
        for name, hook, state, evidence, stopped in (
                ("left", dict(left=lambda tree, call: True), "unsettled", "quota", False),
                ("blind", dict(left=broken), "unsettled", "quota", False),
                ("slow", dict(left=lambda tree, call: looks.append(1) or len(looks) < 4), "quota", "quota", True),
                ("kill", dict(kill=broken), "quota", "quota", True), ("over", dict(over=broken), "unsettled", 0, True),
                ("stamps", dict(stamps=broken), "unsettled", 0, True),
                ("code", dict(code=broken), "unsettled", 0, True),
                ("memory", dict(memory=lambda tree, call: 1 / 0), "quota", "quota", True),
                ("judge", {}, "unsettled", None, True), ("record", {}, "unsettled", "quota", True)):
            judge, put = trial_run.judge, trial_run.put
            def fail(*args):
                if name == "judge" or str(args[0]).endswith("end.json"):
                    raise OSError
                return put(*args)
            with self.subTest(name), mock.patch.object(trial_run, "STOP", .5 if stopped is False else 30), \
                    mock.patch.object(trial_run, "judge", fail if name == "judge" else judge), \
                    mock.patch.object(trial_run, "put", fail if name == "record" else put), hooked(**hook):
                with self.trial(1, name=name) as trial:
                    since = time.monotonic()
                    row = self.submit(trial, "a", "x", LIMIT).result()
                    self.assertLess(time.monotonic() - since, 10)
                    self.assertEqual((state, stopped), (row["state"], row["stopped"]))
                    self.assertEqual(stopped, row["released"])
                    if evidence != 0:  # Otherwise it may have been stopped before it said anything.
                        self.assertEqual(evidence, row["evidence"])
                    self.assertEqual(row["evidence"] == "quota", "x" in trial.held)
                    self.assertTrue(row["error"] or stopped is not True or state == "quota")
                    self.assertEqual(0, sum(run.slot or run.pending for run in trial.runs))
                found = trial_run.read(self.at / name)
                self.assertEqual(["a"] if state == "unsettled" else [], found["unsettled"])
                self.assertEqual(state != "unsettled", found["complete"])

    def test_its_family_waits_while_it_is_stopped(self):
        """It goes on after its limit, as long as stopping it has no effect. Only then it keeps its slot."""
        with mock.patch.object(trial_run, "STOP", 60), \
                hooked(kill=lambda tree, call: self.go.is_set() and call()), self.trial(2) as trial:
            first = self.submit(trial, "a", "x", LONG, limit=.5)
            until(lambda: trial.runs[0].tree and trial.runs[0].pending and trial.runs[0].row["stopped"] is False)
            second = self.submit(trial, "b")
            self.assertEqual("answered", self.submit(trial, "c", "y").result()["state"])
            self.assertEqual((True, False, False), (trial.runs[0].slot, first.done(), second.done()))
            self.go.set()
            self.assertEqual(["timeout", "answered"], [first.result()["state"], second.result()["state"]])

    def test_slots_of_what_does_not_end(self):
        """As long as nobody knows that it has ended, also while its handles are closed. Then the slot is lost."""
        base, alive = trial_run.Tree, lambda tree: "forever" in tree.cmd
        def close(tree, call):
            if alive(tree):
                self.hold("close")
            return call()
        self.addCleanup(lambda: [base.kill(tree) or base.close(tree) for tree in kept])
        kept = []
        with mock.patch.object(trial_run, "STOP", .3), self.trial(2) as trial, hooked(
                start=lambda tree, call: (alive(tree) and kept.append(tree), call())[1], close=close,
                kill=lambda tree, call: alive(tree) or call(), left=lambda tree, call: alive(tree) or call(),
                over=lambda tree, call: False if alive(tree) and tree.process else call()):
            first = self.submit(trial, "a", "x", "'forever'\n" + LONG, limit=.3)
            until(lambda: self.held)
            self.assertEqual("answered", self.submit(trial, "b", "y").result(20)["state"])
            self.assertEqual((True, False), (trial.runs[0].slot, first.done()))
            self.go.set()
            self.assertEqual(("unsettled", False, False),
                             tuple(first.result(20)[name] for name in ("state", "stopped", "released")))
            self.assertEqual("answered", self.submit(trial, "c", "x").result(20)["state"])  # In the other slot.
            last = self.submit(trial, "d", "x", "'forever'\n" + LONG, limit=1)
            waits = self.submit(trial, "e", "y")  # Without a slot nobody waits forever.
            self.assertEqual(["unsettled", "not_started"], [job.result(20)["state"] for job in (last, waits)])
            rows = [waits.result(), self.submit(trial, "f", "z").result(20)]
            self.assertEqual(["no slot is left"] * 2, [row["error"] for row in rows])
        self.assertEqual(["a", "d"], trial_run.read(self.folder)["unsettled"])

    def test_record_is_whole_or_missing(self):
        (self.at / "a.tmp").mkdir()
        with self.assertRaises(OSError):
            trial_run.put(self.at / "a.json", {})
        self.assertFalse((self.at / "a.json").exists())
        real, left = os.replace, [PermissionError] * 3
        def replace(*args):
            if left:
                raise left.pop()
            real(*args)
        with mock.patch.object(trial_run.os, "replace", replace):
            trial_run.put(self.at / "b.json", {"a": 1})
        self.assertEqual({"a": 1}, trial_run.load(self.at / "b.json"))

    def test_end_that_is_recorded_but_not_reported(self):
        def record(id, name, call):
            call()
            if id == "a" and name == "end.json":
                raise KeyboardInterrupt
        with recording(record), self.trial() as trial:
            self.assertEqual("answered", self.submit(trial, "a").result()["state"])
        same_as_recorded(self, self.folder, trial.runs)

    def test_start_that_is_not_recorded(self):
        def record(id, name, call):
            if id == "a":
                raise OSError
            call()
        with recording(record), mock.patch.object(trial_run, "GRACE", 60), self.trial() as trial:
            rows = [self.submit(trial, id, "x", MARK + DONE, self.at / id).result(20) for id in "ab"]
        self.assertEqual([("unsettled", "record: OSError"), ("answered", None)],
                         [(row["state"], row["error"]) for row in rows])
        self.assertFalse((self.at / "a").exists())
        self.assertFalse(trial_run.read(self.folder)["complete"])

    def test_interrupt(self):
        """In the block, or while its end waits for the jobs."""
        for name in "block", "end":
            beat = self.at / f"beat {name}"
            with self.subTest(name), self.assertRaises(KeyboardInterrupt), self.trial(1, name=name) as trial:
                jobs = [self.submit(trial, "a", "x", BEAT, beat, self.at / "no"), self.submit(trial, "b", "y")]
                until(beat.exists)
                since = time.monotonic()
                if name == "block":
                    raise KeyboardInterrupt
                real, left = trial_run.wait, [KeyboardInterrupt]
                def wait(*args):
                    if left:
                        raise left.pop()
                    return real(*args)
                patch = mock.patch.object(trial_run, "wait", wait)
                self.addCleanup(patch.stop)
                patch.start()
            self.assertEqual(["stopped", "not_started"], [job.result(20)["state"] for job in jobs])
            self.assertLess(jobs[0].result()["ended"] - since, 3)
            self.assertTrue(self.still(beat))
            found = trial_run.read(self.at / name)  # It was not told that these are all.
            self.assertEqual(({"a", "b"}, name == "block"), ({*found["received"]}, found["complete"]))

    def test_order_and_waiting(self):
        """Those that wait start in the order of submit. They do nothing until something has changed."""
        end = self.at / "end"
        with self.trial(1) as trial:
            jobs = [self.submit(trial, "0", "x", BEAT + DONE, self.at / "beat", end)]
            until((self.at / "beat").exists)
            jobs += [self.submit(trial, str(n), "xyzxy"[n]) for n in range(1, 5)]
            until(lambda: sum(run.waits for run in trial.runs) == 4)
            with mock.patch.object(trial, "_mark", side_effect=trial._mark) as mark:
                time.sleep(1)
                self.assertEqual(0, mark.call_count)
            end.touch()
            rows = [job.result() for job in jobs]
        self.assertTrue(all(a["ended"] <= b["began"] for a, b in zip(rows, rows[1:])))

    def test_order_after_one_that_has_no_folder(self):
        """The next one does not wait for it, as it has told that it is done."""
        real = Path.mkdir
        def mkdir(path, *args):
            if path.name.endswith("-1"):
                raise PermissionError
            real(path, *args)
        with mock.patch.object(trial_run, "GRACE", 60), self.trial() as trial, mock.patch.object(Path, "mkdir", mkdir):
            jobs = [self.submit(trial, id, "x") for id in "ab"]
            self.assertEqual(["unsettled", "answered"], [job.result(20)["state"] for job in jobs])

    def test_waiting_jobs_are_looked_at_only_after_a_change(self):
        with self.trial(1) as trial:
            idle, real = [], trial._mark
            def mark(run, **marks):
                idle.extend([marks] * all(getattr(run, name) == value for name, value in marks.items()))
                real(run, **marks)
            trial._mark = mark
            jobs = [self.submit(trial, str(n), "x", code, **options) for n, (code, options) in enumerate((
                (DONE, {}), (LONG, dict(limit=.5)), (DONE, dict(start_by=0)), (LIMIT, {}), (DONE, {})))]
            self.assertEqual(["answered", "timeout", "not_started", "quota", "held"],
                             [job.result()["state"] for job in jobs])
            self.assertEqual([], idle)

    def test_order_while_a_start_is_recorded(self):
        """A later job waits for the record of an earlier one, for a moment."""
        for grace, first in (60, "a"), (.1, "b"):
            self.go.clear()
            self.held.clear()
            with self.subTest(grace), mock.patch.object(trial_run, "GRACE", grace), \
                    recording(lambda id, name, call: (
                        id == "a" and name == "start.json" and self.hold(name), call())[1]), \
                    self.trial(1, name=first) as trial:
                jobs = [self.submit(trial, id, "x") for id in "ab"]
                until(lambda: self.held)
                if first == "b":
                    jobs[1].result(30)
                time.sleep(.3)
                self.go.set()
                a, b = [job.result(30) for job in jobs]
            self.assertEqual(first == "a", a["began"] < b["began"])

    def test_interrupt_of_submit(self):
        """Before the thread has started there is no job. Later it is stopped. Nothing else gets its folder."""
        real = threading.Thread.start
        for name, error in ("before", RuntimeError), ("before", KeyboardInterrupt), ("after", KeyboardInterrupt):
            todo = [1]
            def start(thread):
                if todo:
                    todo.pop()
                    if name == "after":
                        real(thread)
                        time.sleep(.2)
                    raise error
                real(thread)
            at = f"{name} {error.__name__}"
            with self.subTest(at), self.trial(1, name=at) as trial:
                with mock.patch.object(threading.Thread, "start", start), self.assertRaises(error):
                    self.submit(trial, "a", "x", BEAT, self.at / at / "beat", self.at / "no")
                rows = [self.submit(trial, id, "xy"[n]).result(30) for n, id in enumerate("bc")]
                self.assertEqual(["answered"] * 2, [row["state"] for row in rows])
                with self.assertRaises(ValueError):
                    self.submit(trial, "b")
            found = trial_run.read(self.at / at)
            stopped = {"a": "stopped"} if name == "after" else {}
            self.assertEqual((stopped | {"b": "answered", "c": "answered"}, True), (
                {id: row["state"] for id, row in found["received"].items()}, found["complete"]))
            self.assertTrue(name == "before" or self.still(self.at / at / "beat"))

    def test_interrupt_of_submit_while_it_waits(self):
        """It has a thread, but no slot yet. Then it is not started any more."""
        real, end = threading.Thread.start, self.at / "end"
        def start(thread):
            real(thread)
            until(lambda: trial.runs[-1].waits)
            raise KeyboardInterrupt
        with self.trial(1) as trial:
            first = self.submit(trial, "a", "x", BEAT + DONE, self.at / "beat", end)
            until((self.at / "beat").exists)
            with mock.patch.object(threading.Thread, "start", start), self.assertRaises(KeyboardInterrupt):
                self.submit(trial, "b", "y", MARK, self.at / "mark")
            end.touch()
            self.assertEqual("answered", first.result()["state"])
        self.assertEqual("not_started", trial.runs[1].future.result(0)["state"])
        self.assertFalse((self.at / "mark").exists())

    def test_trouble_at_every_line_of_the_main_thread(self):
        """Ctrl+C, or any exception. What runs is stopped, and each Future tells what is recorded."""
        def body():
            with self.trial(2, name=name) as trial:
                trials.append(trial)
                self.submit(trial, "a", "x", BEAT + DONE, self.at / name / "beat", end)
                self.submit(trial, "b", "y")
                until((self.at / name / "beat").exists)
                timer.start()
        def trace(frame, event, _):
            if frame.f_code is not body.__code__ and frame.f_code.co_filename != trial_run.__file__:
                return None
            if event == "line":
                seen.append((frame.f_code.co_name, frame.f_lineno))
                here = *seen[-1], seen.count(seen[-1])  # A line with "with" is run again at its end.
                if here == line:
                    timer.cancel()
                    hit.append(end.exists())
                    act()
                elif line is None and (here[2] == 1 or here[2] == 2 and here[0] == "body"):
                    lines.append(here)
            return trace
        # Here Python has not called __exit__() yet, and only _signal() can tell that something has come.
        outside = "body", body.__code__.co_firstlineno + 1, 2
        before = signal.getsignal(signal.SIGINT)
        self.addCleanup(signal.signal, signal.SIGINT, before)
        for kind, act in ("signal", lambda: signal.raise_signal(signal.SIGINT)), ("error", lambda: [][0]):
            lines = [None]
            for number, line in enumerate(lines):
                if kind == "error" and line == outside:
                    continue
                name, trials, hit, seen = f"{kind} {number}", [], [], []
                end = self.at / f"end {name}"
                timer = threading.Timer(.8, end.touch)  # So that __exit__() waits more than once.
                with self.subTest(name, line=line):
                    old = sys.gettrace()
                    sys.settrace(trace)
                    try:
                        body()
                    except (KeyboardInterrupt, IndexError):
                        self.assertTrue(hit)
                    else:
                        self.assertIsNone(line)
                        self.assertEqual(before, signal.getsignal(signal.SIGINT))
                    finally:
                        sys.settrace(old)
                        timer.cancel()
                        signal.signal(signal.SIGINT, before)
                    runs = trials[0].runs if trials else []
                    same_as_recorded(self, self.at / name, runs)
                    if hit == [False] and runs:
                        self.assertIn(runs[0].row["state"], ("stopped", "not_started"))
            self.assertGreater(len(lines), 40)

    def test_handler_of_ctrl_c(self):
        """It is replaced only in the block, only if there is one, and only in the main thread."""
        before, seen = signal.getsignal(signal.SIGINT), []
        self.addCleanup(signal.signal, signal.SIGINT, before)
        def mine(*args):
            seen.append(args[0])
        for name, handler in ("mine", mine), ("ignored", signal.SIG_IGN):
            signal.signal(signal.SIGINT, handler)
            with self.subTest(name), self.trial(name=name) as trial:
                self.assertEqual(name == "mine", handler != signal.getsignal(signal.SIGINT))
                signal.raise_signal(signal.SIGINT)
                self.assertEqual(name == "mine", trial.stop)
            self.assertEqual(handler, signal.getsignal(signal.SIGINT))
        self.assertEqual([signal.SIGINT], seen)
        def other():
            with self.trial(name="other"):
                seen.append(signal.getsignal(signal.SIGINT))
        signal.signal(signal.SIGINT, mine)
        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
        self.assertEqual([signal.SIGINT, mine], seen)
        with self.trial(name="changed"):
            signal.signal(signal.SIGINT, before)  # By somebody else: this stays.
        self.assertEqual(before, signal.getsignal(signal.SIGINT))

    def test_threads_that_do_not_start(self):
        """Then there is no job. The others go on."""
        def start(thread):
            raise RuntimeError
        with self.trial() as trial:
            first = self.submit(trial, "a", "x", "time.sleep(.5)\n" + DONE)
            with mock.patch.object(threading.Thread, "start", start):
                for id in "bc":
                    with self.assertRaises(RuntimeError):
                        self.submit(trial, id)
        self.assertEqual("answered", first.result(0)["state"])
        found = trial_run.read(self.folder)
        self.assertEqual((["a"], True), ([*found["received"]], found["complete"]))

    def test_others_go_on_while_a_thread_starts(self):
        real = threading.Thread.start
        def start(thread):
            if threading.current_thread() is slow:
                self.hold("start")
            real(thread)
        with self.trial() as trial:
            ok = self.submit(trial, "ok", "x", "time.sleep(.5)\n" + DONE)
            late = self.submit(trial, "late", "y", LONG, limit=.5)
            slow = threading.Thread(target=self.submit, args=(trial, "slow", "z"))
            with mock.patch.object(threading.Thread, "start", start):
                real(slow)
                until(lambda: self.held)
                self.assertEqual(["answered", "timeout"], [job.result(20)["state"] for job in (ok, late)])
                self.assertEqual("answered", self.submit(trial, "new", "z").result(20)["state"])
                self.go.set()
                slow.join()
        self.assertEqual("answered", trial.runs[2].future.result(0)["state"])

    def test_failure_in_any_step(self):
        """Before or after it is done, by whatever. The Future gets a result, and nothing is kept."""
        names = "_begin", "_watch", "_end", "_judge", "_free", "_record"
        for name, late in itertools.product(names, (False, True)):
            real, trees = getattr(trial_run.Trial, name), []
            def step(trial, run):
                trees.append(run.tree)
                if late or run.row["id"] != "a":
                    real(trial, run)
                trees.append(run.tree)
                if run.row["id"] == "a":
                    raise KeyboardInterrupt
            at = f"{name} {late}"
            with self.subTest(at), mock.patch.object(trial_run.Trial, name, step), self.trial(1, name=at) as trial:
                row = self.submit(trial, "a", "x", DONE).result(30)
                self.assertEqual("unsettled", row["state"])
                self.assertIn("record: " if at == "_begin False" else "KeyboardInterrupt", row["error"])
                if name != "_free" or late:  # Otherwise its family waits for what nobody can tell.
                    self.assertEqual("answered", self.submit(trial, "b", "x").result(30)["state"])
                self.assertTrue(all(tree.over() for tree in trees if tree and tree.process))
                self.assertFalse(WINDOWS and any(tree.job or tree.process for tree in trees if tree))

    def test_failure_after_the_start(self):
        """The CLI runs, but its start is not reported. It is stopped and proves no answer."""
        def start(tree, call):
            call()
            until((self.at / "beat").exists)
            raise OSError
        with self.trial(1) as trial:
            with hooked(start=start):
                row = self.submit(trial, "a", "x", BEAT, self.at / "beat", self.at / "end").result()
            self.assertEqual(("unsettled", "OSError", True), (row["state"], row["error"], row["stopped"]))
            self.assertTrue(self.still(self.at / "beat"))
            self.assertEqual("answered", self.submit(trial, "b").result()["state"])

    def test_pause_between_the_clocks(self):
        """At each first look at a clock this thread is held up, also right before a start and after an end."""
        for slow in "time", "monotonic":
            real, last = getattr(time, slow), {}
            def clock():
                found, me = real(), threading.current_thread()
                if last.get(me, 0) < time.perf_counter() - .2:
                    time.sleep(.4)
                last[me] = time.perf_counter()
                return found
            with self.subTest(slow), mock.patch.object(trial_run, slow, clock):
                wall, now = trial_run.clocks()
                self.assertAlmostEqual(time.time() - time.monotonic(), wall - now, delta=.1)
                last.clear()
                row = self.one(name=slow, limit=3, start_by=time.monotonic() + 3)
                self.assertEqual("answered", row["state"])
                self.assertTrue(0 < row["ended"] - row["began"] < 3)

    def test_future_cannot_be_cancelled(self):
        with self.trial(1) as trial:
            jobs = [self.submit(trial, str(n), "xyzxy"[n]) for n in range(5)]
            self.assertFalse(any(job.cancel() for job in jobs))
            rows = [job.result() for job in jobs]
        self.assertEqual(["answered"] * 5, [row["state"] for row in rows])

    def test_jobs_overlap(self):
        """Each of them waits for all the others."""
        code = MARK + "while not all(map(os.path.exists, sys.argv[2:])): time.sleep(.01)\n" + DONE
        marks = [self.at / str(n) for n in range(9)]
        with mock.patch.object(trial_run, "GRACE", 60), self.trial(9) as trial:  # Nobody has to wait that long.
            jobs = [self.submit(trial, str(n), "xy"[n % 2], code, mark, *marks, limit=40)
                    for n, mark in enumerate(marks)]
            self.assertEqual(["answered"] * 9, [job.result()["state"] for job in jobs])

    def test_wrong_input(self):
        with self.trial() as trial:
            good = dict(id="a", family="x", cmd=python(DONE), limit=60)
            self.assertEqual("answered", trial.submit(**good).result()["state"])
            for bad in (dict(id="a"), dict(id=""), dict(id=1), dict(family="no"), dict(cmd=[]), dict(cmd="python"),
                        dict(cmd=["a\0b"]), dict(limit=0), dict(limit=-1), dict(limit=math.inf), dict(limit=math.nan),
                        dict(limit="1"), dict(limit=True), dict(limit=10 ** 400), dict(start_by=math.nan),
                        dict(start_by=None), dict(env={"A=B": ""}), dict(env={"": ""}), dict(env={"A": "\0"})):
                with self.subTest(bad), self.assertRaises((ValueError, TypeError, OverflowError)):
                    trial.submit(**good | dict(id="b") | bad)
            for id, start_by, expected in ("b", 10 ** 400, "answered"), ("c", -10 ** 400, "not_started"):
                self.assertEqual(expected, trial.submit(**good | dict(id=id, start_by=start_by)).result()["state"])
        with self.assertRaises(ValueError):
            trial.submit(**good | dict(id="new"))
        for slots, rule in ((0, None), (True, None), (1.5, None), (1, ("no", "out", "a", None)),
                            (1, ("quota", "no", "a", None)), (1, ("quota", "out", "", None)),
                            (1, ("quota", "out", "a", 0))):
            with self.subTest(slots=slots, rule=rule), self.assertRaises((ValueError, TypeError)):
                self.trial(slots, {"x": [rule] if rule else []}, "wrong")
        self.assertFalse((self.at / "wrong").exists())
        with self.trial(name="empty"):
            pass
        self.assertEqual(dict(received={}, unsettled=[], complete=True), trial_run.read(self.at / "empty"))

    def test_judge(self):
        codes = [0]
        rules = [trial_run.checked_rule(*rule) for rule in (
            ("quota", "err", "LIMIT", codes), ("answer", "out", "終わり", None), ("quota", "out", "END", None))]
        codes.append(7)
        mib, done = 1 << 20, "終わり".encode()
        for a, b, code, expected in (
                (b"", b"", 0, None), (b"\xff\xfe" + done, b"", 9, "answer"), (b"", b"LIMIT", 0, "quota"),
                (b"", b"LIMIT", 7, None), (b"", b"LIMIT", None, None), (done, b"LIMIT", 0, "quota"),
                (b"LIMIT", done, 0, None), (b"END" + done, b"", 0, "answer"),
                (b"a" * 5 * mib + b"END", b"", 0, "quota"),
                *((b"a" * (mib - n) + done, b"", 0, "answer") for n in range(len(done) + 1))):
            (self.at / "out").write_bytes(a)
            (self.at / "err").write_bytes(b)
            with self.subTest(a=len(a), b=b, code=code):
                self.assertEqual((expected, {name: [len(data), hashlib.sha256(data).hexdigest()]
                                             for name, data in (("out", a), ("err", b))}),
                                 trial_run.judge(rules, code, self.at))

    def test_read(self):
        for name, second in ("A", "one"), ("B", "two"):
            with self.trial(name=name) as trial:
                for id in "same", second:
                    self.submit(trial, id, "x", f"print('DONE {name}')").result()
        (a1, a2), (b1, b2) = [sorted(path for path in (self.at / name).iterdir() if path.is_dir()) for name in "AB"]
        copy = lambda source, target, *names: [
            shutil.copy(source / name, target / name) for name in names or ("start.json", "end.json", "out", "err")]
        edit = lambda path, **change: path.write_text(json.dumps(json.loads(path.read_text()) | change))
        forge = lambda path, **change: trial_run.put(path, trial_run.load(path) | change)  # Its check fits again.
        cut = lambda path, size: path.write_bytes(path.read_bytes()[:size])
        def folder(path):
            path.unlink()
            path.mkdir()
        every = [a1.name, a2.name]
        both, one, top = {"same", "one"}, {"one"}, self.at / "A" / "trial.json"
        start, end, out, err = [a1 / name for name in ("start.json", "end.json", "out", "err")]
        for name, change, received, unsettled, complete in (
                ("whole", lambda: None, both, [], True),
                ("stray", lambda: (self.at / "A" / "1.out").mkdir(), both, [], True),
                ("no start", start.unlink, one, ["same"], False), ("no end", end.unlink, one, ["same"], False),
                ("neither", lambda: (start.unlink(), end.unlink()), one, [a1.name], False),
                ("no out", out.unlink, one, ["same"], False), ("no err", err.unlink, one, ["same"], False),
                ("out is a folder", lambda: folder(out), one, ["same"], False),
                ("err is a folder", lambda: folder(err), one, ["same"], False),
                ("cut out", lambda: cut(out, 1), one, ["same"], False),
                ("longer err", lambda: err.write_bytes(b"a"), one, ["same"], False),
                ("cut end", lambda: cut(end, -1), one, ["same"], False),
                ("cut start", lambda: cut(start, 9), one, ["same"], False),
                ("empty end", lambda: cut(end, 0), one, ["same"], False),
                *((junk, lambda junk=junk: end.write_text(junk), one, ["same"], False)
                  for junk in ("5", "{}", "[]", "null", "[" * 99999)),
                ("odd job", lambda: edit(end, job=["a"]), one, ["same"], False),
                ("odd id", lambda: edit(end, id=["a"]), one, ["same"], False),
                ("odd ids", lambda: (edit(end, id=[]), edit(start, id={})), one, [a1.name], False),
                ("other id", lambda: edit(end, id="one"), one, ["same"], False),
                ("odd state", lambda: edit(end, state=None), one, ["same"], False),
                ("odd outputs", lambda: edit(end, outputs=5), one, ["same"], False),
                ("end of the same id of B", lambda: copy(b1, a1, "end.json"), set(), every, False),
                ("records of the same id of B", lambda: copy(b1, a1, "start.json", "end.json"), set(), every, False),
                ("start of another id of B", lambda: copy(b2, a1, "start.json"), set(), every, False),
                ("start of another id of A", lambda: copy(a2, a1, "start.json"), one, ["same"], False),
                ("out of B", lambda: copy(b1, a1, "out"), one, ["same"], False),
                ("all of a job of B", lambda: shutil.copytree(b2, self.at / "A" / b2.name), set(),
                 sorted([*every, b2.name]), False),
                ("folder of B", (self.at / "A" / b2.name).mkdir, set(), sorted([*every, b2.name]), False),
                ("one more job", lambda: (self.at / "A" / f"{a1.name}9").mkdir(), both, [f"{a1.name}9"], False),
                ("top and a job of B", lambda: (shutil.copytree(b1, self.at / "A" / b1.name), shutil.copy(
                    self.at / "B" / "trial.json", top)), set(), sorted([*every, b1.name]), False),
                ("top as a start", lambda: shutil.copy(top, start), one, ["same"], False),
                ("start as the top", lambda: shutil.copy(start, top), both, [], False),
                *((f"odd {name} {path.name}", lambda path=path, name=name: edit(path, **{name: ["x"]}), one, ["same"],
                   False) for path, name in itertools.product((start, end), ("job", "id", "family", "check"))),
                *((f"odd {name}", lambda name=name: edit(end, **{name: 5}), one, ["same"], False)
                  for name in json.loads(end.read_text())),
                *((f"forged {where.name} {change}", lambda where=where, change=change: forge(where, **change), one,
                   ["same"], False) for where, change in (
                    (start, dict(family=["x"])), (start, dict(family="y")), (start, dict(more=1)),
                    (end, dict(family="y")), (end, dict(began=None)), (end, dict(state="unsettled")))),
                ("other forged id", lambda: forge(start, id="two"), one, ["two"], False),
                ("forged id", lambda: [forge(path, id=["same"]) for path in (start, end)], one, [["same"]], False),
                ("key twice", lambda: start.write_text(start.read_text().replace('"id"', '"id": "x", "id"')), one,
                 ["same"], False),
                ("more space", lambda: end.write_text(end.read_text() + " "), one, ["same"], False),
                ("other order", lambda: start.write_text(json.dumps(json.loads(start.read_text()), sort_keys=True)),
                 one, ["same"], False),
                ("odd number of jobs", lambda: edit(top, jobs=3), both, [], False),
                ("job is gone", lambda: shutil.rmtree(a1), one, [], False),
                ("odd trial", lambda: edit(top, trial=["a"]), both, [], False),
                ("no top", top.unlink, both, [], False), ("cut top", lambda: cut(top, 9), both, [], False),
                ("top of B", lambda: shutil.copy(self.at / "B" / "trial.json", top), set(), every, False)):
            with self.subTest(name):
                shutil.copytree(self.at / "A", self.at / "kept")
                try:
                    change()
                    found = trial_run.read(self.at / "A")
                finally:
                    shutil.rmtree(self.at / "A")
                    (self.at / "kept").rename(self.at / "A")
                self.assertEqual((received, unsettled, complete),
                                 ({*found["received"]}, found["unsettled"], found["complete"]))

    def test_read_prints_any_id(self):
        id = "日本語 \U0001f600 \ud800"
        with self.trial() as trial:
            self.submit(trial, id).result()
        out = subprocess.check_output([sys.executable, "-B", trial_run.__file__, self.folder],
                                      env=os.environ | {"PYTHONUTF8": "0", "PYTHONIOENCODING": "cp932"})
        self.assertEqual([id], [*json.loads(out)["received"]])

    def test_folder_is_used_once(self):
        self.assertEqual("answered", self.one()["state"])
        (self.at / "used").mkdir()
        for name in "trial", "used":
            before = {path: path.is_file() and path.read_bytes() for path in (self.at / name).rglob("*")}
            with self.subTest(name), self.assertRaises(FileExistsError):
                self.trial(name=name)
            self.assertEqual(before, {
                path: path.is_file() and path.read_bytes() for path in (self.at / name).rglob("*")})

    def test_end_of_this_process(self):
        """Another process runs the trial and is killed at each step."""
        code = """
step, at = sys.argv[1:3]
sys.path.insert(0, sys.argv[3])
sys.dont_write_bytecode = True
import test_trial_run as t
def stay(now):
    if now == step:
        open(at + "/there", "w").close()
        time.sleep(60)
put, judge = t.trial_run.put, t.trial_run.judge
def record(path, data):
    mine = data.get("id") == "a"
    stay(f"before {path.name}" * mine)
    if step == "half of the end" and mine and path.name == "end.json":
        path.with_suffix(".tmp").write_text('{"job": "')
        stay(step)
    put(path, data)
    stay(f"after {path.name}" * mine)
t.trial_run.put = record
t.trial_run.judge = lambda rules, code, folder: (
    stay("judge" * (b"mine" in (folder / "out").read_bytes())), judge(rules, code, folder))[1]
with t.creation(after=lambda line: stay("created" * ("mine" in line))), \\
        t.trial_run.Trial(at + "/trial", t.RULES, 2) as trial:
    trial.submit("done", "x", t.python(t.DONE), 60).result()
    wait = "while not os.path.exists(sys.argv[2]): time.sleep(.01)\\n"  # Only the stand-in lets it go on.
    last = (t.CHILD if t.WINDOWS else t.MARK) + wait * (step in ("created", "running")) + "print('DONE mine')"
    trial.submit("a", "y", t.python(last, at + "/beat", at + "/end"), 60)
    stay("running")
    time.sleep(60)
"""
        steps = ("before start.json", "after start.json", "created", "running", "judge", "before end.json",
                 "half of the end", "after end.json")
        found = {}
        self.addCleanup(lambda: [(self.at / step / "end").touch() for step in steps] and time.sleep(.3))
        for step in steps:
            (self.at / step).mkdir()
            found[step] = subprocess.Popen(python(code, step, self.at / step, Path(__file__).parent))
            self.addCleanup(found[step].wait)
            self.addCleanup(found[step].kill)
        for step, process in found.items():
            at = self.at / step
            with self.subTest(step):
                until((at / "there").exists)
                if step in ("created", "running"):
                    until((at / "beat").exists)
                process.kill()
                process.wait()
                got = json.loads(subprocess.check_output([sys.executable, "-B", trial_run.__file__, at / "trial"]))
                self.assertEqual({"done", "a"} if step == "after end.json" else {"done"}, {*got["received"]})
                lost = sorted(path.name for path in (at / "trial").iterdir())[1]  # Made, but not recorded.
                self.assertEqual([lost] if step == "before start.json" else [] if step == "after end.json" else ["a"],
                                 got["unsettled"])
                self.assertFalse(got["complete"])
                self.assertEqual("start.json" not in step, (at / "beat").exists())
                if WINDOWS and (at / "beat").exists():
                    self.assertTrue(self.still(at / "beat"))

    def test_other_systems_are_refused(self):
        code = "import sys; sys.path.insert(0, sys.argv[1]); import trial_run\n" + (
            "trial_run.Tree = None\n" if WINDOWS else "") + "trial_run.Trial(sys.argv[2], {}, 1)"
        found = subprocess.run([sys.executable, "-B", "-c", code, Path(__file__).parent, self.folder],
                               capture_output=True, text=True)
        self.assertIn("NotImplementedError: only Windows is supported", found.stderr)
        self.assertFalse(self.folder.exists())
        self.assertEqual(WINDOWS, not REFUSES)

    def test_example(self):
        text = Path(__file__).parents[1].joinpath("docs/governance/supervisor-trial.md").read_text(encoding="utf8")
        example, = [code for code in re.findall(r"```python\n(.*?)```", text, re.S) if "trial_run" in code]
        found = {}
        exec(example, found)
        self.assertEqual(["answered"] * 3, [row["state"] for row in found["rows"]])

    if WINDOWS:
        def test_only_the_late_one_is_stopped(self):
            beat, other, end = self.at / "beat", self.at / "other", self.at / "end"
            stranger = subprocess.Popen(python(CHILD + LONG, other, end))  # The same command, but of nobody's job.
            self.addCleanup(stranger.wait)
            self.addCleanup(stranger.kill)
            self.addCleanup(lambda: (end.touch(), time.sleep(.3)))
            with self.trial() as trial:
                late = self.submit(trial, "late", "x", CHILD + LONG, beat, end, limit=1.5)
                left = self.submit(trial, "left", "y", CHILD + DONE, self.at / "left", end)  # Only its child goes on.
                slow = self.submit(trial, "slow", "x", "time.sleep(2)\n" + DONE)
                after = self.submit(trial, "after", "x")
                rows = [job.result() for job in (late, left, slow, after)]
            self.assertEqual(["timeout", "answered", "answered", "answered"], [row["state"] for row in rows])
            self.assertEqual([None, 0, 0, 0], [row["code"] for row in rows])
            self.assertTrue(all(row["stopped"] is True for row in rows))
            self.assertTrue(1.5 <= rows[0]["ended"] - rows[0]["began"] < 3.5)
            self.assertTrue(self.still(beat) and self.still(self.at / "left"))
            self.assertIsNone(stranger.poll())
            self.assertFalse(self.still(other))
            found = trial_run.read(self.folder)
            self.assertEqual(({"late", "left", "slow", "after"}, [], True),
                             ({*found["received"]}, found["unsettled"], found["complete"]))

        def test_memory_counts_descendants(self):
            half = "a = bytearray(120 << 20)"
            row = self.one(f"{half}; subprocess.run([sys.executable, '-c', {half!r}])\n" + DONE)
            self.assertGreater(row["memory"], 240 << 20)
            self.assertLess(self.one(name="small")["memory"], 120 << 20)

        def test_handles_are_closed(self):
            def handles():
                count = ctypes.c_uint32()
                trial_run.KERNEL.GetProcessHandleCount(ctypes.c_void_p(-1), ctypes.byref(count))
                return count.value
            self.one()
            before = handles()
            with self.trial(8, name="many") as trial:
                for n in range(40):
                    trial.submit(str(n), "xyz"[n % 3], python(DONE) if n % 2 else ["no such"], 60)
            self.assertLess(handles() - before, 20)

        def test_trouble_at_every_call_of_the_system(self):
            """Before it does anything, or right after it has done it. What was started is stopped and never denied."""
            kernel, handles = trial_run.KERNEL, {"CreateJobObjectW", "CreateWaitableTimerW"}
            places = [(kernel, name) for name in (*handles, *"""SetInformationJobObject SetWaitableTimer CloseHandle
                CreateProcessW InitializeProcThreadAttributeList UpdateProcThreadAttribute DeleteProcThreadAttributeList
                GetProcessTimes QueryInformationJobObject TerminateJobObject WaitForMultipleObjects""".split())]
            places += [(trial_run._winapi, name) for name in ("WaitForSingleObject", "GetExitCodeProcess")]
            places += [(trial_run.msvcrt, "get_osfhandle"), *((os, name) for name in (
                "set_handle_inheritable", "replace", "rename", "mkdir"))]
            places += [(trial_run, "open"), (Path, "write_bytes")]
            close, makers = kernel.CloseHandle, {name: getattr(kernel, name) for name in (*handles, "CreateProcessW")}
            opened = []
            def made(name):
                def make(*args):
                    found = makers[name](*args)
                    opened.extend([found] if name in handles else args[9][:2] if found else [])
                    return found
                return make
            def closing(handle):
                found = close(handle)
                if found:
                    opened.remove(handle.value)
                return found
            for name, step in (*((name, made(name)) for name in makers), ("CloseHandle", closing)):
                patch = mock.patch.object(kernel, name, step)
                patch.start()
                self.addCleanup(patch.stop)
            cases = *itertools.product(places, (False, True), (DONE, LONG)), ((kernel, "CloseHandle"), False, None)
            for (place, name), late, code in cases:
                real, number = getattr(place, name, open), -1
                while (number := number + 1) < 9:
                    calls, started = [], []
                    def call(*args, **options):
                        calls.append(1)
                        if threading.current_thread() is threading.main_thread() or len(calls) != number + 1:
                            return real(*args, **options)
                        if not late and place is kernel:
                            return -1 if "Wait" in name else 0
                        if late:
                            found = real(*args, **options)
                            if name in handles:  # Nobody else can know of it.
                                closing(ctypes.c_void_p(found))
                        raise OSError
                    at = f"{name} {number} {late} {cases.index(((place, name), late, code))}"
                    with self.subTest(at), self.trial(1, name=at) as trial:
                        with mock.patch.object(place, name, call, create=True), creation(after=started.append):
                            row = trial.submit("a", "x", python(code) if code else ["no such"],
                                               .2 if code == LONG else 60).result(30)
                        self.assertEqual("answered", self.submit(trial, "b", "y").result(30)["state"])
                    if code and started and (late or name != "CreateProcessW"):
                        self.assertNotIn(row["state"], ("not_started", "held"))
                    if name == "CloseHandle" and late and len(calls) > number:
                        self.assertIs(False, row["released"])
                    same_as_recorded(self, self.at / at, trial.runs)
                    self.assertEqual([], opened)
                    if len(calls) <= number:
                        break

        def test_handles_that_stay_open(self):
            """This is not reported as released."""
            kernel = trial_run.KERNEL
            close = kernel.CloseHandle
            for name in "job", "timer", "thread", "process":
                def fail(handle):
                    return 0 if handle.value == wrong[0].value else close(handle)
                wrong = []
                def memory(tree, call):
                    wrong.append(getattr(tree, name))
                with self.subTest(name), hooked(memory=memory), self.trial(name=name) as trial:
                    with mock.patch.object(kernel, "CloseHandle", fail):
                        row = self.submit(trial, "a").result()
                    self.assertEqual(("answered", False), (row["state"], row["released"]))
                    self.assertTrue(trial.runs[0].tree.close())

        def test_slot_of_one_that_ends_with_its_job(self):
            """To stop it had no effect, but to close its job had."""
            with mock.patch.object(trial_run, "STOP", .3), self.trial(1) as trial:
                with hooked(kill=lambda tree, call: None):
                    first = self.submit(trial, "a", "x", LONG, limit=.3).result()
                self.assertEqual(("unsettled", False), (first["state"], first["stopped"]))
                self.assertEqual("answered", self.submit(trial, "b").result()["state"])

        def test_timer(self):
            """It is never later than the limit, and who waits for the CLI looks again when it is over."""
            self.assertLessEqual(-trial_run.Tree(2).due.value, (2 - .016) * 1e7)
            tree = trial_run.Tree(.3)
            self.addCleanup(tree.close)
            with open(os.devnull, "rb") as stdin, open(os.devnull, "wb") as out, open(os.devnull, "wb") as err:
                tree.start(python(LONG), (stdin, out, err), None, None, lambda: True)
            since = time.monotonic()
            self.assertFalse(tree.over(20))
            self.assertLess(time.monotonic() - since, 10)
            self.assertFalse(tree.proof or tree.over())
            tree.kill()
            self.assertTrue(tree.over(20))
            self.assertFalse(tree.proof)

        def test_end_that_the_system_saw(self):
            """This thread is held up after the wait, and somebody sets the clock. With a limit that is over, too."""
            for name, code, step, expected in (
                    ("a", DONE, 3, "answered"), ("b", DONE, -3, "answered"), ("c", "time.sleep(1.6)", 3, "timeout")):
                shift = [0]
                def over(tree, call):
                    found = call()
                    if found and not shift[0]:
                        time.sleep(1.5)
                        shift[0] = step
                    return found
                with self.subTest(name), hooked(over=over), \
                        mock.patch.object(trial_run, "time", lambda: time.time() + shift[0]):
                    self.assertEqual(expected, self.one(code, name=name, limit=1.2)["state"])

        def test_outputs_are_released(self):
            with self.trial(8) as trial:
                jobs = [self.submit(trial, str(n), "xyz"[n % 3], "print('DONE', flush=True)\n" + LONG, limit=.3)
                        for n in range(48)]
                for job in jobs:
                    row = job.result()
                    self.assertEqual(("timeout", True), (row["state"], row["released"]))
                    for name in "out", "err":
                        Path(row["folder"], name).unlink()

        def test_ctrl_c(self):
            """A real one, in a console of its own, while the trial waits as the example does."""
            code = f"""
import ctypes, threading
sys.path.insert(0, {str(Path(__file__).parent)!r})
import trial_run
from concurrent.futures import wait
kernel = ctypes.windll.kernel32
kernel.SetConsoleCtrlHandler(None, 0)
threading.Timer(1, lambda: kernel.GenerateConsoleCtrlEvent(0, 0)).start()
with trial_run.Trial(sys.argv[1], dict(x=[]), 1) as trial:
    job = trial.submit("a", "x", [sys.executable, "-c", "import time; time.sleep(60)"], 60)
    while int(sys.argv[2]) and wait([job], timeout=0.5).not_done:
        pass
"""
            for inside in 0, 1:
                hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW)
                command = python(code, self.at / f"trial {inside}", inside)
                subprocess.run([command[0], "-B", *command[1:]], timeout=30, startupinfo=hidden,
                               creationflags=subprocess.CREATE_NEW_CONSOLE)
                found = trial_run.read(self.at / f"trial {inside}")
                self.assertEqual(("stopped", True), (found["received"]["a"]["state"], found["complete"]))

        def test_output_that_nobody_else_may_read(self):
            """For a while: then the quota is found. For too long: nobody knows, and its family goes on."""
            create = ctypes.WinDLL("kernel32").CreateFileW
            create.restype = ctypes.c_void_p
            for name, wait, expected in ("short", 30, ["quota", "held"]), ("long", .3, ["unsettled", "answered"]):
                opened = []
                def memory(tree, call):
                    if "LIMIT" in tree.cmd:
                        path = self.at / name / trial.runs[0].folder.name / "out"
                        opened.append(ctypes.c_void_p(create(str(path), 1 << 31, 0, None, 3, 0, None)))
                        threading.Timer(1.5, trial_run.KERNEL.CloseHandle, opened).start()
                with self.subTest(name), mock.patch.object(trial_run, "STOP", wait), hooked(memory=memory), \
                        self.trial(name=name) as trial:
                    jobs = [self.submit(trial, "a", "x", LIMIT)]
                    until(lambda: opened)
                    jobs.append(self.submit(trial, "b"))
                    self.assertEqual(expected, [job.result()["state"] for job in jobs])
                    self.assertEqual(name == "short", jobs[0].result()["evidence"] == "quota")
                    time.sleep(1.5)

        def test_outputs_in_use(self):
            for name, wait, expected in ("long", .5, False), ("short", 30, True):
                opened = []
                def memory(tree, call):  # Somebody opens it just after the end.
                    opened.append(open(self.at / name / trial.runs[0].folder.name / "err", "rb"))
                    threading.Timer(1, opened[0].close).start()
                with self.subTest(name), mock.patch.object(trial_run, "STOP", wait), hooked(memory=memory), \
                        self.trial(name=name) as trial:
                    row = self.submit(trial, "a").result()
                    self.assertEqual(("answered", expected), (row["state"], row["released"]))
                    until(lambda: opened[0].closed)


if __name__ == "__main__":
    unittest.main()
