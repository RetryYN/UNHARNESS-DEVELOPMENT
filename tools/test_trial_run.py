"""Real processes of a fake CLI. No AI, network or quota is used."""
from contextlib import closing
import ctypes
import gc
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock
import warnings

import trial_run

# beat FILE: writes until it is stopped, 60 s at most. Otherwise a list of steps to follow.
FAKE = '''
import ctypes, json, os, pathlib, platform, signal, subprocess, sys, threading, time
def beat(path):
    end = time.time() + 60
    while time.time() < end:
        with open(path, "a") as f: f.write(".")
        time.sleep(.02)
if sys.argv[1] == "beat": beat(sys.argv[2]); sys.exit()
if sys.argv[1] == "leaderless":  # Linux: only the main thread ends (system call exit). Another one goes on.
    threading.Thread(target=beat, args=sys.argv[2:]).start()
    ctypes.CDLL(None).syscall(60 if platform.machine() == "x86_64" else 93, 0)
for step, value in json.loads(sys.argv[1]):
    if step == "say": print(json.dumps({"type": value}), flush=True)
    if step == "child":  # In its own session, so that stopping a process group would miss it.
        quiet = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.DEVNULL)
        subprocess.Popen([sys.executable, __file__, "beat", value], start_new_session=True, **quiet)
        while not pathlib.Path(value).exists(): time.sleep(.01)
    if step == "leaderless":
        pid = subprocess.Popen([sys.executable, __file__, step, value], start_new_session=True).pid
        while pathlib.Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[0] != "Z": time.sleep(.01)
        while not pathlib.Path(value).exists(): time.sleep(.01)
    if step == "nested": subprocess.Popen([sys.executable, __file__, json.dumps(value)]).wait()
    if step == "wait":
        for _ in range(3000):
            if pathlib.Path(value).exists(): break
            time.sleep(.01)
        else: sys.exit("nothing came")
    if step == "touch": pathlib.Path(value).touch()
    if step == "sleep": time.sleep(value)
    if step == "kill_parent": os.kill(os.getppid(), signal.SIGKILL)
    if step == "beat": beat(value)
    if step == "exit": sys.exit(value)
'''
LIMIT = 1000  # Seconds on the clock of limit_when(), not of the test.
RULES = dict.fromkeys("xy", [("quota", "out", '"quota"', None), ("answer", "out", '"answer"', None)])
# A host with a fault: change(tree, found) may replace what a look has found. tree.full: its CLI says "quota".
FAULTY = """
import os, sys, time
sys.path.insert(0, FOLDER)
import trial_run as t
class Tree(t.WindowsTree if t.WINDOWS else t.LinuxTree):
    stopping = False
    def start(self, cmd, **options):
        self.full = '"quota"' in cmd[-1]
        super().start(cmd, **options)
    def kill(self):
        self.stopping = True
        super().kill()
    def look(self): return change(self, super().look())
change = lambda tree, found: found
t.WindowsTree = t.LinuxTree = Tree
"""


class ScriptedTree:
    """No process and no real time: each look takes `step` s. The CLI ends at `end`, its children at `childless`."""
    def __init__(self, step=0.199, end=1e9, childless=0, stubborn=0, fault=None):
        self.now, self.step, self.end, self.childless, self.stubborn = 0, step, end, childless, stubborn
        self.fault, self.stopped, self.kills, self.looks = fault, None, 0, 0

    def look(self):
        self.now += self.step
        self.looks += 1
        if self.looks == self.fault:
            raise KeyError("odd")
        code = 0 if self.now >= self.end else None
        if self.stopped is None:
            return code, code is None or self.now < self.childless
        return code, self.kills <= self.stubborn

    def kill(self):
        self.stopped = self.now if self.stopped is None else self.stopped
        self.kills += 1

    def memory(self):
        return None


class TrialRunTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.at = Path(folder.name)
        self.fake = self.at / "fake.py"
        self.fake.write_text(FAKE)
        self.record = self.at / "record.sqlite"
        trial_run.create(self.record)
        self.runs = trial_run.Runs(self.record, self.at, RULES)
        self.addCleanup(lambda: self.runs.close())

    def reopen(self, rules=RULES):
        self.runs.close()
        self.runs = trial_run.Runs(self.record, self.at, rules)
        return self.runs

    def faulty(self, code):
        folder = repr(str(Path(trial_run.__file__).parent))
        return mock.patch.object(trial_run, "HOST", [
            trial_run.HOST[0], "-B", "-c", FAULTY.replace("FOLDER", folder) + code + "\nt.host()"])

    def limit_when(self, *names):
        """LIMIT is reached as soon as these files exist, however slow the computer is."""
        return self.faulty(f"""
from types import SimpleNamespace
clock = time.monotonic
t.time = SimpleNamespace(sleep=time.sleep, monotonic=lambda: clock() + {LIMIT} * all(
    os.path.exists(path) for path in {[self.path(name) for name in names]!r}))""")

    def job(self, id, *steps, family="x", limit=2 * LIMIT):
        return dict(id=id, family=family, limit=limit, cmd=[sys.executable, self.fake, json.dumps(steps)])

    def path(self, name):
        return str(self.at / name)

    def output(self, row, end="out"):
        return self.at / f"{row['n']:04}.{end}"

    def beats(self, name):
        """True if the process that writes this file is alive. It must have existed."""
        path = self.at / name
        before = path.stat().st_size
        time.sleep(0.4)
        return path.stat().st_size > before

    def wait_for(self, found):
        until = time.monotonic() + 30
        while not found():
            self.assertLess(time.monotonic(), until)
            time.sleep(0.01)

    def in_background(self, **job):
        """Its thread and the list that gets its row."""
        rows = []
        thread = threading.Thread(target=lambda: rows.append(self.runs.launch(**job)))
        thread.start()
        self.addCleanup(thread.join)
        return thread, rows

    # One job ends alone.

    def test_only_the_late_job_ends_and_its_slot_is_used_again(self):
        # The same command line as the child to stop, but not started by the recorder.
        other = subprocess.Popen([sys.executable, self.fake, "beat", self.path("late")])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        with self.limit_when("late", "up"):
            found = self.runs.run([
                self.job("late", ["nested", [["child", self.path("late")], ["touch", self.path("up")], ["sleep", 60]]],
                         limit=LIMIT),
                self.job("beside", ["child", self.path("beside")], ["wait", self.path("next")], ["say", "answer"]),
                self.job("next", ["child", self.path("next")], ["say", "answer"]),
            ], slots=2)
        self.assertIsNone(other.poll())
        self.assertEqual((found["late"]["state"], found["late"]["code"]), ("timeout", None))
        for name in ("beside", "next"):  # "beside" ends only after the slot of "late" was used again.
            self.assertEqual((found[name]["state"], found[name]["code"]), ("answered", 0))
            self.assertFalse(self.beats(name))
        self.runs.close()
        self.assertEqual(trial_run.unsettled(self.record), [])
        other.kill()
        other.wait()
        self.assertFalse(self.beats("late"))

    def test_child_left_by_the_cli_is_stopped(self):
        found = self.runs.launch(**self.job("a", ["child", self.path("a")], ["exit", 0]))
        self.assertEqual((found["state"], found["code"]), ("unknown", 0))
        self.assertFalse(self.beats("a"))

    def test_answer_is_kept_when_children_stay(self):
        self.reopen(dict(x=[("answer", "out", '"answer"', {0})], y=RULES["y"]))
        found = self.runs.launch(**self.job("a", ["child", self.path("a")], ["say", "answer"]))
        self.assertEqual((found["state"], found["code"]), ("answered", 0))
        self.assertFalse(self.beats("a"))
        # The case of trial 09: the CLI has answered but waits for its children until the limit.
        with self.limit_when("said"):
            late = self.runs.launch(**self.job("c", ["child", self.path("c")], ["say", "answer"],
                                               ["touch", self.path("said")], ["sleep", 60], limit=LIMIT, family="y"))
        self.assertEqual((late["state"], late["evidence"], late["code"]), ("timeout", "answer", None))
        self.assertFalse(self.beats("c"))
        self.assertIn("answer", self.output(late).read_text())

    def test_limit_right_after_the_start_is_a_timeout(self):
        for id in "abc":
            found = self.runs.launch(**self.job(id, ["sleep", 1], limit=0.001))
            self.assertEqual((found["state"], found["error"]), ("timeout", None))

    def test_what_cannot_be_stopped_stays_unsettled_and_the_others_go_on(self):
        for fault in ("return None, True", "raise OSError", "raise MemoryError"):
            with self.subTest(fault), self.faulty(f"""
t.STOP = 0.3
def change(tree, found):
    if tree.stopping and tree.full:
        {fault}
    return found"""):
                found = self.runs.run([self.job(fault, ["sleep", 60], ["say", "quota"], limit=0.2),
                                       self.job(fault + "b", ["say", "answer"])], slots=1)
                self.assertEqual([row["state"] for row in found.values()], ["unsettled", "answered"])
        self.runs.close()
        self.assertEqual(len(trial_run.unsettled(self.record)), 3)

    def test_end_that_was_not_seen_is_no_answer(self):
        with self.faulty(f"""
lost = []
def change(tree, found):
    if not lost and os.path.exists({self.path("said")!r}):
        lost.append(1)
        raise KeyError
    return found"""):
            for id, steps in dict(a=[["say", "answer"]], b=[["say", "quota"]]).items():
                (self.at / "said").unlink(missing_ok=True)
                with self.subTest(id):
                    found = self.runs.launch(**self.job(id, *steps, ["touch", self.path("said")], ["sleep", 60]))
                    self.assertEqual([found[name] for name in ("state", "evidence", "error", "code")],
                                     ["unknown", None, "KeyError", None])

    # Nothing that takes long for one job changes another one.

    def delayed(self, slow):
        """Beside the slow job: one that reaches its limit, one that ends, and one that waits for a slot."""
        late, good, next = (f"{slow['id']}, {name}" for name in ("late", "good", "next"))
        beat = self.path(late)
        found = self.runs.run([self.job(late, ["child", beat], ["sleep", 60], limit=1.5, family="y"),
                               self.job(good, ["sleep", 0.2], ["say", "answer"], limit=3, family="y"), slow,
                               self.job(next, ["say", "answer"], limit=3, family="y")], 3)
        self.assertEqual([found[id]["state"] for id in (late, good, next)], ["timeout", "answered", "answered"])
        self.assertLess(found[late]["ended"] - found[late]["began"], 2)
        self.assertLess(found[good]["ended"] - found[good]["began"], 2)
        # When its last process wrote for the last time, on the clock of the limit.
        end = os.stat(beat).st_mtime - time.time() + time.monotonic()
        self.assertLess(end - found[late]["ended"], 1)
        self.assertFalse(self.beats(beat))
        return found[slow["id"]]

    def test_slow_recorder_changes_no_other_job(self):
        start, write, steps = subprocess.Popen, trial_run.Runs._write, []
        def step(name, id):
            steps.append(id)
            if name == id:
                time.sleep(4)
        def slow_write(runs, sql, *values):
            if sql.startswith("INSERT"):
                step("booking", values[0])
            if sql.startswith("UPDATE"):
                step("result", next(row["id"] for row in runs.rows.values() if row["n"] == values[-1]))
            return write(runs, sql, *values)
        def slow_start(cmd, **options):
            if cmd[0] == trial_run.HOST[0] and steps:
                step("start", steps[-1])
            return start(cmd, **options)
        for name in ("booking", "start", "result"):
            with self.subTest(name), mock.patch.object(trial_run.Runs, "_write", slow_write), \
                    mock.patch.object(subprocess, "Popen", slow_start):
                self.assertEqual(self.delayed(self.job(name, ["say", "answer"], limit=30))["state"], "answered")

    def test_slow_judging_changes_no_other_job(self):
        """A long output and many rules, without any fault."""
        self.reopen(RULES | {"slow": [("quota", "out", f"no {i}", None) for i in range(200)]})
        slow = dict(id="slow", family="slow", limit=30, cmd=[sys.executable, "-c", "print('x' * 2**25)"])
        self.assertEqual(self.delayed(slow)["state"], "unknown")

    def test_slow_stop_changes_no_other_job(self):
        with self.faulty("""
def change(tree, found):
    if tree.stopping and tree.full:
        time.sleep(4)
    return found"""):
            slow = self.delayed(self.job("slow", ["say", "quota"], ["sleep", 60], limit=0.2))
        self.assertEqual(slow["state"], "quota")

    def test_host_that_does_not_answer_is_given_up_alone(self):
        start, used = subprocess.Popen, []
        def first_hangs(cmd, **options):  # It does not even read its order, which is longer than a pipe holds.
            used.append(start([cmd[0], "-c", "import time; time.sleep(60)"] if not used else cmd, **options))
            return used[-1]
        with mock.patch.object(subprocess, "Popen", first_hangs), \
                mock.patch.multiple(trial_run, GRACE=0.1, STOP=0.1, MARGIN=2):
            hangs = self.job("hangs", ["say", "quota"], limit=0.5) | dict(env=os.environ | {"LONG": "x" * 200_000})
            found = self.runs.run([hangs, *(self.job(id, ["say", "answer"]) for id in "abc")], 2)
        self.assertEqual([row["state"] for row in found.values()], ["unsettled", *["answered"] * 3])
        self.assertIsNotNone(used[0].wait(10))
        self.runs.close()
        self.assertEqual(trial_run.unsettled(self.record), ["hangs"])

    def test_missing_or_damaged_result_is_unsettled(self):
        for name, damage in {"gone": "os.unlink(path)", "empty": "open(path, 'wb')",
                             "cut": "open(path, 'wb').write(old[:-9])",
                             "changed": "open(path, 'wb').write(old.replace(b'answer', b'quota!'))",
                             "plain": '''open(path, "w").write('{"state": "quota"}')'''}.items():
            with self.subTest(name), self.faulty(f"""
replace = os.replace
def damage(draft, path):
    replace(draft, path)
    with open(path, 'rb') as file: old = file.read()
    {damage}
t.os.replace = damage"""):
                found = self.runs.launch(**self.job(name, ["say", "answer"]))
                self.assertEqual((found["state"], found["evidence"]), ("unsettled", None))
        self.assertEqual(self.runs.launch(**self.job("next", ["say", "answer"]))["state"], "answered")

    # A used-up quota and other ends.

    def test_quota_holds_only_new_starts_of_its_family(self):
        found = self.runs.run([
            self.job("running", ["child", self.path("running")], ["wait", self.path("other")], ["say", "answer"]),
            self.job("full", ["wait", self.path("running")], ["say", "quota"], ["exit", 1]),
            self.job("same"),
            self.job("other", ["child", self.path("other")], ["say", "answer"], family="y"),
        ], slots=2)
        self.assertEqual({id: row["state"] for id, row in found.items()},
                         dict(running="answered", full="quota", same="held", other="answered"))
        self.assertEqual(self.runs.launch(**self.job("later", ["say", "answer"], family="y"))["state"], "answered")
        self.assertEqual(self.reopen().launch(**self.job("same"))["state"], "held")  # Also after a restart.

    def test_quota_seen_at_the_limit_is_not_a_timeout(self):
        with self.limit_when("said"):
            found = self.runs.launch(**self.job("a", ["say", "quota"], ["touch", self.path("said")], ["sleep", 60],
                                                limit=LIMIT))
        self.assertEqual((found["state"], found["code"]), ("quota", None))

    def test_timeout_does_not_hold_its_family(self):
        self.assertEqual(self.runs.launch(**self.job("a", ["sleep", 60], limit=1))["state"], "timeout")
        self.assertEqual(self.runs.launch(**self.job("b", ["say", "answer"]))["state"], "answered")

    def test_family_waits_until_an_end_that_was_seen_is_judged(self):
        """Its CLI has said "quota" and ended, and its child still has its moment. Other families do not wait."""
        full, rows = self.in_background(**self.job("full", ["child", self.path("child")], ["say", "quota"]))
        self.wait_for(lambda: list(self.at.glob("*.tmp")))
        found = self.runs.run([self.job("same", ["say", "answer"]), self.job("other", ["say", "answer"], family="y")], 1)
        full.join()
        self.assertEqual([row["state"] for row in (*rows, *found.values())], ["quota", "held", "answered"])
        self.assertLess(found["other"]["began"], rows[0]["ended"] + 2)

    def test_all_results_are_taken_before_the_next_start(self):
        """While one start takes long, another CLI of the family of the next job uses up the quota."""
        start = subprocess.Popen
        def slow(*values, **options):
            found = start(*values, **options)
            if len(self.runs.rows) == 2:
                self.wait_for(lambda: list(self.at.glob("0001.*.json")))
            return found
        with mock.patch.object(subprocess, "Popen", slow):
            found = self.runs.run([self.job("full", ["say", "quota"]), self.job("other", ["say", "answer"], family="y"),
                                   self.job("same", ["say", "answer"])], 3)
        self.assertEqual([row["state"] for row in found.values()], ["quota", "answered", "held"])

    def test_end_that_is_seen_during_a_booking_holds_its_family(self):
        write = trial_run.Runs._write
        def slow(runs, sql, *values):
            if sql.startswith("INSERT") and values[0] == "same":
                self.wait_for(lambda: list(self.at.glob("0001.*.json")))
            return write(runs, sql, *values)
        with mock.patch.object(trial_run.Runs, "_write", slow):
            found = self.runs.run([self.job("full", ["say", "quota"]), self.job("same", ["say", "answer"]),
                                   self.job("other", ["say", "answer"], family="y")], 2)
        self.assertEqual([row["state"] for row in found.values()], ["quota", "held", "answered"])
        self.assertEqual([found[id]["n"] for id in found], [1, None, 2])  # The booking was taken back.

    def test_unconfirmed_output_is_no_evidence_of_a_used_up_quota(self):
        with self.faulty("t.STOP = 0.3\nchange = lambda tree, found: (0, True) if tree.stopping else found"):
            found = self.runs.launch(**self.job("a", ["child", self.path("a")], ["say", "quota"]))
        self.assertEqual((found["state"], found["evidence"]), ("unsettled", None))
        for id in "bc":
            self.assertEqual(self.runs.launch(**self.job(id, ["say", "answer"]))["state"], "answered")
            self.reopen()

    def test_unclear_ends_are_unknown(self):
        self.reopen(dict(x=[("answer", "out", '"answer"', {0})]))
        for id, steps in dict(failed=[["exit", 1]], silent=[], contrary=[["say", "answer"], ["exit", 1]]).items():
            self.assertEqual(self.runs.launch(**self.job(id, *steps))["state"], "unknown")
        found = self.runs.launch(id="none", family="x", cmd=[self.at / "absent"], limit=5)
        self.assertEqual((found["state"], found["error"]), ("not_started", "FileNotFoundError"))

    # The record.

    def test_record_shows_what_was_open_when_the_recorder_died(self):
        self.runs.close()
        jobs = [self.job("done", ["say", "answer"]), self.job("open", ["child", self.path("open")], ["sleep", 60]),
                self.job("new", ["say", "answer"])]
        for job in jobs:
            job["cmd"] = [str(c) for c in job["cmd"]]
        code = ("import json, sys; sys.path.insert(0, sys.argv[1]); import trial_run, test_trial_run as t\n"
                "trial_run.Runs(sys.argv[2], sys.argv[3], t.RULES).run(json.loads(sys.argv[4]), 1)")
        recorder = subprocess.Popen([sys.executable, "-B", "-c", code, str(Path(trial_run.__file__).parent),
                                     self.record, self.at, json.dumps(jobs)])
        self.addCleanup(recorder.wait)
        self.addCleanup(recorder.kill)
        until = time.monotonic() + 30
        while not (self.at / "open").exists() and time.monotonic() < until:
            time.sleep(0.02)
        recorder.kill()
        recorder.wait()
        time.sleep(1)  # Its processes end without it.
        self.assertFalse(self.beats("open"))
        listed = subprocess.run([sys.executable, "-B", trial_run.__file__, self.record], capture_output=True, check=True)
        self.assertEqual(json.loads(listed.stdout), ["open"])
        size = (self.at / "open").stat().st_size
        found = self.reopen().run(jobs, slots=3)
        self.runs.close()
        self.assertEqual({id: row["state"] for id, row in found.items()}, dict(done="answered", open="unsettled", new="answered"))
        self.assertEqual([found[id]["n"] for id in ("done", "open", "new")], [1, 2, 3])
        self.assertEqual((self.at / "open").stat().st_size, size)
        self.assertEqual(trial_run.unsettled(self.record), ["open"])

    def test_damaged_record_starts_nothing(self):
        self.runs.close()
        with closing(sqlite3.connect(self.record)) as db, db:
            db.executemany("INSERT INTO runs(id, family, started, state) VALUES(?,'x',0,'answered')",
                           [(f"{i:03}" + "-" * 40,) for i in range(300)])
        good = self.record.read_bytes()
        page = int.from_bytes(good[16:18], "big")
        self.assertGreater(len(good), 8 * page)
        cases = {"empty": b"", "noise": b"x" * len(good)}
        for at in range(page, len(good), page):
            cases |= {f"cut at {at}": good[:at], f"cut after {at}": good[:at + 32],
                      f"zeros at {at}": good[:at] + bytes(page) + good[at + page:]}
        statements = {"last row": "DELETE FROM runs WHERE n=300", "a row": "DELETE FROM runs WHERE n=7",
                      "all rows": "DELETE FROM runs", "no table": "DROP TABLE runs",
                      "other table": "ALTER TABLE runs ADD COLUMN more", "state": "PRAGMA ignore_check_constraints=1;"
                      "UPDATE runs SET state='ok' WHERE n=7"}
        for name, change in {**cases, **statements, "gone": None}.items():
            with self.subTest(name):
                self.record.write_bytes(good if isinstance(change, str) else change or b"")
                if isinstance(change, str):
                    db = sqlite3.connect(self.record)
                    db.executescript(change)
                    db.close()
                if change is None:
                    self.record.unlink()
                for use in (lambda: trial_run.Runs(self.record, self.at, RULES), lambda: trial_run.unsettled(self.record)):
                    with self.assertRaises((sqlite3.Error, OSError)):
                        use()
        self.record.write_bytes(good)
        with self.assertRaises(FileExistsError):
            trial_run.create(self.record)
        self.assertEqual(self.reopen().launch(**self.job("000" + "-" * 40))["state"], "answered")

    def test_record_changed_during_a_run(self):
        first, rows = self.in_background(**self.job("first", ["wait", self.path("go")], ["say", "answer"]))
        self.wait_for(lambda: self.runs.active)
        self.record.write_bytes(b"")
        (self.at / "go").touch()
        first.join()
        self.assertEqual((rows[0]["state"], rows[0]["evidence"]), ("unsettled", "answer"))
        found = self.runs.launch(**self.job("next", ["say", "answer"]))
        self.assertEqual((found["state"], found["error"]), ("held", "record: the record was replaced"))

    def test_known_id_is_not_started_again_whatever_the_record_says_now(self):
        empty = self.at / "empty"
        trial_run.create(empty)
        job = self.job("a", ["child", self.path("a")], ["say", "answer"])
        first = self.runs.launch(**job)
        self.reopen()
        self.assertEqual(self.runs.launch(**job), first)
        size = (self.at / "a").stat().st_size
        self.record.write_bytes(empty.read_bytes())
        self.assertEqual(self.runs.launch(**job), first)
        self.assertEqual((self.at / "a").stat().st_size, size)

    def test_record_belongs_to_one_recorder(self):
        """So no one else can make it wait for the record, while limits pass."""
        for id in "ab":  # Before and after the first write.
            with closing(sqlite3.connect(self.record, timeout=0)) as db, self.assertRaises(sqlite3.OperationalError):
                db.execute("SELECT count(*) FROM runs").fetchall()
            for use in (lambda: trial_run.Runs(self.record, self.at, RULES), lambda: trial_run.unsettled(self.record)):
                with self.assertRaises(sqlite3.OperationalError):
                    use()
            self.runs.launch(**self.job(id, ["say", "answer"]))

    def test_same_id_while_it_runs_gets_the_only_result(self):
        first, rows = self.in_background(**self.job("a", ["child", self.path("a")], ["wait", self.path("go")], ["say", "answer"]))
        self.wait_for((self.at / "a").exists)
        second, more = self.in_background(**self.job("a", ["say", "answer"]))
        second.join(0.5)
        self.assertEqual((more, rows), ([], []))
        (self.at / "go").touch()
        first.join()
        second.join()
        self.assertEqual((rows[0]["state"], more), ("answered", rows))
        self.assertEqual(len(list(self.at.glob("*.out"))), 1)

    def test_close_ends_what_runs(self):
        caught = []
        def launch():
            with self.assertRaises(RuntimeError) as found:
                self.runs.launch(**self.job("a", ["child", self.path("a")], ["sleep", 60]))
            caught.append(found.exception)
        thread = threading.Thread(target=launch)
        thread.start()
        self.wait_for((self.at / "a").exists)
        self.runs.close()
        self.assertFalse(self.beats("a"))
        thread.join()
        self.assertEqual((len(caught), trial_run.unsettled(self.record)), (1, ["a"]))

    # What is given.

    def test_cli_gets_what_a_plain_start_gives_it(self):
        code = ("import json, os, sys; print(json.dumps([sys.argv[1:], os.getcwd(), sorted((__import__('nt') "
                "if os.name == 'nt' else os).environ.items()), sys.stdin.buffer.read().hex()])); "
                "print('\\u3042', file=sys.stderr); sys.exit(3)")
        cmd = [sys.executable, "-c", code, 'a "b" c', "", "x\\\\", '\\\\"', "\u3042 %PATH%", "tab\tend"]
        (self.at / "\u3042 in").write_bytes(bytes(range(256)))
        there = self.at / "\u3042"
        if os.path.relpath(sys.executable, there) == os.path.relpath(sys.executable):
            there /= "deeper"  # So that a relative path tells the two folders apart.
        there.mkdir(parents=True)
        given = dict(cwd=there, env=os.environ | {"T_NEW": "\u3042=;"})
        from_here, from_there = (os.path.relpath(sys.executable, at) for at in (os.getcwd(), given["cwd"]))
        for id, program, options in (("own", cmd[0], {}), ("given", cmd[0], given), ("relative", from_here, {}),
                                     ("relative to here", from_here, given), ("relative to cwd", from_there, given)):
            with self.subTest(id):
                cmd[0], plain = program, None
                with open(self.at / "\u3042 in", "rb") as source:
                    try:
                        plain = subprocess.run(cmd, stdin=source, capture_output=True, **options)
                    except OSError:
                        pass
                row = self.runs.launch(id=id, family="x", cmd=cmd, limit=LIMIT, stdin=self.at / "\u3042 in", **options)
                if plain is None:
                    self.assertEqual(row["state"], "not_started")
                    continue
                self.assertEqual(plain.returncode, 3)
                self.assertEqual((row["code"], self.output(row).read_bytes(), self.output(row, "err").read_bytes()),
                                 (3, plain.stdout, plain.stderr))

    def test_wrong_input_is_refused_before_anything_starts(self):
        """Nothing that could hang or fail later is accepted, such as a function."""
        for change in (dict(family="z"), dict(family=["x"]), dict(id=7), dict(id="\n"), dict(cmd=[]),
                       dict(cmd="a b"), dict(cmd=[1]),
                       dict(more=1), dict(env=7), dict(env={"a": 1}), dict(cwd=1),
                       *(dict(limit=limit) for limit in (
                           0, -1, 0.0, float("nan"), float("inf"), 10**400, True, "1", None))):
            with self.subTest(change), self.assertRaises((ValueError, TypeError, OverflowError)):
                self.runs.run([self.job("good"), self.job("wrong") | change], 1)
        for slots in (0, True, 1.5):
            with self.assertRaises(ValueError):
                self.runs.run([self.job("good")], slots)
        with self.assertRaises(ValueError):
            self.runs.run([self.job("good"), self.job("good")], 1)
        self.assertEqual(self.runs.rows, {})
        self.runs.close()
        right = ("answer", "out", "x", {0})
        wrong = [lambda code, out, err: "answer", [right], {"x": [lambda: 1]}, {"x": right}, {"x": [right[:3]]}]
        for place, values in enumerate((("done", None), ("in", 1), ("", b"x", None), (0, {"0"}, set(), {True}, "0"))):
            wrong += [{"x": [(*right[:place], value, *right[place + 1:])]} for value in values]
        for rules in wrong:
            with self.subTest(repr(rules)), self.assertRaises((ValueError, TypeError, AttributeError)):
                trial_run.Runs(self.record, self.at, rules).close()
        with self.assertRaises(OSError):
            trial_run.Runs(self.record, self.at / "absent", RULES).close()
        self.reopen()  # No refusal has kept the record.

    def test_later_changes_of_the_input_have_no_effect(self):
        codes, env = {7}, os.environ | {"T_NEW": "old"}
        self.reopen(dict(x=[("quota", "out", "DONE", codes), ("answer", "out", "DONE old old", {0})]))
        codes.add(0)
        second = dict(id="b", family="x", limit=60, env=env, cmd=[
            sys.executable, "-c", "import os, sys; print('DONE', os.environ['T_NEW'], sys.argv[1])", "old"])
        start = subprocess.Popen
        def change(*values, **options):  # The first one starts, and the second one waits.
            second["cmd"][-1] = env["T_NEW"] = "new"
            second["limit"] = 0.001
            return start(*values, **options)
        with mock.patch.object(subprocess, "Popen", change):
            found = self.runs.run([self.job("a"), second], 1)
        self.assertEqual((found["b"]["state"], found["b"]["evidence"]), ("answered", "answer"))

    # Results.

    def test_every_reply_has_the_same_fields(self):
        done, held = (self.runs.launch(**self.job(id, ["say", "quota"])) for id in "ab")
        self.assertEqual((done["state"], held["state"], held["evidence"]), ("quota", "held", None))
        self.assertEqual(done.keys(), held.keys())

    def test_times_and_memory_are_recorded(self):
        before = time.monotonic()
        found = self.runs.launch(**self.job("a", ["sleep", 0.3], ["say", "answer"]))
        self.assertTrue(before <= found["began"] <= found["ended"] - 0.3 <= time.monotonic())
        self.assertEqual(self.reopen().launch(**self.job("a")), found)
        if sys.platform == "win32":
            self.assertTrue(2**20 < found["memory"] < 2**30)
        else:
            self.assertIsNone(found["memory"])

    def test_nothing_of_a_host_is_left_when_its_result_is_returned(self):
        """Also if its memory could not be read: that changes nothing else."""
        self.runs.launch(**self.job("warm", ["say", "answer"]))
        def handles():
            if sys.platform != "win32":
                return len(os.listdir("/proc/self/fd"))
            count, k = ctypes.c_uint32(), ctypes.WinDLL("kernel32")
            k.GetProcessHandleCount(ctypes.c_void_p(-1), ctypes.byref(count))
            return count.value
        gc.collect()
        before, threads = handles(), threading.active_count()
        with warnings.catch_warnings(record=True) as seen, self.faulty("def fail(tree): raise KeyError\nTree.memory = fail"):
            warnings.simplefilter("always")
            for id in map(str, range(8)):
                found = self.runs.launch(**self.job(id, ["say", "answer"]))
                self.assertEqual([found[name] for name in ("state", "error", "memory")], ["answered", None, None])
                self.output(found).unlink()
            gc.collect()
        self.assertEqual([str(one.message) for one in seen], [])
        self.wait_for(lambda: threading.active_count() <= threads and handles() < before + 4)

    def test_example_in_the_document(self):
        text = (Path(trial_run.__file__).parents[1] / "docs/governance/supervisor-trial.md").read_text(encoding="utf-8")
        code = next(code for code in re.findall(r"```python\n(.*?)```", text, re.S) if "import Runs" in code)
        for name, change, states in (("as it is", ("", ""), ["answered"] * 3),
                                     ("quota", ('say("DONE")', 'say("LIMIT")'), ["quota", "held", "held"])):
            with self.subTest(name), mock.patch.object(tempfile, "mkdtemp", lambda: str(self.at / name)):
                (self.at / name).mkdir()
                space = {}
                exec(code.replace(*change, 1).replace("Executor(3)", "Executor(1)" if change[0] else "Executor(3)"), space)
                self.assertEqual([row["state"] for row in space["found"]], states)

    # The host alone.

    def test_host_starts_nothing_before_its_whole_order_has_come(self):
        order = json.dumps(dict(rules=[], cmd=[sys.executable, str(self.fake), json.dumps([["touch", self.path("up")]])],
                                limit=60, stdin=os.devnull, cwd=None, env=None, ambient=dict(os.environ),
                                out=self.path("o"), err=self.path("e"), result=self.path("r"))).encode() + b"\n"
        for given, started in ((b"", False), (order[:-2], False), (order, True)):
            with subprocess.Popen(trial_run.HOST, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL) as host:
                host.stdin.write(given)
                host.stdin.flush()
                if started:
                    self.wait_for((self.at / "r").exists)
            self.assertEqual([(self.at / name).exists() for name in ("up", "o", "r")], [started] * 3)

    def settled(self, limit, text=b"DONE", **script):
        tree, row = ScriptedTree(**script), dict.fromkeys(trial_run.RESULT) | dict(began=0, state="not_started")
        clock = SimpleNamespace(monotonic=lambda: tree.now, sleep=lambda seconds: setattr(tree, "now", tree.now + seconds))
        job = dict(limit=limit, rules=[("answer", "out", "DONE", None)])
        with mock.patch.object(trial_run, "time", clock):
            trial_run.settle(tree, job, row, dict(out=io.BytesIO(text)), self.at / "draft", threading.Event())
        return row, tree

    def test_only_an_end_seen_before_the_limit_is_in_time(self):
        row, _ = self.settled(0.12, step=0.42, end=0.22)
        self.assertEqual((row["state"], row["evidence"], row["code"]), ("timeout", "answer", 0))
        row, _ = self.settled(0.5, step=0.42, end=0.22)
        self.assertEqual((row["state"], row["code"]), ("answered", 0))

    def test_first_look_does_not_wait(self):
        row, _ = self.settled(0.01, step=0, end=0)
        self.assertEqual((row["state"], row["ended"]), ("answered", 0))

    def test_nothing_is_stopped_before_its_limit(self):
        row, tree = self.settled(1.005, step=0)  # Looks at 1 and 1.02 s.
        self.assertEqual(row["state"], "timeout")
        self.assertTrue(1.005 <= tree.stopped <= 1.025, tree.stopped)

    def test_children_have_a_moment_to_end_by_themselves(self):
        for childless, stop in ((1.1, None), (9, 2.6)):  # The CLI is seen to end at 0.6.
            row, tree = self.settled(100, step=0.18, end=0.5, childless=childless)
            self.assertEqual(row["state"], "answered")
            self.assertEqual(None if tree.stopped is None else round(tree.stopped, 1), stop)

    def test_stop_goes_on_until_nothing_is_left(self):
        row, tree = self.settled(1, stubborn=5)
        self.assertEqual((row["state"], tree.kills), ("timeout", 6))
        row, tree = self.settled(1, stubborn=1e9)
        self.assertEqual((row["state"], row["evidence"]), ("unsettled", None))
        self.assertTrue(trial_run.STOP <= tree.now - tree.stopped <= trial_run.STOP + 0.5)

    def test_fault_after_the_limit_keeps_the_timeout_without_evidence(self):
        row, _ = self.settled(0.5, fault=4)
        self.assertEqual([row[name] for name in ("state", "evidence", "error")], ["timeout", None, "KeyError"])

    def test_cli_and_its_children_end_if_the_host_dies(self):
        started, start = [], subprocess.Popen
        def note(*values, **options):
            started.append(start(*values, **options))
            return started[-1]
        # On Linux the kernel ends the CLI itself, but not its children.
        steps = [["child", self.path("a")], ["sleep", 60]] if sys.platform == "win32" else [["beat", self.path("a")]]
        with mock.patch.object(subprocess, "Popen", note):
            thread, rows = self.in_background(**self.job("a", *steps))
            self.wait_for((self.at / "a").exists)
        started[0].kill()
        thread.join()
        self.assertEqual((rows[0]["state"], rows[0]["evidence"]), ("unsettled", None))
        self.wait_for(lambda: not self.beats("a"))

    if sys.platform == "win32":
        def test_host_that_dies_while_it_starts_a_cli_leaves_no_process(self):
            """Created, and nothing was done with it yet."""
            k = ctypes.WinDLL("kernel32")
            k.OpenProcess.restype = ctypes.c_void_p
            with self.faulty(f"""
job = Tree._job
def die(tree, process):
    if process == -1: return job(tree, process)
    with open({self.path("new")!r}, "w") as file: file.write(str(tree.cli.pid))
    os.rename({self.path("new")!r}, {self.path("pid")!r})
    time.sleep(1)
    os._exit(1)
Tree._job = die"""):
                thread, rows = self.in_background(**self.job("a", ["touch", self.path("up")], ["sleep", 60]))
                self.wait_for((self.at / "pid").exists)
                cli = ctypes.c_void_p(k.OpenProcess(0x100001, False, int((self.at / "pid").read_text())))
                self.assertTrue(cli)
                thread.join()
            left = k.WaitForSingleObject(cli, 5000)
            k.TerminateProcess(cli, 1)
            k.CloseHandle(cli)
            self.assertEqual((left, rows[0]["state"], (self.at / "up").exists()), (0, "unsettled", False))

    @unittest.skipUnless(sys.platform == "linux", "Linux threads")
    def test_process_without_its_main_thread_is_stopped(self):
        for id, last, state in (("a", ["exit", 0], "unknown"), ("b", ["sleep", 60], "timeout")):
            with self.subTest(id), self.limit_when(id, "b up"):
                found = self.runs.launch(**self.job(id, ["leaderless", self.path(id)], ["touch", self.path(id + " up")],
                                                    last, limit=LIMIT))
                self.assertEqual(found["state"], state)
                self.assertFalse(self.beats(id))


if __name__ == "__main__":
    unittest.main()
