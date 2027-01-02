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
    process = subprocess.Popen(*args, **options)
    process.waiter = threading.Thread(target=process.wait, daemon=True)
    process.waiter.start()
    return process


class StandIn:
    """Elsewhere trial_run starts nothing. This lets its other parts be tested. It knows nothing of descendants."""
    process = ended = None
    alive = -math.inf

    def start(self, cmd, files, cwd, env, gate, resume):
        if gate():
            self.asked = trial_run.monotonic()
            if not resume(lambda: None):
                return
            proc = spawn(cmd, stdin=files[0], stdout=files[1], stderr=files[2], cwd=cwd, env=env,
                         start_new_session=True)
            def commit():
                self.process = proc
            if not resume(commit):
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                return
            self.up = trial_run.monotonic()

    def over(self, seconds=0):
        if self.ended is None:
            before = trial_run.monotonic()
            self.process.waiter.join(seconds)
            if not self.process.waiter.is_alive():
                now = trial_run.monotonic()
                self.ended = now if self.ended is None else min(self.ended, now)
            else:
                self.alive = max(self.alive, before + max(0.0, seconds))
        return self.ended is not None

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
            test.assertEqual([None] * 3, [run.tree.job, run.tree.thread, run.tree.process])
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

    def test_delay_between_end_observation_and_timestamp(self):
        """Top-priority boundary: a delay between observing process exit and reading its timestamp.

        1) Delay stays before limit -> answered (pre-deadline completion not missed).
        2) Delay crosses limit -> unsettled (not falsely timeout or answered).
        3) Delay right after timestamp capture (even 1 us before limit, 0ms fixed margin) + wall-clock jumps -> answered.
        """
        for step in (3600, -3600):
            # (1) Real process: small delay strictly between end wait returning and monotonic() stays < limit.
            real_mono = trial_run.monotonic
            paused = [False]
            def mono_small():
                if not paused[0] and sys._getframe(1).f_code.co_name == "over":
                    paused[0] = True
                    time.sleep(0.15)
                return real_mono()
            with self.subTest(case="small_delay", step=step), \
                    mock.patch.object(trial_run, "monotonic", mono_small), \
                    mock.patch.object(time, "time", lambda s=step, r=time.time: r() + s):
                row = self.one(DONE, name=f"small_{step}", limit=3.0)
                self.assertEqual(("answered", None, True), (row["state"], row["error"], row["stopped"]))

            # (2) Real process: crossing delay strictly between end wait returning and monotonic() -> unsettled.
            paused = [False]
            def mono_cross():
                if not paused[0] and sys._getframe(1).f_code.co_name == "over":
                    paused[0] = True
                    time.sleep(1.8)
                return real_mono()
            with self.subTest(case="cross_delay_unsettled", step=step), \
                    mock.patch.object(trial_run, "monotonic", mono_cross), \
                    mock.patch.object(time, "time", lambda s=step, r=time.time: r() + s):
                row = self.one(DONE, name=f"cross_{step}", limit=1.5)
                self.assertEqual(("unsettled", "deadline could not be confirmed", True, "answer"),
                                 (row["state"], row["error"], row["stopped"], row["evidence"]))

            # (3) Delay right AFTER monotonic() captured pre-deadline exit (1 us before limit, 0ms margin) -> answered.
            now, wall_shift = [0.0], [0]
            def synth_over(seconds=0):
                if tree.ended is not None:
                    return True
                before = now[0]
                now[0] = min(now[0] + seconds, 9.999999)
                if now[0] >= 9.999999:
                    tree.ended = 9.999999
                    now[0] = 50.0  # Long delay after timestamp capture.
                    wall_shift[0] = step
                    return True
                tree.alive = max(tree.alive, before + seconds)
                return False
            tree = SimpleNamespace(asked=0.0, up=0.0, ended=None, alive=-math.inf, over=synth_over, code=lambda: 0)
            run = SimpleNamespace(tree=tree, slot=True, stop=False, limit=10.0, start_by=math.inf,
                                  row=dict.fromkeys(("error", "ended")))
            with self.subTest(case="after_timestamp_0ms_margin", step=step), \
                    mock.patch.object(trial_run, "monotonic", lambda: now[0]), \
                    mock.patch.object(time, "time", lambda r=time.time: r() + wall_shift[0]):
                trial_run.Trial._watch(SimpleNamespace(stop=False, _mark=lambda *_, **__: None), run)
                self.assertEqual(("unknown", None, 9.999999), (run.row["state"], run.row["error"], run.row["ended"]))

    def test_others_go_on(self):
        """Whatever one job is held up at: the others start, are stopped in time, and are received meanwhile."""
        for step in ("record start", "start", "before", "after", "over", "code", "kill", "left", "memory",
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
        """Table 1 monotonic-only deadline matrix: 0ms margin, WAIT_TIMEOUT alive preservation, delays, exact boundary, wall jumps."""
        # (asked, up, start_by, end, delay_pre, delay_post, delay_after_timeout, expected, error)
        cases = (
            # 1. Before deadline (including 1 us before limit: 0ms fixed margin), with post-timestamp delay.
            (0.0, 0.0, 5.0, 9.999999, 0.0, 50.0, 0.0, "unknown", None),
            (0.0, 0.002, 5.0, 9.999, 0.0, 50.0, 0.0, "unknown", None),
            (3.0, 3.0, 5.0, 12.999, 0.0, 50.0, 0.0, "unknown", None),
            (4.999, 4.9999, 5.0, 5.5, 0.0, 50.0, 0.0, "unknown", None),
            # 2. Ambiguous: delay between end observation and timestamp crosses limit, or launch straddles start_by.
            (0.0, 0.0, 5.0, 9.5, 2.0, 0.0, 0.0, "unsettled", "deadline could not be confirmed"),
            (0.0, 0.0, 5.0, 9.999, 0.001, 0.0, 0.0, "unsettled", "deadline could not be confirmed"),
            (0.0, 0.01, 5.0, 10.005, 0.0, 0.0, 0.0, "unsettled", "deadline could not be confirmed"),
            # Pre-deadline WAIT_TIMEOUT (alive < deadline) followed by crossing delay + early exit -> unsettled.
            (0.0, 0.0, 5.0, 9.5, 0.0, 0.0, 2.0, "unsettled", "deadline could not be confirmed"),
            (4.5, 5.5, 5.0, 6.0, 0.0, 0.0, 0.0, "unsettled", "deadline could not be confirmed"),
            (4.5, 5.5, 5.0, math.inf, 0.0, 0.0, 0.0, "unsettled", "deadline could not be confirmed"),
            # 3. Exact deadline (equal to limit or start_by is NEVER before deadline).
            (0.0, 0.0, 5.0, 10.0, 0.0, 0.0, 0.0, "unsettled", "deadline could not be confirmed"),
            (0.0, 0.0, 5.0, math.inf, 0.0, 0.0, 0.0, "timeout", None),
            (5.0, 5.0, 5.0, 5.5, 0.0, 0.0, 0.0, "timeout", None),
            (5.0, 5.0, 5.0, math.inf, 0.0, 0.0, 0.0, "timeout", None),
            # 4. At-deadline WAIT_TIMEOUT (unfinished at deadline) followed by long delay & later exit -> timeout (High 2).
            (0.0, 0.0, 5.0, 10.2, 0.0, 0.0, 2.0, "timeout", None),
            (3.0, 3.0, 5.0, 13.05, 0.0, 0.0, 2.0, "timeout", None),
            # 5. After deadline -> timeout.
            (0.0, 0.002, 5.0, math.inf, 0.0, 0.0, 0.0, "timeout", None),
            (5.5, 5.6, 5.0, 6.0, 0.0, 0.0, 0.0, "timeout", None),
        )
        for asked, up, start_by, end, delay_pre, delay_post, delay_to, expected, err in cases:
            for wall_step in (0, 3600, -3600):
                now, delayed_to = [up], [False]
                def over(seconds=0):
                    if tree.ended is not None:
                        return True
                    before = now[0]
                    target = before + seconds
                    if end <= target:
                        now[0] = max(before, end) + delay_pre
                        tree.ended = now[0]
                        now[0] += delay_post
                        return True
                    now[0] = target
                    tree.alive = max(tree.alive, target)
                    if delay_to and not delayed_to[0] and seconds > 0 and (
                            (expected == "timeout" and target >= up + 10.0)
                            or (expected == "unsettled" and target >= 9.0 and target < up + 10.0)):
                        delayed_to[0] = True
                        now[0] += delay_to  # Monitor delayed after WAIT_TIMEOUT until after CLI exited.
                    return False
                tree = SimpleNamespace(asked=asked, up=up, ended=None, alive=-math.inf, over=over, code=lambda: 0)
                run = SimpleNamespace(tree=tree, slot=True, stop=False, limit=10.0, start_by=start_by,
                                      row=dict.fromkeys(("error", "ended")))
                trial = SimpleNamespace(stop=False, _mark=lambda *_, **__: None)
                with self.subTest(asked=asked, up=up, end=end, pre=delay_pre, post=delay_post,
                                  to=delay_to, wall=wall_step), \
                        mock.patch.object(trial_run, "monotonic", lambda: now[0]), \
                        mock.patch.object(time, "time", lambda w=wall_step, r=time.time: r() + w):
                    trial_run.Trial._watch(trial, run)
                    self.assertEqual((expected, err), (run.row["state"], run.row["error"]))
                    if end == math.inf and asked < start_by and up < start_by:
                        self.assertAlmostEqual(up + 10.0, now[0], delta=0.001)

        for now_v, expected in (4.999999, None), (5.0, "not_started"):  # Exact start_by before launch is refused.
            run = SimpleNamespace(family="x", start_by=5.0, stop=False, row={})
            with mock.patch.object(trial_run, "monotonic", lambda: now_v):
                self.assertEqual(expected, trial_run.Trial._refused(
                    SimpleNamespace(stop=False, held=set(), lost=0, slots=1), run))

    def test_held_up_around_the_start_and_the_end(self):
        """Pure monotonic bounds around launch and exit: late start never accepted; straddling launch is unsettled."""
        pause = lambda *_: time.sleep(1.2)
        # (a) Delay AFTER gate() before asked/CreateProcessW: asked >= start_by -> timeout; fast DONE -> answered.
        real_start = trial_run.Tree.start
        def delayed_before_asked(self_tree, cmd, files, cwd, env, gate, resume):
            def paused_gate():
                ok = gate()
                if ok:
                    time.sleep(1.2)
                return ok
            return real_start(self_tree, cmd, files, cwd, env, paused_gate, resume)
        with mock.patch.object(trial_run.Tree, "start", delayed_before_asked):
            row_a = self.one(DONE, name="after_gate_start_by", start_by=time.monotonic() + 0.6)
            self.assertEqual(("timeout", True), (row_a["state"], row_a["stopped"]))
            row_b = self.one(DONE, name="after_gate_limit", limit=1.0)
            self.assertEqual(("answered", True), (row_b["state"], row_b["stopped"]))

        # (b) Delay INSIDE CreateProcessW (between asked and up) straddling start_by or limit -> unsettled;
        #     slow job still running past up + limit -> timeout.
        for name, hooks, code, options, expected in (
                ("straddle_start_by", dict(before=pause), DONE, dict(start_by=0.6), "unsettled"),
                ("straddle_after_start_by", dict(after=pause), DONE, dict(start_by=0.6), "unsettled"),
                ("straddle_limit", dict(after=pause), DONE, dict(limit=0.8), "unsettled"),
                ("still_late", dict(after=pause), "time.sleep(2.5)\n" + DONE, dict(limit=0.8), "timeout")):
            if "start_by" in options:
                options["start_by"] += time.monotonic()
            with self.subTest(name), creation(**hooks):
                row = self.one(code, name=name, **options)
                self.assertEqual((expected, True), (row["state"], row["stopped"]))
                if expected == "unsettled":
                    self.assertEqual("deadline could not be confirmed", row["error"])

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

        # Double fault (post-replace OSError + unreadable file for STOP): Future is unsettled, read() later recovers.
        real_read = Path.read_bytes
        def fail_read(path):
            if path.name == "end.json":
                raise PermissionError
            return real_read(path)
        def record_err(id, name, call):
            call()
            if id == "a" and name == "end.json":
                raise OSError
        with mock.patch.object(trial_run, "STOP", 0.1), recording(record_err), \
                mock.patch.object(Path, "read_bytes", fail_read), self.trial(name="double") as trial:
            row = self.submit(trial, "a").result()
            self.assertEqual(("unsettled", "record: OSError"), (row["state"], row["error"]))
        found = trial_run.read(self.at / "double")
        self.assertEqual(("answered", True), (found["received"]["a"]["state"], found["complete"]))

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
        """On whole-trial interrupt, __exit__ returns immediately without recording interrupted jobs as received."""
        for name in "block", "end":
            beat, mark = self.at / f"beat {name}", self.at / f"wait {name}"
            with self.subTest(name), self.assertRaises(KeyboardInterrupt), self.trial(1, name=name) as trial:
                self.submit(trial, "done", "x", DONE).result()
                jobs = [self.submit(trial, "a", "x", BEAT, beat, self.at / "no"),
                        self.submit(trial, "b", "y", MARK + DONE, mark)]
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
            self.assertLess(time.monotonic() - since, 0.5)  # __exit__ returned immediately without blocking.
            self.assertTrue(trial.stop and trial.closed)
            self.assertEqual("unsettled", jobs[0].result(20)["state"])
            self.assertTrue(self.still(beat))
            self.assertFalse(mark.exists())
            found = trial_run.read(self.at / name)
            self.assertEqual(({"done"}, False), ({*found["received"]}, found["complete"]))
            self.assertIn("a", found["unsettled"])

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

    def test_signal_handler_is_not_changed(self):
        """Trial never touches SIGINT handlers: custom, ignored, nested same instance, or worker thread."""
        before, seen = signal.getsignal(signal.SIGINT), []
        self.addCleanup(signal.signal, signal.SIGINT, before)
        def mine(number, frame):
            seen.append((number, frame.f_code.co_name))
        for name, handler in ("mine", mine), ("ignored", signal.SIG_IGN), ("default", signal.default_int_handler):
            signal.signal(signal.SIGINT, handler)
            with self.subTest(name), self.trial(name=name) as trial:
                self.assertEqual(handler, signal.getsignal(signal.SIGINT))
                with trial:  # Re-entering same instance never changes or recurses handlers.
                    self.assertEqual(handler, signal.getsignal(signal.SIGINT))
                if name == "mine":
                    signal.raise_signal(signal.SIGINT)
            self.assertEqual(handler, signal.getsignal(signal.SIGINT))
        self.assertEqual(1, len(seen))
        self.assertEqual(signal.SIGINT, seen[0][0])
        self.assertTrue(seen[0][1])

        def other():
            with self.trial(name="other"):
                seen.append((signal.SIGINT, signal.getsignal(signal.SIGINT) is mine))
        signal.signal(signal.SIGINT, mine)
        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
        self.assertEqual((signal.SIGINT, True), seen[-1])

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
def after_start(tree, call):
    out = call()
    if "mine" in tree.cmd:
        stay("created")
    return out
with t.hooked(start=after_start), t.trial_run.Trial(at + "/trial", t.RULES, 2) as trial:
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
            kernel, handles = trial_run.KERNEL, {"CreateJobObjectW"}
            places = [(kernel, name) for name in (*handles, *"""SetInformationJobObject CloseHandle
                CreateProcessW ResumeThread InitializeProcThreadAttributeList UpdateProcThreadAttribute
                DeleteProcThreadAttributeList QueryInformationJobObject TerminateJobObject""".split())]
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
                            return 0xFFFFFFFF if name == "ResumeThread" else 0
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
            for name in "job", "thread", "process":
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

        def test_end_that_the_system_saw(self):
            """Pre-deadline real completions (single and 9 parallel) survive post-observation delay past limit and wall jumps."""
            real_mono = trial_run.monotonic
            for name, code, limit, step, expected in (
                    ("fwd_near", DONE, 30.0, 3, "answered"), ("back_near", DONE, 30.0, -3, "answered"),
                    ("over_limit", "time.sleep(1.5)\n" + DONE, 0.6, 3, "timeout")):
                shift = {}
                def start(tree, call):
                    tree.owner = threading.current_thread()
                    return call()
                def over(tree, call, lim=limit):
                    found = call()
                    me = threading.current_thread()
                    if found and me is getattr(tree, "owner", None) and me not in shift:
                        time.sleep(0.15)
                        shift[me] = lim + 10.0  # Post-observation delay pushes monotonic() well past limit.
                    return found
                with self.subTest(name), hooked(start=start, over=over), \
                        mock.patch.object(trial_run, "monotonic", lambda: real_mono() + shift.get(threading.current_thread(), 0.0)), \
                        mock.patch.object(time, "time", lambda s=step, r=time.time: r() + s):
                    self.assertEqual(expected, self.one(code, name=name, limit=limit)["state"])

            # 9 parallel real processes with post-over delay past limit + wall clock shift (r4 #1 regression).
            shift9, limit9 = {}, 30.0
            def start_9(tree, call):
                tree.owner = threading.current_thread()
                return call()
            def over_9(tree, call):
                found = call()
                me = threading.current_thread()
                if found and me is getattr(tree, "owner", None) and me not in shift9:
                    time.sleep(0.15)
                    shift9[me] = limit9 + 10.0
                return found
            with self.subTest("parallel9"), hooked(start=start_9, over=over_9), \
                    mock.patch.object(trial_run, "monotonic", lambda: real_mono() + shift9.get(threading.current_thread(), 0.0)), \
                    mock.patch.object(time, "time", lambda r=time.time: r() + 2), \
                    self.trial(9, name="parallel9") as trial:
                jobs = [self.submit(trial, f"j{n}", "xyz"[n % 3], DONE, limit=limit9) for n in range(9)]
                rows = [job.result(30) for job in jobs]
            self.assertEqual(["answered"] * 9, [row["state"] for row in rows])
            self.assertEqual(9, len(shift9))

        def test_outputs_are_released(self):
            with self.trial(8) as trial:
                jobs = [self.submit(trial, str(n), "xyz"[n % 3], "print('DONE', flush=True)\n" + LONG, limit=.3)
                        for n in range(48)]
                for job in jobs:
                    row = job.result()
                    self.assertEqual(("timeout", True), (row["state"], row["released"]))
                    for name in "out", "err":
                        Path(row["folder"], name).unlink()

        def test_unfinished_at_deadline_survives_delay(self):
            """High 2 regression: real WaitForSingleObject WAIT_TIMEOUT at deadline stays timeout despite later delay & exit."""
            # (1) Hook WindowsTree.over and (2) hook _winapi.WaitForSingleObject directly: WAIT_TIMEOUT at deadline
            #     followed by 0.6s delay while CLI exits with DONE -> must stay timeout (never unsettled/answered).
            for via in ("over", "winapi"):
                delayed = [False]
                if via == "over":
                    def over_hook(tree, call):
                        found = call()
                        if not found and not delayed[0] and tree.alive >= tree.up + 0.38:
                            delayed[0] = True
                            time.sleep(0.6)
                        return found
                    cm = hooked(over=over_hook)
                else:
                    real_wfso = trial_run._winapi.WaitForSingleObject
                    def wfso_hook(h, ms):
                        res = real_wfso(h, ms)
                        if res == trial_run._winapi.WAIT_TIMEOUT and ms > 0 and not delayed[0]:
                            # Delay on the final slice that reaches the 0.38s deadline.
                            if time.monotonic() - started[0] >= 0.38:
                                delayed[0] = True
                                time.sleep(0.6)
                        return res
                    cm = mock.patch.object(trial_run._winapi, "WaitForSingleObject", wfso_hook)
                started = [time.monotonic()]
                with self.subTest(via=via), cm:
                    row = self.one("time.sleep(0.55)\n" + DONE, name=f"to_{via}", limit=0.38)
                self.assertTrue(delayed[0])
                self.assertEqual(("timeout", True), (row["state"], row["stopped"]))
                found = trial_run.read(self.at / f"to_{via}")
                self.assertEqual(("timeout", True), (found["received"]["a"]["state"], found["complete"]))

            # (3) Contrast: pre-deadline WAIT_TIMEOUT (alive < deadline) followed by crossing delay + early exit -> unsettled.
            delayed = [False]
            def pre_over(tree, call):
                found = call()
                if not found and not delayed[0] and tree.alive > -math.inf and tree.alive < tree.up + 0.6:
                    delayed[0] = True
                    time.sleep(0.8)
                return found
            with self.subTest("pre_deadline_wait_timeout_then_delay"), hooked(over=pre_over):
                row = self.one("time.sleep(0.15)\n" + DONE, name="pre_to", limit=0.6)
            self.assertTrue(delayed[0])
            self.assertEqual(("unsettled", "deadline could not be confirmed", True),
                             (row["state"], row["error"], row["stopped"]))

        def test_ctrl_c(self):
            """Table 2 real Windows Ctrl+C: block, register, before_exit (High 3), enter_exit, exit_wait, after_gate (High 1), after_resume."""
            other, end = self.at / "stranger_beat", self.at / "stranger_end"
            stranger = subprocess.Popen(python(CHILD + LONG, other, end))
            self.addCleanup(stranger.wait)
            self.addCleanup(stranger.kill)
            self.addCleanup(lambda: (end.touch(), time.sleep(.3)))
            until(other.exists)
            code = f"""
import ctypes, threading, unittest.mock as mock
sys.path.insert(0, {str(Path(__file__).parent)!r})
import test_trial_run as t
import trial_run
from concurrent.futures import wait
mode, folder, beat, end_p, wait_mark, stamp_p = sys.argv[1:7]
kernel = ctypes.windll.kernel32
kernel.SetConsoleCtrlHandler(None, 0)
armed = threading.Event()
def send_ctrl_c():
    open(stamp_p, "w").write(str(time.monotonic()))
    kernel.GenerateConsoleCtrlEvent(0, 0)
def fire():
    t.until(lambda: armed.is_set())
    time.sleep(0.15)
    send_ctrl_c()
if mode not in ("before_exit", "enter_exit"):
    threading.Thread(target=fire, daemon=True).start()
if mode == "after_gate":
    real_cp, real_rt = trial_run.KERNEL.CreateProcessW, trial_run.KERNEL.ResumeThread
    gate_hit, cp_done, resumed_late = threading.Event(), threading.Event(), [0]
    def slow_cp(*args):
        is_late = "late_start_marker" in args[1].value
        if is_late:
            gate_hit.set()
            armed.set()
            t.until(lambda: trial.stop)
            time.sleep(0.01)  # Resume CreateProcessW 10ms after trial.stop is set (High 1).
        try:
            return real_cp(*args)
        finally:
            if is_late:
                cp_done.set()
    def spy_rt(h):
        if gate_hit.is_set():
            resumed_late[0] += 1
        return real_rt(h)
    try:
        with mock.patch.object(trial_run.KERNEL, "CreateProcessW", slow_cp), \\
                mock.patch.object(trial_run.KERNEL, "ResumeThread", spy_rt), \\
                trial_run.Trial(folder, t.RULES, 2) as trial:
            trial.submit("done", "x", t.python(t.DONE), 60).result()
            fut = trial.submit("late_start", "y", t.python("'late_start_marker'\\n" + t.MARK + t.DONE, wait_mark), 60)
            t.until(gate_hit.is_set)
            time.sleep(5)
    except KeyboardInterrupt:
        cp_done.wait(2.0)  # Ensure slow_cp actually ran CreateProcessW + CREATE_SUSPENDED abort path.
        late_row = fut.result(2.0)
        if resumed_late[0] or late_row["began"] is not None:
            open(wait_mark, "w").write(f"resumed={{resumed_late[0]}} began={{late_row['began']}}")
        raise
elif mode == "after_resume":
    real_rt = trial_run.KERNEL.ResumeThread
    def hook_rt(h):
        res = real_rt(h)
        armed.set()
        return res
    with mock.patch.object(trial_run.KERNEL, "ResumeThread", hook_rt), \\
            trial_run.Trial(folder, t.RULES, 2) as trial:
        trial.submit("done", "x", t.python(t.DONE), 60).result()
        job = trial.submit("run", "x", t.python(t.CHILD + t.LONG, beat, end_p), 60)
        t.until(lambda: os.path.exists(beat))
        while wait([job], timeout=0.5).not_done:
            pass
elif mode in ("before_exit", "enter_exit"):
    ready_exit, fired = [False], [False]
    def run_block():
        with trial_run.Trial(folder, t.RULES, 2) as trial:
            trial.submit("done", "x", t.python(t.DONE), 60).result()
            trial.submit("run", "x", t.python(t.CHILD + t.LONG, beat, end_p), 60)
            t.until(lambda: os.path.exists(beat))
            ready_exit[0] = True
    def trace(frame, event, _):
        if fired[0]:
            return None
        if ready_exit[0]:
            if mode == "before_exit" and event == "line" and frame.f_code is run_block.__code__:
                if frame.f_lineno == run_block.__code__.co_firstlineno + 1:
                    fired[0] = True
                    send_ctrl_c()
                    time.sleep(0.1)
                    return None
            if mode == "enter_exit" and event == "call" and frame.f_code is trial_run.Trial.__exit__.__code__:
                fired[0] = True
                send_ctrl_c()
                time.sleep(0.1)
                return None
        return trace
    sys.settrace(trace)
    try:
        run_block()
    finally:
        sys.settrace(None)
else:
    with trial_run.Trial(folder, t.RULES, 1 if mode == "block" else 2) as trial:
        trial.submit("done", "x", t.python(t.DONE), 60).result()
        job = trial.submit("run", "x", t.python(t.CHILD + t.LONG, beat, end_p), 60)
        if mode == "block":
            trial.submit("wait", "y", t.python(t.MARK + t.DONE, wait_mark), 60)
            t.until(lambda: os.path.exists(beat))
            armed.set()
            while wait([job], timeout=0.5).not_done:
                pass
        elif mode == "exit_wait":
            t.until(lambda: os.path.exists(beat))
            armed.set()
        elif mode == "register":
            t.until(lambda: os.path.exists(beat))
            real_work = trial._work
            def slow_work(run):
                if run.row["id"] == "reg":
                    armed.set()
                    time.sleep(2.5)
                return real_work(run)
            with mock.patch.object(trial, "_work", slow_work):
                trial.submit("reg", "y", t.python(t.MARK + t.DONE, wait_mark), 60)
"""
            for mode in ("block", "register", "before_exit", "enter_exit", "exit_wait", "after_gate", "after_resume"):
                folder = self.at / f"ctrl_{mode}"
                beat = self.at / f"beat_{mode}"
                wait_mark = self.at / f"wait_{mode}"
                stamp_p = self.at / f"stamp_{mode}"
                hidden = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW)
                command = python(code, mode, folder, beat, self.at / f"no_{mode}", wait_mark, stamp_p)
                proc = subprocess.Popen([command[0], "-B", *command[1:]], startupinfo=hidden,
                                        creationflags=subprocess.CREATE_NEW_CONSOLE)
                self.addCleanup(proc.kill)
                until(stamp_p.exists)
                since_sig = time.monotonic()
                proc.wait(timeout=10)  # Must exit promptly (never hang on non-daemon threads or 2.5s reg wait!).
                exit_elapsed = time.monotonic() - since_sig
                with self.subTest(mode):
                    self.assertLess(exit_elapsed, 2.0)
                    if mode != "after_gate":
                        self.assertTrue(beat.exists())
                        self.assertTrue(self.still(beat))
                    self.assertFalse(wait_mark.exists())
                    self.assertIsNone(stranger.poll())
                    self.assertFalse(self.still(other))
                    found = trial_run.read(folder)
                    self.assertEqual({"done"}, {*found["received"]})
                    self.assertEqual("answered", found["received"]["done"]["state"])
                    self.assertFalse(found["complete"])
                    # Existing folder still rejected without modification.
                    before = {p: p.is_file() and p.read_bytes() for p in folder.rglob("*")}
                    with self.assertRaises(FileExistsError):
                        trial_run.Trial(folder, RULES, 1)
                    self.assertEqual(before, {p: p.is_file() and p.read_bytes() for p in folder.rglob("*")})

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
