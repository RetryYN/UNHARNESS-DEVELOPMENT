"""Families and folders of tools/trial_run.py. Apart from test_trial_run.py only to run beside it."""
import hashlib
import itertools
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

import test_trial_run as base
import trial_run


class TrialFolderTest(base.Trial):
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
                                                limit=base.LIMIT))
        self.assertEqual((found["state"], found["code"]), ("quota", None))

    def test_timeout_does_not_hold_its_family(self):
        self.assertEqual(self.runs.launch(**self.job("a", ["sleep", 60], limit=2))["state"], "timeout")
        self.assertEqual(self.runs.launch(**self.job("b", ["say", "answer"]))["state"], "answered")

    def test_nothing_of_a_family_starts_between_the_end_of_a_cli_and_its_judgement(self):
        """"full" has ended, and its child still has its moment. The start of "same" is caught there, at each step."""
        for step in ("request", "host", "cli", "gate"):
            with self.subTest(step):
                self.caught_start(step)

    def caught_start(self, step):
        x, y = f"{step} x", f"{step} y"  # Families.
        self.reopen({family: base.RULES["x"] for family in (x, y)})
        child, up, go, here = (self.path(f"{step} {name}") for name in ("child", "up", "go", "here"))
        caught = self.faulty(f"""
def wait():
    open({here!r}, "w").close()
    while not os.path.exists({child!r}): time.sleep(.01)
    time.sleep(.6)
start = Tree.start
def caught(tree, cmd, *gate, **options):
    if {up!r} == cmd[-1]:
        if {step!r} == "cli": wait()
        if {step!r} == "gate": gate = [lambda pid, passed=gate[0]: (wait(), passed(pid))[1], *gate[1:]]
    start(tree, cmd, *gate, **options)
Tree.start = caught""")
        put, start, same = trial_run.put, subprocess.Popen, set()
        def catch(now):
            if step == now and threading.get_ident() in same:
                Path(here).touch()
                self.wait_for(Path(child).exists)
                time.sleep(0.6)
        def caught_put(*values):
            (same.add if values[1]["id"] == step + " same" else same.discard)(threading.get_ident())
            catch("request")
            return put(*values)
        def caught_host(*values, **options):
            catch("host")
            return start(*values, **options)
        with caught, mock.patch.object(trial_run, "put", caught_put), mock.patch.object(subprocess, "Popen", caught_host):
            runs, rows = self.in_background(**self.job(step + " runs", ["wait", go], ["say", "answer"], family=x))
            full, ends = self.in_background(**self.job(
                step + " full", ["touch", up + "0"], ["wait", here], ["child", child], ["say", "quota"], family=x))
            self.wait_for(Path(up + "0").exists)
            held, found = self.in_background(id=step + " same", family=x, limit=60, cmd=[
                sys.executable, "-c", "import sys; open(sys.argv[1], 'w')", up])
            self.wait_for(Path(child).exists)
            other = self.runs.launch(**self.job(step + " other", ["say", "answer"], family=y))
            held.join()
            full.join()
            Path(go).touch()
            runs.join()
        self.assertEqual((ends[0]["state"], found[0]["state"], found[0]["error"]), ("quota", "held", "quota"))
        self.assertFalse(os.path.exists(up))
        self.assertEqual((rows[0]["state"], other["state"]), ("answered", "answered"))

    def test_job_that_waits_for_a_judgement_takes_no_slot(self):
        judging = self.path("judging")
        with self.faulty(f"""
judge = t.judge
def slow(rules, code, files):
    open({judging!r}, "w").close()
    while not os.path.exists({self.path("go")!r}): time.sleep(.01)
    return judge(rules, code, files)
t.judge = slow"""):
            first, rows = self.in_background(**self.job("first", ["say", "answer"]))
            self.wait_for(Path(judging).exists)
        found, jobs = [], [*(self.job(id, ["say", "answer"]) for id in "ab"),
                           self.job("other", ["say", "answer"], family="y") | dict(start_by=time.monotonic() + 15),
                           self.job("last", ["say", "answer"], family="y"),
                           self.job("late", ["touch", self.path("up")]) | dict(start_by=time.monotonic() + 1)]
        batch = threading.Thread(target=lambda: found.append(self.runs.run(jobs, 2)))
        batch.start()
        self.addCleanup(batch.join)
        self.addCleanup(Path(self.path("go")).touch)
        self.wait_for(lambda: all(id in self.runs.jobs and self.runs.jobs[id].done() for id in ("other", "last")))
        self.assertEqual((rows, {"a", "b", "late"} & self.runs.jobs.keys()), ([], set()))
        time.sleep(1)
        Path(self.path("go")).touch()
        batch.join()
        self.assertEqual({id: row["state"] for id, row in found[0].items()},
                         dict.fromkeys(("a", "b", "other", "last"), "answered") | dict(late="not_started"))

    def test_slow_end_does_not_delay_the_end_of_another_cli_of_its_family(self):
        with self.faulty("""
def change(tree, found):
    if tree.stopping and tree.full: tree.full = time.sleep(4)  # Once.
    return found"""):
            late, rows = self.in_background(**self.job("late", ["child", self.path("late")], ["sleep", 60], limit=4))
            good, more = self.in_background(**self.job("good", ["wait", self.path("go")], ["say", "answer"]))
            self.wait_for((self.at / "late").exists)
            full, ends = self.in_background(**self.job(
                "full", ["touch", self.path("go")], ["say", "quota"], ["sleep", 60], limit=2))
            late.join()
            good.join()
            self.assertEqual((rows[0]["state"], more[0]["state"], ends), ("timeout", "answered", []))
            self.assertLess(rows[0]["ended"] - rows[0]["began"], 4.5)
            full.join()
            self.assertEqual(ends[0]["state"], "quota")

    def test_host_that_dies_before_its_judgement_does_not_hold_its_family(self):
        """Nobody knows what its CLI has said. A used-up quota shows itself again with the next one."""
        with self.faulty("t.judge = lambda *values: os._exit(1)"):
            self.assertEqual(self.runs.launch(**self.job("a", ["say", "quota"]))["state"], "unsettled")
        self.assertEqual(self.runs.launch(**self.job("b", ["say", "answer"]))["state"], "answered")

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

    def test_folder_shows_what_was_open_when_the_recorder_died(self):
        jobs = [self.job("done", ["say", "answer"]), self.job("open", ["child", self.path("open")], ["sleep", 60]),
                self.job("new", ["say", "answer"])]
        recorder = self.recorder("", *jobs)
        self.wait_for((self.at / "open").exists)
        recorder.kill()
        recorder.wait()
        time.sleep(1)  # Its processes end without it.
        self.assertFalse(self.beats("open"))
        listed = subprocess.run([sys.executable, "-B", trial_run.__file__, self.folder], capture_output=True, check=True)
        self.assertEqual(json.loads(listed.stdout), ["open"])
        size = (self.at / "open").stat().st_size
        found = self.reopen().run(jobs, slots=3)
        self.assertEqual([found[id]["state"] for id in ("done", "open", "new")], ["answered", "unsettled", "answered"])
        self.assertEqual((self.at / "open").stat().st_size, size)
        self.assertEqual(trial_run.unsettled(self.folder), ["open"])

    def test_cli_does_not_start_after_the_recorder_died(self):
        """The host has read its whole order, and has not started the CLI."""
        job = self.job("a", ["touch", self.path("up")], ["sleep", 60])
        with self.faulty(f"""
def before(tree):
    open({self.path("read")!r}, "w").close()
    while not os.path.exists({self.path("go")!r}): time.sleep(.01)
after = lambda tree: time.sleep(1)"""):  # A CLI that starts has the time to show it.
            recorder = self.recorder("", job)
        self.wait_for((self.at / "read").exists)
        recorder.kill()
        recorder.wait()
        (self.at / "go").touch()
        time.sleep(2)
        self.assertFalse((self.at / "up").exists())
        self.assertIn(self.reopen().launch(**job)["state"], ("not_started", "unsettled"))
        self.assertFalse((self.at / "up").exists())

    def test_result_that_was_written_is_received_after_the_recorder_died(self):
        job = self.job("a", ["child", self.path("a")], ["say", "answer"])
        recorder = self.recorder(f"""
def received(place, **row):
    open({self.path("ready")!r}, "w").close()
    time.sleep(60)
trial_run.received = received""", job)
        self.wait_for((self.at / "ready").exists)
        recorder.kill()
        recorder.wait()
        size = (self.at / "a").stat().st_size
        found = self.reopen().launch(**job)
        self.assertEqual((found["state"], found["evidence"], found["code"]), ("answered", "answer", 0))
        self.assertEqual((trial_run.unsettled(self.folder), (self.at / "a").stat().st_size), ([], size))

    def test_damaged_request_is_never_started_again(self):
        place = self.folder / trial_run.name("job", "a")
        job = self.job("a", ["touch", self.path("up")], ["say", "answer"])
        for text in (b"", b"{", b"[]", b'{"data": {"id": "b"}, "sha256": ""}'):
            with self.subTest(text):
                place.mkdir(exist_ok=True)
                (place / "request.json").write_bytes(text)
                self.assertEqual(self.reopen().launch(**job)["state"], "unsettled")
                self.assertEqual(trial_run.unsettled(self.folder), [place.name])
        self.assertFalse((self.at / "up").exists())
        (place / "request.json").rename(place / "request.json.tmp")  # It was never complete, so nothing was started.
        self.assertEqual(self.reopen().launch(**job)["state"], "answered")

    def test_result_of_another_job_is_not_received(self):
        row = self.runs.launch(**self.job("a", ["say", "answer"]))
        place = self.folder / trial_run.name("job", "b")
        shutil.copytree(self.folder / row["folder"], place)
        self.assertEqual(self.runs.launch(**self.job("b", ["say", "answer"]))["state"], "unsettled")

    def test_result_of_another_trial_is_not_received(self):
        """Even if the same job was asked for there."""
        job = self.job("same", ["say", "answer"])
        mine = self.runs.launch(**job)
        self.folder = self.at / "other"
        self.folder.mkdir()
        other = self.reopen().launch(**job)
        self.assertEqual((mine["state"], other["state"]), ("answered", "answered"))
        shutil.copy(self.at / "trial" / mine["folder"] / "result.json", self.folder / mine["folder"])
        self.assertEqual(self.reopen().launch(**job)["state"], "unsettled")
        self.assertEqual(trial_run.unsettled(self.folder), ["same"])

    def test_every_combination_of_files(self):
        """Each file is right, missing, broken or from another trial. Each job has its own ID and family.

        A request and a result that belong together are received, whatever the other files are. Without any trace the
        job starts, unless its family has its mark. All others are unsettled, are listed and never start. The family is
        closed by its mark or by a quota that is received."""
        kinds, files = ("right", "missing", "broken", "other"), ("request.json", "result.json", "processes.json", "out", "err")
        rules, jobs, before = {}, {}, {}
        def texts(id, state):
            job = trial_run.checked_job({id: []}, id=id, family=id, cmd=["never"], limit=60)
            row = trial_run.BLANK | job.order["row"] | dict(state=state)
            return {name: json.dumps(dict(data=data, sha256=hashlib.sha256(json.dumps(data).encode()).hexdigest())).encode()
                    for name, data in (("request.json", job.request), ("result.json", row), ("processes.json", {}))} | {
                        "out": b"LIMIT", "err": b""}
        def look(place):
            return {path.name: (path.stat().st_size, path.stat().st_mtime_ns) for path in place.iterdir()}
        for case in itertools.product(kinds, repeat=6):
            id, place = " ".join(case), None
            sources = dict(right=texts(id, "quota"), other=texts(id, "answered"))
            for name, kind in zip(files, case):
                if kind != "missing":
                    place = self.folder / trial_run.name("job", id)
                    place.mkdir(exist_ok=True)
                    (place / name).write_bytes(sources[kind][name] if kind in sources else b'{"data": {')
            if case[5] != "missing":
                (self.folder / (trial_run.name("family", id) + ".closed")).write_bytes(b"x" if case[5] == "broken" else b"")
            rules[id], jobs[id] = base.RULES["x"], case
            before[id] = place and look(place)
        expected, names = {}, set()
        for id, case in jobs.items():
            pair = case[0] == case[1] and case[0] in ("right", "other")
            if case[:5] == ("missing",) * 5:  # Nothing was ever started.
                expected[id] = "answered" if case[5] == "missing" else "held"
            else:
                expected[id] = dict(right="quota", other="answered")[case[0]] if pair else "unsettled"
            if expected[id] == "unsettled":
                names.add(id if case[0] in ("right", "other") else trial_run.name("job", id))
        self.assertEqual(len(jobs), 4096)
        self.assertEqual(set(trial_run.unsettled(self.folder)), names)
        self.reopen(rules)
        self.assertEqual(set(trial_run.unsettled(self.folder)), names)
        for id, case in jobs.items():
            closed = self.folder / (trial_run.name("family", id) + ".closed")
            self.assertEqual(closed.exists(), case[5] != "missing" or expected[id] == "quota", id)
            row = self.runs.launch(**self.job(id, ["say", "answer"], family=id))
            self.assertEqual((row["state"], row["id"]), (expected[id], id))
            if before[id]:
                place = self.folder / trial_run.name("job", id)
                self.assertEqual(look(place), before[id])

    def test_quota_holds_its_family_without_the_mark(self):
        self.assertEqual(self.runs.launch(**self.job("full", ["say", "quota"]))["state"], "quota")
        self.runs.close()
        for mark in self.folder.glob("*.closed"):
            mark.unlink()
        found = self.reopen().run([self.job("same", ["say", "answer"]), self.job("other", ["say", "answer"], family="y")], 1)
        self.assertEqual([row["state"] for row in found.values()], ["held", "answered"])

    def test_known_id_is_not_started_again_whatever_the_folder_says_now(self):
        job = self.job("a", ["child", self.path("a")], ["say", "answer"])
        first = self.runs.launch(**job)
        self.assertEqual(self.reopen().launch(**job), first)
        size = (self.at / "a").stat().st_size
        shutil.rmtree(self.folder / first["folder"])
        self.assertEqual(self.runs.launch(**job), first)
        self.assertEqual((self.at / "a").stat().st_size, size)

    def test_folder_belongs_to_one_recorder(self):
        with self.assertRaises(OSError):
            trial_run.Runs(self.folder, base.RULES)
        self.assertEqual(self.runs.launch(**self.job("a", ["say", "answer"]))["state"], "answered")
        other = self.recorder("", self.job("b", ["sleep", 60]))
        self.wait_for(lambda: trial_run.unsettled(self.folder))
        with self.assertRaises(OSError):
            self.reopen()
        other.kill()
        other.wait()
        self.wait_for(lambda: not self.fails(self.reopen))

    def fails(self, step):
        try:
            step()
        except OSError:
            return True

    def test_different_ids_never_share_a_folder(self):
        ids = ["a", "A", "a ", "a.", "..", "a/b", "a\\b", "CON", "\u00e9", "e\u0301", "x" * 5000, "x" * 5001]
        found = self.runs.run([self.job(id, ["say", "answer"]) for id in ids], 4)
        self.assertEqual({(id, row["id"], row["state"]) for id, row in found.items()}, {(id, id, "answered") for id in ids})
        self.assertEqual(len({row["folder"].lower() for row in found.values()}), len(ids))

    def test_folder_tells_which_processes_belong_to_a_job(self):
        started, start = [], subprocess.Popen
        def note(*values, **options):
            started.append(start(*values, **options))
            return started[-1]
        before = time.time()
        with mock.patch.object(subprocess, "Popen", note):
            row = self.runs.launch(id="a", family="x", limit=60, cmd=[sys.executable, "-c", "import os; print(os.getpid())"])
        found = trial_run.get(self.output(row, "processes.json"))
        self.assertEqual((found["host"], found["cli"]), (started[0].pid, int(self.output(row).read_text())))
        self.assertTrue(before <= found["host_began"] <= found["cli_began"] <= time.time())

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
        self.assertEqual(len(list(self.folder.glob("job-*"))), 1)

    def test_close_ends_what_runs(self):
        thread, rows = self.in_background(**self.job("a", ["child", self.path("a")], ["sleep", 60]))
        self.wait_for((self.at / "a").exists)
        began = time.monotonic()
        self.runs.close()
        self.assertLess(time.monotonic() - began, trial_run.STOP)
        self.assertFalse(self.beats("a"))
        thread.join()
        self.assertEqual((rows[0]["state"], trial_run.unsettled(self.folder)), ("unsettled", ["a"]))
        with self.assertRaises(RuntimeError):
            self.runs.launch(**self.job("b"))


if __name__ == "__main__":
    unittest.main()
