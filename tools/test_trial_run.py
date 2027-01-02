"""Real processes of a fake CLI. No AI, network or quota is used."""
from contextlib import closing
import ctypes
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
    if step == "exit": sys.exit(value)
'''
LIMIT = 1000  # Seconds on the clock of limit_when(), not of the test.


RULES = dict.fromkeys("xy", [("quota", "out", '"quota"', None), ("answer", "out", '"answer"', None)])


class ScriptedTree:
    """No process and no real time: each look takes `step` s. The CLI ends at `end`."""
    now, step, end, childless, stopped, memory = 0, 0.199, 1e9, 0, None, lambda self: None

    def __init__(self, cmd, files, **options):
        type(self).now, type(self).stopped = 0, None
        Path(files[1]).write_bytes(b'{"type": "answer"}')

    def look(self, stop):
        if stop and self.stopped is None:
            type(self).stopped = self.now
        type(self).now += self.step
        return (0 if self.now >= self.end else None), int(self.now < self.childless), 0

    def close(self):
        pass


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

    def reopen(self, rules=RULES, **options):
        self.runs.close()
        self.runs = trial_run.Runs(self.record, self.at, rules, **options)
        return self.runs

    def watch(self, change):
        """change(tree, found) may replace what a look has found. tree.full: its CLI says "quota"."""
        start, look = trial_run.Tree.__init__, trial_run.Tree.look
        def init(tree, cmd, *values, **options):
            start(tree, cmd, *values, **options)
            tree.full = '"quota"' in cmd[-1]
        return mock.patch.multiple(trial_run.Tree, __init__=init, look=lambda tree, *stop: change(
            tree, look(tree, *stop), *stop))

    def job(self, id, *steps, family="x", limit=2 * LIMIT):
        return dict(id=id, family=family, limit=limit, cmd=[sys.executable, self.fake, json.dumps(steps)])

    def beats(self, name):
        """True if the process that writes this file is alive. It must have existed."""
        path = self.at / name
        before = path.stat().st_size
        time.sleep(0.4)
        return path.stat().st_size > before

    def path(self, name):
        return str(self.at / name)

    def limit_when(self, *names):
        """LIMIT is reached as soon as these files exist, however slow the computer is."""
        clock = SimpleNamespace(sleep=time.sleep, time=time.time, monotonic=lambda: time.monotonic() + LIMIT * all(
            (self.at / name).exists() for name in names))
        return mock.patch.object(trial_run, "time", clock)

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
        late = found["late"]
        self.assertEqual((late["state"], late["late"], late["rest"], late["code"]), ("timeout", 1, 0, None))
        self.assertGreaterEqual(late["left"], 2)
        for name in ("beside", "next"):  # "beside" ends only after the slot of "late" was used again.
            self.assertEqual((found[name]["state"], found[name]["code"], found[name]["late"]), ("answered", 0, 0))
            self.assertFalse(self.beats(name))
        self.runs.close()
        self.assertEqual(trial_run.unsettled(self.record), [])
        other.kill()
        other.wait()
        self.assertFalse(self.beats("late"))

    def test_child_left_by_the_cli_is_stopped(self):
        found = self.runs.launch(**self.job("a", ["child", self.path("a")], ["exit", 0]))
        self.assertEqual((found["state"], found["code"], found["rest"]), ("unknown", 0, 0))
        self.assertGreaterEqual(found["left"], 1)  # Windows adds the console hosts.
        self.assertFalse(self.beats("a"))

    def test_answer_is_kept_when_children_stay(self):
        found = self.runs.launch(**self.job("a", ["child", self.path("a")], ["say", "answer"]))
        self.assertEqual((found["state"], found["rest"]), ("answered", 0))
        self.assertGreaterEqual(found["left"], 1)
        self.assertFalse(self.beats("a"))
        with mock.patch.object(trial_run, "GRACE", 60):  # It ends with the last process.
            clean = self.runs.launch(**self.job("b", ["say", "answer"]))
        self.assertEqual((clean["state"], clean["left"], clean["rest"]), ("answered", 0, 0))
        # The case of trial 09: the CLI has answered but waits for its children until the limit.
        with self.limit_when("said"):
            late = self.runs.launch(**self.job("c", ["child", self.path("c")], ["say", "answer"],
                                               ["touch", self.path("said")], ["sleep", 60], limit=LIMIT))
        self.assertEqual((late["state"], late["evidence"], late["rest"]), ("timeout", "answer", 0))
        self.assertGreaterEqual(late["left"], 1)
        self.assertIn("answer", (self.at / f"{late['n']:04}.out").read_text())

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
        self.reopen(release=["y"])
        self.assertEqual(self.runs.launch(**self.job("same"))["state"], "held")
        self.reopen(release=["x"])
        self.assertEqual(self.runs.launch(**self.job("same", ["say", "answer"]))["state"], "answered")
        self.assertEqual(self.reopen().launch(**self.job("again", ["say", "quota"]))["state"], "quota")
        self.assertEqual(self.runs.launch(**self.job("last"))["state"], "held")  # The release was for what was before.
        full = self.runs.launch(**self.job("full"))
        self.assertEqual((full["state"], type(full["released"])), ("quota", float))

    def test_quota_seen_at_the_limit_is_not_a_timeout(self):
        with self.limit_when("said"):
            found = self.runs.launch(**self.job("a", ["say", "quota"], ["touch", self.path("said")], ["sleep", 60],
                                                limit=LIMIT))
        self.assertEqual((found["state"], found["late"]), ("quota", 1))

    def test_timeout_does_not_hold_its_family(self):
        self.assertEqual(self.runs.launch(**self.job("a", ["sleep", 60], limit=1))["state"], "timeout")
        self.assertEqual(self.runs.launch(**self.job("b", ["say", "answer"]))["state"], "answered")

    def test_unclear_ends_are_unknown(self):
        self.reopen(dict(x=[("answer", "out", '"answer"', {0})]))
        for id, steps in dict(failed=[["exit", 1]], silent=[], contrary=[["say", "answer"], ["exit", 1]]).items():
            self.assertEqual(self.runs.launch(**self.job(id, *steps))["state"], "unknown")
        for job in (dict(id="wrong", family="x", cmd=["a"]), dict(self.job("wrong"), more=1), self.job("wrong", family="z"),
                    self.job("wrong", limit=float("nan")), self.job(7)):
            with self.assertRaises(ValueError):
                self.runs.launch(**job)
        self.assertEqual(self.runs.launch(id="none", family="x", cmd=[self.at / "absent"], limit=5)["state"], "not_started")

    def test_what_cannot_be_stopped_stays_unsettled_and_the_others_go_on(self):
        for answer in (dict(return_value=(None, 0, 1)), dict(side_effect=trial_run.Lost), dict(side_effect=MemoryError)):
            with self.subTest(**answer):
                id, fail = str(answer), mock.Mock(**answer)
                with self.watch(lambda tree, found, stop: fail() if stop and tree.full else found), \
                        mock.patch.object(trial_run, "STOP", 0.3):
                    found = self.runs.run([self.job(id, ["sleep", 60], ["say", "quota"], limit=0.2),
                                           self.job(id + "b", ["say", "answer"])], slots=1)
                self.assertEqual((found[id]["state"], found[id + "b"]["state"]), ("unsettled", "answered"))
        self.runs.close()
        self.assertEqual(len(trial_run.unsettled(self.record)), 3)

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
        self.assertEqual({id: row["state"] for id, row in found.items()}, dict(done="answered", open=None, new="answered"))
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
        def damage(tree, found, stop):
            if stop:
                self.record.write_bytes(b"")
            return found
        with self.watch(damage):
            found = self.runs.run([self.job("first", ["say", "answer"]), self.job("next", ["say", "answer"])], 1)
        self.assertEqual((found["first"]["state"], found["first"]["evidence"]), ("unsettled", "answer"))
        self.assertEqual((found["next"]["state"], found["next"]["error"]), ("held", "record: the record was replaced"))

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

    def test_one_that_does_not_end_delays_no_other_limit(self):
        def stuck(tree, found, stop):
            return (None, 0, 1) if stop and tree.full else found
        with self.watch(stuck), mock.patch.object(trial_run, "STOP", 4):
            found = self.runs.run([self.job("stuck", ["sleep", 60], ["say", "quota"], limit=0.3),
                                   self.job("late", ["sleep", 60], limit=1.5, family="y")], slots=2)
        self.assertEqual((found["stuck"]["state"], found["late"]["state"]), ("unsettled", "timeout"))
        self.assertLess(found["late"]["ended"] - found["late"]["began"], 3)

    def test_end_that_was_not_seen_is_no_answer(self):
        lost = []
        def once(tree, found, *stop):
            if not lost and (self.at / "said").exists():
                lost.append(1)
                raise trial_run.Lost
            return found
        for id, steps in dict(a=[["say", "answer"]], b=[["say", "quota"]]).items():
            lost.clear()
            (self.at / "said").unlink(missing_ok=True)
            with self.subTest(id), self.watch(once):
                found = self.runs.launch(**self.job(id, *steps, ["touch", self.path("said")], ["sleep", 60]))
                self.assertEqual((found["state"], found["evidence"], found["error"]), ("unknown", None, "Lost"))

    def test_family_waits_until_an_end_is_recorded_and_the_others_do_not(self):
        looks = []
        def slow(tree, found, stop):
            if stop and tree.full and not (self.at / "other").exists() and len(looks) < 1000:
                looks.append((self.at / "ended").touch())
                return 1, 0, 1  # Stopping takes until "other" runs.
            return found
        with self.watch(slow):
            found = self.runs.run([self.job("full", ["say", "quota"], ["exit", 1]),
                                   self.job("before", ["wait", self.path("ended")], ["say", "answer"], family="y"),
                                   self.job("same", ["say", "answer"]),
                                   self.job("other", ["touch", self.path("other")], ["say", "answer"], family="y")], 2)
        self.assertEqual({id: row["state"] for id, row in found.items()},
                         dict(full="quota", before="answered", same="held", other="answered"))
        self.assertLess(len(looks), 1000)

    def test_start_is_not_booked_after_the_end_of_another_was_seen(self):
        seen, asked = threading.Event(), threading.Event()
        def slow(tree, found, stop):
            if tree.full and found[0] is not None:
                seen.set()
                return found if asked.is_set() else (found[0], 0, 1)
            return found
        with self.watch(slow):
            full = threading.Thread(target=self.runs.launch, kwargs=self.job("full", ["say", "quota"]))
            full.start()
            self.assertTrue(seen.wait(20))
            threading.Timer(0.3, asked.set).start()
            same = self.runs.launch(**self.job("same", ["say", "answer"]))
            full.join()
        self.assertEqual((same["state"], same["error"]), ("held", "quota"))

    def test_unconfirmed_output_is_no_evidence_of_a_used_up_quota(self):
        with self.watch(lambda tree, found, stop: (0, 0, 1) if stop else found), mock.patch.object(trial_run, "STOP", 0.3):
            found = self.runs.launch(**self.job("a", ["say", "quota"]))
        self.assertEqual((found["state"], found["evidence"], found["rest"]), ("unsettled", None, 1))
        for id in "bc":
            self.assertEqual(self.runs.launch(**self.job(id, ["say", "answer"]))["state"], "answered")
            self.reopen()

    def test_cli_gets_what_a_plain_start_gives_it(self):
        code = ("import json, os, sys; print(json.dumps([sys.argv[1:], os.getcwd(), sorted(os.environ.items()), "
                "sys.stdin.buffer.read().hex()])); print('\\u3042', file=sys.stderr); sys.exit(3)")
        cmd = [sys.executable, "-c", code, 'a "b" c', "", "x\\\\", '\\\\"', "\u3042 %PATH%", "tab\tend"]
        (self.at / "\u3042 in").write_bytes(bytes(range(256)))
        (self.at / "\u3042").mkdir()
        for id, options in dict(own={}, given=dict(cwd=self.at / "\u3042", env=os.environ | {"T_NEW": "\u3042=;"})).items():
            with self.subTest(id):
                with open(self.at / "\u3042 in", "rb") as source:
                    plain = subprocess.run(cmd, stdin=source, capture_output=True, **options)
                row = self.runs.launch(id=id, family="x", cmd=cmd, limit=LIMIT, stdin=self.at / "\u3042 in", **options)
                got = [(self.at / f"{row['n']:04}.{end}").read_bytes() for end in ("out", "err")]
                self.assertEqual((row["code"], *got), (plain.returncode, plain.stdout, plain.stderr))
                self.assertEqual(plain.returncode, 3)

    def test_every_reply_has_the_same_fields(self):
        done, held = (self.runs.launch(**self.job(id, ["say", "quota"])) for id in "ab")
        self.assertEqual((done["state"], held["state"], held["evidence"]), ("quota", "held", None))
        self.assertEqual(done.keys(), held.keys())

    def test_wrong_rules_are_refused_before_anything_starts(self):
        """Nothing that could hang or fail later is accepted, such as a function."""
        self.runs.close()
        right = ("answer", "out", "x", {0})
        wrong = [lambda code, out, err: "answer", [right], {"x": [lambda: 1]}, {"x": right}, {"x": [right[:3]]}]
        for place, values in enumerate((("done", None), ("in", 1), ("", b"x", None), (0, {"0"}, set(), {True}, "0"))):
            wrong += [{"x": [(*right[:place], value, *right[place + 1:])]} for value in values]
        for rules in wrong:
            with self.subTest(repr(rules)), self.assertRaises(ValueError):
                trial_run.Runs(self.record, self.at, rules).close()

    def test_unexpected_failure_closes_only_its_job(self):
        before = threading.active_count()
        with mock.patch.object(trial_run.Tree, "memory", side_effect=[KeyError("odd"), None], create=True):
            found = self.runs.run([self.job(id, ["say", "answer"]) for id in "ab"], 1)
        self.assertEqual([(row["state"], row["error"]) for row in found.values()], [("unknown", "KeyError"), ("answered", None)])
        self.assertLessEqual(threading.active_count(), before)  # However many jobs there were.

    def test_times_and_memory_are_recorded(self):
        before = time.monotonic()
        found = self.runs.launch(**self.job("a", ["sleep", 0.3], ["say", "answer"]))
        self.assertTrue(before <= found["began"] <= found["ended"] - 0.3 <= time.monotonic())
        self.assertEqual(self.reopen().launch(**self.job("a")), found)
        if sys.platform == "win32":
            self.assertTrue(2**20 < found["memory"] < 2**30)
        else:
            self.assertIsNone(found["memory"])

    def test_example_in_the_document(self):
        text = (Path(trial_run.__file__).parents[1] / "docs/governance/supervisor-trial.md").read_text(encoding="utf-8")
        code = next(code for code in re.findall(r"```python\n(.*?)```", text, re.S) if "import Runs" in code)
        for name, change, states in (("as it is", ("", ""), ["answered"] * 3),
                                     ("quota", ('say("DONE")', 'say("LIMIT")'), ["quota", "held", "held"])):
            with self.subTest(name), mock.patch.dict(os.environ), \
                    mock.patch.object(tempfile, "mkdtemp", lambda: str(self.at / name)):
                (self.at / name).mkdir()
                space = {}
                exec(code.replace(*change, 1).replace("Executor(3)", "Executor(1)" if change[0] else "Executor(3)"), space)
                self.assertEqual([row["state"] for row in space["found"]], states)

    def test_nothing_starts_if_the_recorder_dies_before_it_says_so(self):
        self.runs.close()
        code = ("import json, os, sys; sys.path.insert(0, sys.argv[1]); import trial_run, test_trial_run as t\n"
                "trial_run.os.set_blocking = lambda *values: os._exit(7)\n"
                "trial_run.Runs(sys.argv[2], sys.argv[3], t.RULES).launch(**json.loads(sys.argv[4]))")
        job = self.job("a", ["touch", self.path("started")])
        job["cmd"] = [str(c) for c in job["cmd"]]
        died = subprocess.run([sys.executable, "-B", "-c", code, str(Path(trial_run.__file__).parent), self.record, self.at,
                               json.dumps(job)])
        time.sleep(1)
        self.assertEqual((died.returncode, (self.at / "started").exists()), (7, False))
        self.assertEqual(trial_run.unsettled(self.record), ["a"])

    if sys.platform == "win32":
        def test_no_other_process_can_inherit_the_files_of_a_cli(self):
            """Looked at while a process is being created: another thread could start one at that moment."""
            k, listed = ctypes.WinDLL("kernel32"), subprocess.list2cmdline
            def files():
                flags = ctypes.c_uint32()
                return {h for h in range(4, 8192, 4) if k.GetHandleInformation(ctypes.c_void_p(h), ctypes.byref(flags))
                        and flags.value & 1 and k.GetFileType(ctypes.c_void_p(h)) == 1}
            before, seen = files(), []
            with mock.patch.object(subprocess, "list2cmdline", lambda cmd: (seen.append(files() - before), listed(cmd))[1]):
                self.runs.launch(**self.job("a", ["say", "answer"]))
            self.assertEqual(seen, [set()])

        def test_recorder_that_dies_while_it_starts_a_cli_leaves_no_process(self):
            self.runs.close()
            code = """if True:
                import ctypes, json, os, sys
                sys.path.insert(0, sys.argv[1])
                import trial_run, test_trial_run as t
                load = ctypes.WinDLL
                class Library:
                    def __init__(self, *names, **options): self.__dict__["real"] = load(*names, **options)
                    def __getattr__(self, name):
                        real = getattr(self.real, name)
                        def die(*values):  # Created, and nothing was done with it yet.
                            handle = values[1]
                            if name == "CreateProcessW":
                                real(*values)
                                handle = ctypes.c_void_p(values[-1][0])
                            print(load("kernel32").GetProcessId(handle), flush=True)
                            sys.stdin.readline()
                            os._exit(1)
                        return die if name in ("CreateProcessW", "AssignProcessToJobObject") else real
                ctypes.WinDLL = Library
                trial_run.Runs(sys.argv[2], sys.argv[3], t.RULES).launch(**json.loads(sys.argv[4]))"""
            job = self.job("a", ["sleep", 60])
            job["cmd"] = [str(c) for c in job["cmd"]]
            recorder = subprocess.Popen([sys.executable, "-B", "-c", code, str(Path(trial_run.__file__).parent), self.record,
                                         self.at, json.dumps(job)], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            with recorder:
                k = ctypes.WinDLL("kernel32")
                k.OpenProcess.restype = ctypes.c_void_p
                cli = ctypes.c_void_p(k.OpenProcess(0x100001, False, int(recorder.stdout.readline())))
                self.assertTrue(cli)
                recorder.stdin.close()
                recorder.wait()
            left = k.WaitForSingleObject(cli, 5000)
            k.TerminateProcess(cli, 1)
            k.CloseHandle(cli)
            self.assertEqual(left, 0)
            self.assertEqual(trial_run.unsettled(self.record), ["a"])

    def scripted(self, id, limit, **script):
        tree = type("Script", (ScriptedTree,), script)
        clock = SimpleNamespace(monotonic=lambda: tree.now, time=time.time)
        with mock.patch.object(trial_run, "Tree", tree), mock.patch.object(trial_run, "time", clock):
            return self.runs.launch(id=id, family="x", cmd=["none"], limit=limit), tree.stopped

    def test_only_an_end_seen_before_the_limit_is_in_time(self):
        found, _ = self.scripted("seen late", 0.12, step=0.42, end=0.22)
        self.assertEqual((found["state"], found["evidence"], found["late"]), ("timeout", "answer", 1))
        found, _ = self.scripted("in time", 0.5, step=0.42, end=0.22)
        self.assertEqual((found["state"], found["late"]), ("answered", 0))

    def test_first_look_does_not_wait(self):
        found, _ = self.scripted("a", 0.04, step=0, end=0)
        self.assertEqual((found["state"], found["late"]), ("answered", 0))

    def test_nothing_is_stopped_before_its_limit(self):
        found, stopped = self.scripted("a", 1)  # Looks at 0.796, 0.995 and 1.194 s.
        self.assertEqual(found["state"], "timeout")
        self.assertAlmostEqual(stopped, 1.194)

    def test_children_have_a_moment_to_end_by_themselves(self):
        for id, childless, left, stop in (("a", 1.1, 0, 1.2), ("b", 9, 1, 2.6)):  # The CLI is seen to end at 0.6.
            found, stopped = self.scripted(id, 100, step=0.2, end=0.5, childless=childless)
            self.assertEqual((found["state"], found["left"]), ("answered", left))
            self.assertAlmostEqual(stopped, stop)

    def test_end_of_all_processes_is_confirmed_before_their_handle_is_closed(self):
        close, calls, seen = trial_run.Tree.close, [], []
        def closing_tree(tree):
            seen.append(self.beats("a"))
            close(tree)
        def slow(tree, found, stop):  # Windows: the first orders to end have no effect yet.
            if sys.platform == "win32" and not calls:
                end = tree.k.TerminateJobObject
                tree.k = mock.Mock(wraps=tree.k)
                tree.k.TerminateJobObject = lambda *values: (calls.append(1), len(calls) > 9 and end(*values))
                calls.append(0)
            return found
        with self.watch(slow), mock.patch.object(trial_run.Tree, "close", closing_tree), self.limit_when("a"):
            found = self.runs.launch(**self.job("a", ["child", self.path("a")], ["sleep", 60], limit=LIMIT))
        self.assertEqual((seen, found["state"], found["rest"]), ([False], "timeout", 0))

    @unittest.skipUnless(sys.platform == "linux", "Linux threads")
    def test_process_without_its_main_thread_is_stopped(self):
        for id, last, state in (("a", ["exit", 0], "unknown"), ("b", ["sleep", 60], "timeout")):
            with self.subTest(id), self.limit_when(id, "b up"):
                found = self.runs.launch(**self.job(id, ["leaderless", self.path(id)], ["touch", self.path(id + " up")],
                                                    last, limit=LIMIT))
                self.assertEqual((found["state"], found["left"], found["rest"]), (state, 1, 0))
                self.assertFalse(self.beats(id))

    @unittest.skipUnless(sys.platform == "linux", "Linux host process")
    def test_lost_host_is_not_taken_for_an_end(self):
        with mock.patch.object(trial_run, "STOP", 0.5):
            found = self.runs.launch(**self.job("a", ["kill_parent", 0], ["sleep", 2]))
        self.assertEqual((found["state"], found["error"], found["rest"]), ("unsettled", "Lost", None))


if __name__ == "__main__":
    unittest.main()
