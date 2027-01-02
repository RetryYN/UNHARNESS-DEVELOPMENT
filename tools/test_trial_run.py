"""Real processes of short Python scripts. No AI, network or quota is used."""
import itertools
import json
import math
import os
from pathlib import Path
import re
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
TREE = trial_run.WindowsTree if WINDOWS else trial_run.LinuxTree
RULES = dict.fromkeys("xyz", [("quota", "out", "LIMIT", None), ("answer", "out", "DONE", [0])])
DONE, LIMIT, LONG = "print('DONE')", "print('LIMIT'); sys.exit(7)", "time.sleep(60)"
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
    def wrap(name, hook):
        def method(self, *args):
            if name == "start":
                self.cmd = " ".join(args[0])
            return hook(self, lambda: getattr(TREE, name)(self, *args))
        return method
    hooks.setdefault("start", lambda tree, call: call())
    return mock.patch.object(trial_run, TREE.__name__, type("Hooked", (TREE,), {
        name: wrap(name, hook) for name, hook in hooks.items()}))


def creation(before=0, after=0):
    """Hold up this process right around the creation of the CLI, after the last look at the clock."""
    place, name = (trial_run.KERNEL, "CreateProcessW") if WINDOWS else (subprocess, "Popen")
    real = getattr(place, name)
    def create(*args, **options):
        time.sleep(before)
        try:
            return real(*args, **options)
        finally:
            time.sleep(after)
    return mock.patch.object(place, name, create)


class TrialRun(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.at = Path(folder.name)
        self.folder = self.at / "trial"

    def trial(self, slots=3, rules=RULES, name="trial"):
        return trial_run.Trial(self.at / name, rules, slots)

    def submit(self, trial, id, family="x", code=DONE, *args, limit=60, **options):
        return trial.submit(id, family, python(code, *args), limit, **options)

    def one(self, code=DONE, *args, name="trial", rules=RULES, **options):
        with self.trial(name=name, rules=rules) as trial:
            return self.submit(trial, "a", "x", code, *args, **options).result()

    def still(self, path):
        time.sleep(.2)
        size = path.stat().st_size
        time.sleep(.4)
        return path.stat().st_size == size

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
        for row in rows:  # What is read later is what was returned.
            later = found["received"][row["id"]]
            self.assertEqual(row, {name: later[name] for name in row} | {
                name: str(self.folder / later[name]) for name in ("out", "err")})

    def test_states(self):
        now, here = time.monotonic(), self.at
        cases = dict(
            answered=(DONE, {}), quota=(LIMIT, dict(family="z")), failed=(DONE + "; sys.exit(3)", {}), silent=("", {}),
            limit=("print('LIMIT', flush=True)\n" + LONG, dict(family="y", limit=2)),
            late=("print('DONE', flush=True)\n" + LONG, dict(limit=2)), forever=(DONE, dict(limit=1e300)),
            integer=(DONE, dict(limit=10 ** 300)), past=(DONE, dict(start_by=now)),
            no_stdin=(DONE, dict(stdin=here / "no")), no_folder=(DONE, dict(cwd=here / "no")))
        with self.trial(len(cases) + 2) as trial:
            jobs = {id: self.submit(trial, id, options.pop("family", "x"), code, **options)
                    for id, (code, options) in cases.items()}
            jobs["no_cli"] = trial.submit("no_cli", "x", [str(here / "no")], 9)
            rows = {id: job.result() for id, job in jobs.items()}
        self.assertEqual(dict(
            answered=("answered", "answer", 0), quota=("quota", "quota", 7), failed=("unknown", None, 3),
            silent=("unknown", None, 0), limit=("quota", "quota", None), late=("timeout", None, None),
            forever=("answered", "answer", 0), integer=("answered", "answer", 0), past=("not_started", None, None),
            no_stdin=("not_started", None, None), no_folder=("not_started", None, None),
            no_cli=("not_started", None, None)),
            {id: (row["state"], row["evidence"], row["code"]) for id, row in rows.items()})
        self.assertEqual(["too late", "FileNotFoundError"], [rows[id]["error"] for id in ("past", "no_stdin")])
        self.assertEqual({*rows}, {*trial_run.read(self.folder)["received"]})

    def test_same_as_popen(self):
        code = """
os.environ.pop("TRIAL_RUN_JOB", None)  # The only difference, on Linux.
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
                    self.assertEqual((direct.returncode, direct.stdout, direct.stderr),
                                     (row["code"], Path(row["out"]).read_bytes(), Path(row["err"]).read_bytes()))

    def test_bounds_of_time(self):
        """On a clock of its own. The limit is 10 and start_by is 5."""
        for end, latest, expected in (
                (0, 0, "answered"), (9.999, 0, "answered"), (10, 0, "timeout"), (10.001, 0, "timeout"),
                (math.inf, 0, "timeout"), (1, 4.999, "answered"), (1, 5, "timeout"), (math.inf, 5.001, "timeout")):
            clock, kills = [0], []
            def over(seconds=0):  # It comes back too early, as a wait may.
                clock[0] = max(clock[0], min(clock[0] + (seconds / 2 if seconds > .001 else seconds), end))
                return clock[0] >= end
            tree = SimpleNamespace(began=lambda: (0, latest), over=over, end=lambda seen: (0, seen),
                                   left=lambda: False, kill=lambda: kills.append(clock[0]))
            run = SimpleNamespace(tree=tree, limit=10, start_by=5, closing=False, row=dict.fromkeys(("error", "ended")))
            with self.subTest(end=end, latest=latest), mock.patch.object(trial_run, "monotonic", lambda: clock[0]):
                trial_run.Trial._watch(SimpleNamespace(stop=False), run)
                self.assertEqual(expected, run.row["state"])
                self.assertEqual([0 if latest >= 5 else min(end, 10)], kills)  # Neither early nor late.

    def test_held_up_around_the_start(self):
        """Between the last look at the clock and the start, and between the start and the next look."""
        seen = "answered" if WINDOWS else "timeout"  # Windows keeps the time of the start.
        with creation(before=1.6):
            row = self.one(name="a", start_by=time.monotonic() + 1)
            self.assertEqual(("timeout", "started too late", True), (row["state"], row["error"], row["stopped"]))
            self.assertEqual(seen, self.one(name="b", limit=1)["state"])
        with creation(after=1.6):
            self.assertEqual(seen, self.one(name="c", start_by=time.monotonic() + 1)["state"])
            self.assertEqual("timeout", self.one("time.sleep(1.3)\n" + DONE, name="d", limit=1)["state"])

    def test_late_before_the_start(self):
        """While it waits for a slot, and while its start is recorded."""
        with self.trial(1) as trial:
            first = self.submit(trial, "a", "x", BEAT + DONE, self.at / "beat", self.at / "go")
            until((self.at / "beat").exists)
            row = self.submit(trial, "b", "y", start_by=time.monotonic() + .2).result(30)
            self.assertEqual(("not_started", "too late", False), (row["state"], row["error"], first.done()))
            (self.at / "go").touch()
            first.result()
            log = trial._log
            trial._log = lambda **row: (log(**row), time.sleep(1))[0]
            row = self.submit(trial, "c", "x", "open(sys.argv[1], 'w')", self.at / "c", start_by=time.monotonic() + .7)
            self.assertEqual(("not_started", "too late"), (row.result()["state"], row.result()["error"]))
        self.assertFalse((self.at / "c").exists())

    def test_held_up_after_the_end(self):
        """Windows keeps the time of the end. Linux does not: what is seen late is late."""
        real, ahead = time.time, [0]
        def end(tree, call):
            ahead[0] = 3600  # Somebody sets the clock. It must not make a late end early.
            return call()
        with mock.patch.object(trial_run, "time", lambda: real() + ahead[0]), \
                hooked(began=lambda tree, call: (time.sleep(3), call())[1], end=end), self.trial() as trial:
            jobs = [self.submit(trial, "early", "x", DONE, limit=1.5),
                    self.submit(trial, "late", "y", "time.sleep(1.8)\n" + DONE, limit=1.5)]
            self.assertEqual([("answered" if WINDOWS else "timeout", "answer"), ("timeout", "answer")],
                             [(job.result()["state"], job.result()["evidence"]) for job in jobs])

    def test_nine_at_once(self):
        """Six are held up for 2 s, each at another step. The limits of the other three are kept."""
        def hold(step):
            return lambda tree, call: (time.sleep(2 * (f"hold {step}" in tree.cmd)), call())[1]
        real = trial_run.judge
        def judge(rules, code, files):
            time.sleep(2 * (b"hold judge" in files["out"].read_bytes()))
            return real(rules, code, files)
        steps = "log", "start", "began", "left", "kill", "judge"
        with hooked(**{step: hold(step) for step in ("start", "began", "left", "kill")}), \
                mock.patch.object(trial_run, "judge", judge), \
                self.trial(9, dict.fromkeys(["z", *steps], RULES["x"])) as trial:
            log = trial._log
            def slow(**row):
                time.sleep(2 * (row["event"] == "end" and row["id"] == "log"))
                return log(**row)
            trial._log = slow
            late = [self.submit(trial, f"late{n}", "z", LONG, limit=1.5 + n / 4) for n in range(3)]
            held = [self.submit(trial, step, step, f"print('DONE hold {step}')") for step in steps]
            for n, job in enumerate(late):
                row = job.result()
                self.assertEqual("timeout", row["state"])
                self.assertLess(row["ended"] - row["began"] - 1.5 - n / 4, 1)
            self.assertEqual(["answered"] * 6, [job.result()["state"] for job in held])
        self.assertTrue(trial_run.read(self.folder)["complete"])

    def test_judging_holds_up_only_its_family(self):
        go, judged, real = self.at / "go", threading.Event(), trial_run.judge
        self.addCleanup(judged.set)
        def judge(rules, code, files):
            self.assertTrue(code != 7 or judged.wait(60))
            return real(rules, code, files)
        with mock.patch.object(trial_run, "judge", judge), self.trial(3) as trial:
            running = self.submit(trial, "running", "x", BEAT + DONE, self.at / "beat", go)
            until((self.at / "beat").exists)
            limit = self.submit(trial, "limit", "x", LIMIT)
            until(lambda: any(run.closing for run in trial.busy))
            new = self.submit(trial, "new", "x", "open(sys.argv[1], 'w')", self.at / "new")
            late = self.submit(trial, "late", "z", LONG, limit=1)
            self.assertEqual("timeout", late.result(60)["state"])
            self.assertEqual("answered", self.submit(trial, "other", "y").result(60)["state"])  # The only free slot.
            self.assertFalse(new.done() or limit.done())
            judged.set()
            self.assertEqual(["quota", "held"], [limit.result()["state"], new.result()["state"]])
            with open(self.folder / "log.jsonl", "r+b") as file:  # Nothing in the folder tells that x is held.
                file.truncate(0)
            self.assertEqual("held", self.submit(trial, "newer", "x").result()["state"])
            self.assertEqual("answered", self.submit(trial, "another", "y").result()["state"])
            go.touch()
            self.assertEqual("answered", running.result()["state"])
        self.assertFalse((self.at / "new").exists())
        for name in os.listdir(self.folder):
            self.assertRegex(name, r"^(log\.jsonl|\w{16}-\d+\.(out|err))$")

    def test_an_end_while_the_next_is_recorded(self):
        """It gives its slot to another family, also while the thread of the ended one has not noticed."""
        for name, code, expected in ("limit", LIMIT, ["quota", "held"]), ("done", DONE, ["answered"] * 2):
            go = self.at / f"go {name}"
            with self.subTest(name), hooked(end=lambda tree, call: (time.sleep(.5), call())[1]), \
                    self.trial(2, name=name) as trial:
                log = trial._log
                def slow(**row):
                    n = log(**row)
                    if (row["event"], row["id"]) == ("start", "new"):
                        go.touch()
                        until(trial.busy[0].tree.over)
                    return n
                trial._log = slow
                first = self.submit(trial, "first", "x", BEAT + code, self.at / name / "beat", go)
                new, other = self.submit(trial, "new", "x"), self.submit(trial, "other", "y")
                self.assertEqual([*expected, "answered"], [job.result()["state"] for job in (first, new, other)])
                if expected[1] == "answered":
                    self.assertLess(other.result()["began"], new.result()["began"])
                    self.assertLess(first.result()["ended"], new.result()["began"])
            self.assertEqual({"first", "new", "other"}, {*trial_run.read(self.at / name)["received"]})

    def test_its_family_waits_while_it_is_stopped(self):
        """It goes on after its limit, because stopping it has no effect."""
        self.addCleanup(lambda: ((self.at / "end").touch(), time.sleep(.3)))
        with mock.patch.object(trial_run, "STOP", 1), self.trial(2) as trial:
            with hooked(kill=lambda tree, call: None):
                first = self.submit(trial, "a", "x", CHILD + BEAT, self.at / "beat", self.at / "end", limit=1)
                until(lambda: any(run.closing for run in trial.busy))
            second = self.submit(trial, "b")
            self.assertEqual(["unsettled", "answered"], [first.result()["state"], second.result()["state"]])
        rows = [json.loads(line) for line in (self.folder / "log.jsonl").read_bytes().splitlines()]
        self.assertEqual([("start", "a"), ("end", "a"), ("start", "b"), ("end", "b")],
                         [(row["event"], row["id"]) for row in rows[1:-1]])

    def test_one_that_cannot_be_looked_at(self):
        def over(tree, call):
            if "broken" in tree.cmd:
                raise OSError
            return call()
        with hooked(over=over, began=lambda tree, call: (time.sleep("broken" in tree.cmd), call())[1]), \
                self.trial() as trial:
            jobs = [self.submit(trial, "a", "x", "print('broken')"), self.submit(trial, "b"),
                    self.submit(trial, "c", "y")]
            a, b, c = [job.result() for job in jobs]
        self.assertEqual(["unknown", "answered", "answered"], [row["state"] for row in (a, b, c)])
        self.assertTrue(c["began"] < a["ended"] < b["began"])

    def test_one_slot_keeps_the_order(self):
        with self.trial(1) as trial:
            rows = [job.result() for job in [self.submit(trial, str(n), "xy"[n % 2]) for n in range(5)]]
        self.assertTrue(all(a["ended"] <= b["began"] for a, b in zip(rows, rows[1:])))

    def test_what_cannot_be_confirmed(self):
        def broken(tree, call):
            raise OSError
        looks = []
        for name, hook, expected in (
                ("left", dict(left=lambda tree, call: True), "unsettled"), ("blind", dict(left=broken), "unsettled"),
                ("slowly", dict(left=lambda tree, call: looks.append(1) or len(looks) < 4 or call()), "quota"),
                ("kill", dict(kill=broken), "quota"), ("unseen", dict(over=broken), "unknown"),
                ("memory", dict(memory=broken), "quota")):
            code = "print('DONE')" if name == "unseen" else LIMIT
            with self.subTest(name), mock.patch.object(trial_run, "STOP", 1 if expected == "unsettled" else 30), \
                    hooked(**hook), self.trial(1, name=name) as trial:
                row = self.submit(trial, "a", "x", code).result()
                self.assertEqual((expected, expected != "unsettled"), (row["state"], row["stopped"]))
                if expected == "unsettled":  # Its output proves nothing.
                    self.assertIsNone(row["evidence"])
                    self.assertEqual(["a"], trial_run.read(self.at / name)["unsettled"])
                self.assertEqual("held" if expected == "quota" else expected, self.submit(trial, "b").result()["state"])

    def test_log_that_cannot_be_written(self):
        with self.trial() as trial:
            job = self.submit(trial, "a", "x", BEAT + DONE, self.at / "beat", self.at / "go")
            until((self.at / "beat").exists)
            with mock.patch.object(trial_run.os, "fsync", side_effect=OSError):
                (self.at / "go").touch()
                self.assertEqual(("unsettled", "log: OSError"), (job.result()["state"], job.result()["error"]))
            self.assertEqual("not_started", self.submit(trial, "b", "y").result()["state"])
        self.assertFalse(trial_run.read(self.folder)["complete"])

    def test_exception_ends_all(self):
        with self.assertRaises(KeyError), self.trial(1) as trial:
            jobs = [self.submit(trial, "a", "x", CHILD + LONG, self.at / "beat", self.at / "end"),
                    self.submit(trial, "b", "y")]
            until((self.at / "beat").exists)
            raise KeyError
        self.assertEqual([("unknown", "stopped"), ("not_started", "stopped")],
                         [(job.result()["state"], job.result()["error"]) for job in jobs])
        self.assertTrue(self.still(self.at / "beat"))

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
            self.assertEqual("answered", trial.submit(**good | dict(id="b")).result()["state"])
        with self.assertRaises(ValueError):
            trial.submit(**good | dict(id="c"))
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
        out, err, codes = self.at / "out", self.at / "err", [0]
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
            out.write_bytes(a)
            err.write_bytes(b)
            with self.subTest(a=len(a), b=b, code=code):
                self.assertEqual(expected, trial_run.judge(rules, code, dict(out=out, err=err)))

    def test_read(self):
        names = {}
        for folder, second in ("A", "one"), ("B", "two"):
            with self.trial(name=folder) as trial:
                for id in "same", second:
                    self.assertEqual("answered", self.submit(trial, id).result()["state"])
            names[folder] = {n: [f"{trial.trial}-{n}.err", f"{trial.trial}-{n}.out"] for n in (1, 3)}
        log, (a, b) = self.at / "A" / "log.jsonl", [
            (self.at / name / "log.jsonl").read_bytes().splitlines(True) for name in "AB"]
        whole, first, files = b"".join(a), names["A"][1], names["A"][1] + names["A"][3]
        # Lines: 0 trial, 1 start of same, 2 its end, 3 start of one or two, 4 its end, 5 close.
        for name, lines, received, unsettled in (
                ("whole", a, {"same", "one"}, []), ("no close", a[:5], {"same", "one"}, []),
                ("no last newline", [whole[:-1]], {"same", "one"}, []),
                ("cut in an end", [whole[:-len(a[5]) - 9]], {"same"}, ["one"]),
                ("cut in a start", [*a[:3], a[3][:20]], {"same"}, names["A"][3]),
                ("no start", a[:1] + a[2:], {"one"}, ["same"]), ("no end", a[:2] + a[3:], {"one"}, ["same"]),
                ("neither", a[:1] + a[3:], {"one"}, first), ("no first line", a[1:], {"same", "one"}, []),
                ("end twice", a[:3] + a[2:], {"one"}, ["same"]), ("nothing", [], set(), files),
                ("same id of B", a[:1] + b[1:3] + a[3:], {"one"}, first),
                ("end of B", a[:2] + b[2:3] + a[3:], {"one"}, ["same"]),
                ("start of B", a[:1] + b[1:2] + a[2:], {"one"}, ["same"]),
                ("other id of B", a[:1] + b[3:4] + a[2:], {"one"}, ["same"]),
                ("first line of B", b[:1] + a[1:], {"same", "one"}, []), ("all of B", b, set(), files),
                ("B as well", a + b, {"same", "one"}, []), ("B before", b + a, {"same", "one"}, []),
                *((str(junk), a[:2] + [junk + b"\n"] + a[3:], {"one"}, ["same"])
                  for junk in (b"", b"5", b"{}", b"[]", b"\xff", b"null"))):
            log.write_bytes(b"".join(lines))
            with self.subTest(name):
                found = trial_run.read(log.parent)
                self.assertEqual((received, sorted(unsettled), name == "whole"),
                                 ({*found["received"]}, found["unsettled"], found["complete"]))
        log.write_bytes(whole)
        for mine, theirs in zip(first, names["B"][1]):  # An output of B is not that of this trial.
            (log.parent / mine).unlink()
            (log.parent / theirs).write_bytes((self.at / "B" / theirs).read_bytes())
        (log.parent / "1.out").mkdir()
        found = trial_run.read(log.parent)
        self.assertEqual(({"one"}, sorted(["same", *names["B"][1]])), ({*found["received"]}, found["unsettled"]))
        log.unlink()
        self.assertFalse(trial_run.read(log.parent)["complete"])

    def test_folder_is_used_once(self):
        self.assertEqual("answered", self.one()["state"])
        (self.at / "used").mkdir()
        for name in "trial", "used":
            before = {path: path.read_bytes() for path in (self.at / name).iterdir()}
            with self.subTest(name), self.assertRaises(FileExistsError):
                self.trial(name=name)
            self.assertEqual(before, {path: path.read_bytes() for path in (self.at / name).iterdir()})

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
with t.hooked(began=lambda tree, call: (stay("created" * ("beat" in tree.cmd)), call())[1]), \\
        t.trial_run.Trial(at + "/trial", t.RULES, 2) as trial:
    trial.submit("done", "x", t.python(t.DONE), 60).result()
    log, judge, write = trial._log, t.trial_run.judge, trial.file.write
    def slow(**row):
        stay("before " + row["event"])
        if step == "half of end" and row["event"] == "end":
            trial.file.write(b'{"trial": "')
            trial.file.flush()
            stay(step)
        n = log(**row)
        stay("after " + row["event"])
        return n
    trial._log = slow
    t.trial_run.judge = lambda *args: (stay("judge"), judge(*args))[1]
    wait = "while not os.path.exists(sys.argv[2]): time.sleep(.01)"  # On Linux it goes on.
    last = t.CHILD + (wait if step in ("created", "running") else t.DONE)
    trial.submit("a", "y", t.python(last, at + "/beat", at + "/end"), 60)
    stay("running")
    time.sleep(60)
"""
        steps = ("before start", "after start", "created", "running", "judge", "before end", "half of end", "after end")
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
                self.assertEqual({"done", "a"} if step == "after end" else {"done"}, {*got["received"]})
                self.assertEqual([] if step in ("before start", "after end") else ["a"], got["unsettled"])
                self.assertFalse(got["complete"])
                self.assertEqual(step not in ("before start", "after start"), (at / "beat").exists())
                if WINDOWS and (at / "beat").exists():  # On Linux they may go on.
                    self.assertTrue(self.still(at / "beat"))

    def test_example(self):
        text = Path(__file__).parents[1].joinpath("docs/governance/supervisor-trial.md").read_text(encoding="utf8")
        example, = [code for code in re.findall(r"```python\n(.*?)```", text, re.S) if "trial_run" in code]
        found = {}
        exec(example, found)
        self.assertEqual(["answered"] * 3, [row["state"] for row in found["rows"]])

    if WINDOWS:
        def test_memory_counts_descendants(self):
            half = "a = bytearray(120 << 20)"
            row = self.one(f"{half}; subprocess.run([sys.executable, '-c', {half!r}])\n" + DONE)
            self.assertGreater(row["memory"], 240 << 20)
            self.assertLess(self.one(name="small")["memory"], 120 << 20)
    else:
        def test_thread_that_outlives_the_first_one(self):
            """/proc shows such a process as ended."""
            code = f"""
import ctypes, platform, threading
def beat():{BEAT.replace(chr(10), chr(10) + "    ")}
threading.Thread(target=beat).start()
ctypes.CDLL(None).syscall(60 if platform.machine() == "x86_64" else 93, 0)"""
            start = f"""
subprocess.Popen([sys.executable, "-c", {"import os, sys, time" + code!r}, *sys.argv[1:]], start_new_session=True)
while not os.path.exists(sys.argv[1]): time.sleep(.01)
time.sleep(.5)
"""
            row = self.one(start + DONE, self.at / "beat", self.at / "end")
            self.assertEqual(("answered", True), (row["state"], row["stopped"]))
            self.assertTrue(self.still(self.at / "beat"))

        def test_session_counts_without_the_variable(self):
            code = CHILD.replace("start_new_session=True", "env={}") + DONE
            row = self.one(code, self.at / "beat", self.at / "end")
            self.assertEqual(("answered", True), (row["state"], row["stopped"]))
            self.assertTrue(self.still(self.at / "beat"))


if __name__ == "__main__":
    unittest.main()
