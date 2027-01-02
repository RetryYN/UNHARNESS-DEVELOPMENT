"""Real processes of a fake CLI. No AI, network or quota is used."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import trial_run

# beat FILE: writes until it is stopped, 60 s at most. Otherwise a list of steps to follow.
FAKE = '''
import json, os, pathlib, signal, subprocess, sys, time
def beat(path):
    end = time.time() + 60
    while time.time() < end:
        with open(path, "a") as f: f.write(".")
        time.sleep(.02)
if sys.argv[1] == "beat": beat(sys.argv[2]); sys.exit()
for step, value in json.loads(sys.argv[1]):
    if step == "say": print(json.dumps({"type": value}), flush=True)
    if step == "child":  # In its own session, so that stopping a process group would miss it.
        quiet = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.DEVNULL)
        subprocess.Popen([sys.executable, __file__, "beat", value], start_new_session=True, **quiet)
        while not pathlib.Path(value).exists(): time.sleep(.01)
    if step == "nested": subprocess.Popen([sys.executable, __file__, json.dumps(value)]).wait()
    if step == "wait":
        while not pathlib.Path(value).exists(): time.sleep(.01)
    if step == "sleep": time.sleep(value)
    if step == "kill_parent": os.kill(os.getppid(), signal.SIGKILL)
    if step == "exit": sys.exit(value)
'''
LIMIT = 3


def judge(code, out, err):
    kinds = [json.loads(line)["type"] for line in out.read_text().splitlines()]
    return "quota" if "quota" in kinds else "answer" if "answer" in kinds else None


class TrialRunTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.at = Path(folder.name)
        self.fake = self.at / "fake.py"
        self.fake.write_text(FAKE)
        self.record = self.at / "record.sqlite"
        self.runs = trial_run.Runs(self.record, self.at, judge)

    def job(self, id, *steps, family="x", limit=60):
        return dict(id=id, family=family, limit=limit, cmd=[sys.executable, self.fake, json.dumps(steps)])

    def beats(self, name):
        """True if the process that writes this file is alive. It must have existed."""
        path = self.at / name
        before = path.stat().st_size
        time.sleep(0.4)
        return path.stat().st_size > before

    def path(self, name):
        return str(self.at / name)

    def test_only_the_late_job_ends_and_its_slot_is_used_again(self):
        # The same command line as the child to stop, but not started by the recorder.
        other = subprocess.Popen([sys.executable, self.fake, "beat", self.path("late")])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)
        found = self.runs.run([
            self.job("late", ["nested", [["child", self.path("late")], ["sleep", 60]]], limit=LIMIT),
            self.job("beside", ["child", self.path("beside")], ["wait", self.path("next")], ["say", "answer"]),
            self.job("next", ["child", self.path("next")], ["say", "answer"]),
        ], slots=2)
        self.assertIsNone(other.poll())
        late = found["late"]
        self.assertEqual((late["state"], late["late"], late["rest"], late["code"]), ("timeout", 1, 0, None))
        self.assertGreaterEqual(late["left"], 2)
        for name in ("beside", "next"):  # "beside" ends only after the slot of "late" was used again.
            self.assertEqual((found[name]["state"], found[name]["code"], found[name]["late"]), ("answered", 0, None))
            self.assertFalse(self.beats(name))
        self.assertGreaterEqual(found["next"]["started"], late["started"] + LIMIT)
        self.assertEqual(trial_run.unsettled(self.record), [])
        other.kill()
        other.wait()
        self.assertFalse(self.beats("late"))

    def test_grandchild_alone_reaches_the_limit(self):
        found = self.runs.launch(**self.job("a", ["child", self.path("a")], ["exit", 0], limit=LIMIT))
        self.assertEqual((found["state"], found["code"], found["rest"]), ("timeout", 0, 0))
        self.assertGreaterEqual(found["left"], 1)  # Windows adds the console hosts.
        self.assertGreaterEqual(found["seconds"], LIMIT)
        self.assertFalse(self.beats("a"))

    def test_answer_is_kept_when_children_stay(self):
        found = self.runs.launch(**self.job("a", ["child", self.path("a")], ["say", "answer"]))
        self.assertEqual((found["state"], found["rest"]), ("answered", 0))
        self.assertGreaterEqual(found["left"], 1)
        self.assertFalse(self.beats("a"))
        clean = self.runs.launch(**self.job("b", ["say", "answer"]))
        self.assertEqual((clean["state"], clean["left"], clean["rest"]), ("answered", 0, 0))
        # The case of trial 09: the CLI has answered but waits for its children until the limit.
        late = self.runs.launch(**self.job("c", ["child", self.path("c")], ["say", "answer"], ["sleep", 60], limit=LIMIT))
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
        again = trial_run.Runs(self.record, self.at, judge)  # Also after a restart.
        self.assertEqual(again.launch(**self.job("same"))["state"], "held")

    def test_quota_seen_at_the_limit_is_not_a_timeout(self):
        found = self.runs.launch(**self.job("a", ["say", "quota"], ["sleep", 60], limit=LIMIT))
        self.assertEqual((found["state"], found["late"]), ("quota", 1))

    def test_timeout_does_not_hold_its_family(self):
        self.assertEqual(self.runs.launch(**self.job("a", ["sleep", 60], limit=1))["state"], "timeout")
        self.assertEqual(self.runs.launch(**self.job("b", ["say", "answer"]))["state"], "answered")

    def test_unclear_ends_are_unknown(self):
        for id, steps in dict(failed=[["exit", 1]], silent=[], unreadable=[["say", "answer"]]).items():
            if id == "unreadable":
                self.runs.judge = mock.Mock(side_effect=KeyError)
            self.assertEqual(self.runs.launch(**self.job(id, *steps))["state"], "unknown")
        self.assertEqual(self.runs.launch("none", "x", [self.at / "absent"], 5)["state"], "not_started")

    def test_what_cannot_be_stopped_stays_unsettled_and_the_others_go_on(self):
        stop = trial_run.Tree.stop
        for answer in (dict(return_value=1), dict(side_effect=trial_run.Lost), dict(side_effect=MemoryError)):
            with self.subTest(**answer):
                id, fail = str(answer), mock.Mock(**answer)
                def once(tree):
                    rest = stop(tree)
                    return fail() if tree.marked else rest
                start = trial_run.Tree.__init__
                def init(tree, cmd, **options):
                    start(tree, cmd, **options)
                    tree.marked = "marked" in cmd[-1]
                with mock.patch.object(trial_run.Tree, "__init__", init), \
                        mock.patch.object(trial_run.Tree, "stop", once):
                    found = self.runs.run([self.job(id, ["say", "marked"], ["sleep", 60], limit=1),
                                           self.job(id + "b", ["say", "answer"])], slots=1)
                self.assertEqual((found[id]["state"], found[id + "b"]["state"]), ("unsettled", "answered"))
                self.assertIn(id, trial_run.unsettled(self.record))

    def test_record_shows_what_was_open_when_the_recorder_died(self):
        jobs = [self.job("done", ["say", "answer"]), self.job("open", ["child", self.path("open")], ["sleep", 60]),
                self.job("new", ["say", "answer"])]
        for job in jobs:
            job["cmd"] = [str(c) for c in job["cmd"]]
        code = ("import json, sys; sys.path.insert(0, sys.argv[1]); import trial_run, test_trial_run as t\n"
                "trial_run.Runs(sys.argv[2], sys.argv[3], t.judge).run(json.loads(sys.argv[4]), 1)")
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
        found = self.runs.run(jobs, slots=3)
        self.assertEqual({id: row["state"] for id, row in found.items()}, dict(done="answered", open=None, new="answered"))
        self.assertEqual([found[id]["n"] for id in ("done", "open", "new")], [1, 2, 3])
        self.assertEqual((self.at / "open").stat().st_size, size)
        self.assertEqual(trial_run.unsettled(self.record), ["open"])

    @unittest.skipUnless(sys.platform == "linux", "Linux host process")
    def test_lost_host_is_not_taken_for_an_end(self):
        found = self.runs.launch(**self.job("a", ["kill_parent", 0], ["sleep", 2]))
        self.assertEqual((found["state"], found["error"], found["rest"]), ("unsettled", "Lost", None))


if __name__ == "__main__":
    unittest.main()
