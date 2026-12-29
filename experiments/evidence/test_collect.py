"""Disposable repositories only; no GitHub calls."""
import json
import multiprocessing as mp
import sys
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import collect as c

GOOD = """import unittest
class Example(unittest.TestCase):
    def test_one(self):
        pass
"""


def lane(root, base, pr, shared, pipe, pause):
    original = c.pr_record.record
    def record(*args):
        pipe.send("started")
        if pause:
            pipe.recv()
        return original(*args)

    with c.Repository(root) as repo, patch.object(c.pr_record, "record", record):
        if not pause:
            # Confirm the first writer really owns this key before releasing it.
            path, = shared.glob("*.sqlite")
            with c.closing(c.sqlite3.connect(path, timeout=0)) as probe:
                try:
                    probe.execute("BEGIN IMMEDIATE")
                except c.sqlite3.OperationalError as error:
                    if "locked" not in str(error):
                        raise
                else:
                    raise AssertionError("owner has no lock")
        pipe.send("ready")
        runs, report = c.collect(repo, base, [pr], [], lambda: None, lambda *_: None,
                                 shared=shared)
        pipe.send((report[0]["suites"][0]["action"], runs[0]["attempt"]))


class Collection(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-q", "--template=", "-b", "base")
        # The simulated PRs use the exact test workflow known to the offline observer.
        fixture = c.ROOT / "experiments/independent/fixtures/design_workflow.yml"
        self.base = self.commit({c.pc.WORKFLOW: fixture.read_text("utf8"),
                                 "unit/test_existing.py": GOOD})
        self.repo = self.enterContext(c.Repository(self.root))
        self.saved = []

    def git(self, *args):
        return subprocess.check_output(["git", "-c", "user.name=Fixture", "-c",
                                        "user.email=", *args],
                                       cwd=self.root, text=True).strip()

    def commit(self, files):
        for name, data in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data.encode("utf8"))
        self.git("add", ".")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def pr(self, number, code=GOOD, parent=None):
        self.git("checkout", "-q", "--detach", parent["head"] if parent else self.base)
        sha = self.commit({f"unit/test_{number}.py": code})
        return dict(number=number, head=sha, checks=[], parent=parent and parent["number"])

    def run_all(self, *pulls, previous=(), verify=lambda: None):
        return c.collect(self.repo, self.base, pulls, previous, verify,
                         lambda runs, report: self.saved.append((runs, report)))

    def test_conflict_child_and_independent(self):
        first = self.pr(1)
        rival = dict(self.pr(1, GOOD + "# divergent\n"), number=2)
        child = self.pr(3, parent=rival)
        _, report = self.run_all(first, rival, child, self.pr(4))
        self.assertEqual([p["state"] for p in report],
                         ["complete", "conflict", "parent-held", "complete"])

    def test_failed_parent_is_local(self):
        first = self.pr(1, GOOD.replace("pass", "self.fail()"))
        child = self.pr(2, parent=first)
        other = self.pr(3)
        runs, report = self.run_all(first, child, other)
        self.assertEqual([p["state"] for p in report], ["failed", "parent-held", "complete"])
        with patch.object(c.pr_record, "record", side_effect=AssertionError):
            _, repeat = self.run_all(first, child, other, previous=runs)
        self.assertEqual(repeat[0]["state"], "failed")
        self.assertGreater(repeat[2]["suites"][0]["saved"], 0)

    def test_malformed_parent_blocks_its_branch_before_running_tests(self):
        first = self.pr(1)
        child = self.pr(2, parent=first)
        other = self.pr(3)
        for parent in ([None], [], True, 1, 0, "2"):
            with self.subTest(parent=parent):
                runs, report = self.run_all(dict(first, parent=parent), child, other)
                self.assertEqual([r["state"] for r in report], ["parent-held", "parent-held", "complete"])
                self.assertEqual(report[0]["why"], "invalid parent")
                self.assertEqual([r["suite"] for r in runs], ["unit/test_3.py"])

    def test_live_parent_is_checked_before_looking_up_its_number(self):
        pr = self.pr(1)
        for parent in ([None], {}, False, 0, 1, 2.0):
            row = dict(state="OPEN", isCrossRepository=False, headRefOid=pr["head"], parent=parent)
            with self.subTest(parent=parent), patch.object(c.pc, "_pulls", return_value=(self.base, {1: row}, [])):
                with self.assertRaisesRegex(ValueError, "invalid parent"):
                    c.live(self.base, [(1, pr["head"])])

    def test_rechecked_ci_preserves_numeric_types(self):
        record = {"head": self.base, "steps": {"tools": {"tests": 1}}}
        stored = [{"head": self.base, "checks": [record]}]
        with patch.object(c, "checks", return_value=[dict(reversed(record.items()))]):
            c.verify_ci(stored)
        for value in (True, 1.0):
            changed = dict(record, steps={"tools": {"tests": value}})
            with self.subTest(value=value), patch.object(c, "checks", return_value=[changed]):
                with self.assertRaisesRegex(ValueError, "CI changed"):
                    c.verify_ci(stored)

    def test_zero_skip_and_interrupted_exit(self):
        for i, (body, state) in enumerate([
                ("# empty", "missing"), (GOOD.replace("pass", "self.skipTest('absent')"), "missing"),
                ("import os\nos._exit(19)", "failed")], 1):
            runs, report = self.run_all(self.pr(i, body))
            self.assertEqual(report[0]["state"], state)
            self.assertEqual(bool(runs[0]["exit"]), state == "failed")

    def test_keyboard_interrupt_retains_failure(self):
        with patch.object(c.pr_record, "record", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.run_all(self.pr(1))
        runs, report = self.saved[-1]
        self.assertEqual(runs[-1]["exit"], 130)
        self.assertEqual(report[-1]["suites"][-1]["state"], "failed")

    def test_dirty(self):
        dirty = GOOD.replace("pass", "from pathlib import Path; Path('unexpected').touch()")
        with self.assertRaisesRegex(ValueError, "changed worktree"):
            self.run_all(self.pr(1, dirty))
        self.assertFalse(self.saved[-1][0][-1]["clean"])

    def test_old_tree_or_runtime_is_not_reused(self):
        first = self.pr(1)
        runs, _ = self.run_all(first)
        old = runs[0]
        wrong = dict(old, env=dict(old["env"], runtime="Python 0"))
        rows, _ = self.run_all(first, previous=[wrong, dict(old, tree="a"*40)])
        self.assertEqual(len(rows), 3)
        self.assertNotEqual(rows[-1]["attempt"], old["attempt"])

    def test_changed_base_during_run(self):
        checks = unittest.mock.Mock(side_effect=[None, ValueError("base moved")])
        with self.assertRaisesRegex(ValueError, "base moved"):
            self.run_all(self.pr(1), verify=checks)

    def test_foreign_or_moved_tip(self):
        pr = self.pr(1)
        for foreign, head in [(True, pr["head"]), (False, self.base)]:
            rows = {1: dict(state="OPEN", isCrossRepository=foreign, headRefOid=head)}
            with patch.object(c.pc, "_pulls", return_value=(self.base, rows, [])), self.assertRaises(ValueError):
                c.live(self.base, [(1, pr["head"])])

    def test_hosted_pass_or_failure_is_not_rerun(self):
        sha = self.commit({"tools/test_ci.py": GOOD})
        for conclusion in ("success", "failure"):
            check = dict(head=sha, run=1, attempt=1, merged_into=self.base, env={"os": "Linux"},
                         steps={"tools": dict(conclusion=conclusion, tests=1)})
            with patch.object(c.pr_record, "record", side_effect=AssertionError):
                runs, report = self.run_all(dict(number=1, head=sha, checks=[check]))
            self.assertFalse(runs)
            self.assertEqual(report[0]["state"], "complete" if conclusion == "success" else "failed")

    def test_base_added_ids(self):
        base = self.commit({"unit/test_existing.py": GOOD + "    def test_extra(self): pass\n"})
        self.git("checkout", "-q", "--detach", self.base)
        sha = self.commit({"unit/lib.py": "value = 2"})
        self.base = base
        runs, report = self.run_all(dict(number=1, head=sha, checks=[]))
        self.assertEqual(len(runs[0]["events"]), 2)
        self.assertEqual(report[0]["state"], "complete")
        self.assertEqual(report[0]["suites"][0]["local"], "passed")

    def test_import_chain_exists_only_after_merge(self):
        self.commit({"unit/test_head.py": "import end\n" + GOOD})
        self.base = self.commit({"unit/test_existing.py": "import middle\n" + GOOD,
                                 "unit/test_head.py": GOOD})
        self.git("checkout", "-q", "--detach", self.base + "^")
        sha = self.commit({"unit/middle.py": "import end", "unit/end.py": "value = 1",
                           "unit/test_another.py": "import end\n" + GOOD})
        row = dict(number=1, head=sha, checks=[])
        runs, report = self.run_all(row)
        self.assertEqual({r["suite"] for r in runs},
                         {"unit/test_existing.py", "unit/test_another.py", "unit/test_head.py"})
        self.assertEqual(report[0]["state"], "complete")

    def test_pr_check_accepts_runs(self):
        pr = self.pr(1)
        runs, _ = self.run_all(pr)
        report = c.pc.inspect(self.repo, dict(base=self.base, pulls=[pr], runs=runs))
        self.assertEqual(report["pulls"][0]["checks"][0]["state"], "passed")
        del runs[0]["seconds"]
        _, replay = self.run_all(pr, previous=runs)
        self.assertIsNone(replay[0]["suites"][0]["saved"])

    def test_check_only_lists_gap(self):
        with patch.object(c.pr_record, "record", side_effect=AssertionError):
            rows, report = c.collect(self.repo, self.base, [self.pr(1)], [], lambda: None,
                                     lambda *_: None, check_only=True)
        self.assertFalse(rows)
        self.assertEqual(report[0]["state"], "missing")
        self.assertEqual(report[0]["suites"][0]["action"], "not-run")

    def test_corrupt_or_missing_fields(self):
        pr = self.pr(1)
        runs, _ = self.run_all(pr)
        wide = dict(runs[0], commit="a"*64, tree="b"*64, parents=["c"*64])
        self.assertEqual(c.validate(wide), wide)
        for bad in (None, {}, dict(runs[0], events=[["bad"]]), dict(runs[0], seconds=-1),
                    dict(wide, commit="a"*39), dict(wide, tree="B"*64), dict(wide, parents=["c"*41]),
                    dict(runs[0], exit=False), dict(runs[0], exit=None),
                    dict(runs[0], tree=None), dict(runs[0], commit=None),
                    dict(runs[0], clean=1), dict(runs[0], parents="bad"), dict(runs[0], env={"os": "Windows"})):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.run_all(pr, previous=[*runs, bad])
        with TemporaryDirectory() as tmp:
            file = Path(tmp) / "bad.json"
            for raw in ('{"runs":', '{}', '{"runs":{}}'):
                file.write_text(raw)
                with self.assertRaises(ValueError):
                    c.read_runs(file)

    def test_other_tree_and_os_do_not_cover_missing_ids(self):
        pr = self.pr(1)
        runs, _ = self.run_all(pr)
        row = runs[0]
        prior = [dict(row, events=[]), dict(row, tree="a"*40),
                 dict(row, env=dict(row["env"], os="other"))]
        _, report = c.collect(self.repo, self.base, [pr], prior, lambda: None,
                              lambda *_: None, check_only=True)
        self.assertEqual(report[0]["state"], "missing")
        prior[0]["exit"] = 1
        _, report = self.run_all(pr, previous=prior)
        self.assertEqual(report[0]["state"], "failed")

    def test_retry_head_failure_only_when_base_affects_suite(self):
        self.base = self.commit({"unit/helper.py": "value = 1"})
        pr = self.pr(1, GOOD.replace("pass", "import helper; self.assertEqual(helper.value, 2)"))
        failed = c.pr_record.record(self.root, "unit/test_1.py", "head")
        self.assertEqual(failed["commit"], pr["head"])
        self.assertEqual(failed["exit"], 1)
        self.git("checkout", "-q", "--detach", self.base)
        self.base = self.commit({"note.md": "unrelated"})
        with patch.object(c.pr_record, "record", side_effect=AssertionError):
            rows, report = self.run_all(pr, previous=[failed])
            self.assertEqual(rows, [failed])
            self.assertEqual(report[0]["state"], "failed")

        self.git("checkout", "-q", "--detach", self.base)
        self.base = self.commit({"unit/helper.py": "value = 2"})
        with patch.object(c.pr_record, "record", wraps=c.pr_record.record) as record:
            rows, report = self.run_all(pr, previous=[failed])
            self.assertEqual(report[0]["state"], "complete")
            self.assertEqual(rows[0], failed)
            self.assertEqual(rows[1]["exit"], 0)
            _, replay = self.run_all(pr, previous=rows)
            self.assertEqual(replay[0]["state"], "complete")
            record.assert_called_once()

    def test_head_failure_survives_later_planned_pass(self):
        pr = self.pr(1)
        self.git("checkout", "-q", "--detach", self.base)
        self.base = self.commit({"note.md": "new base"})
        runs, _ = self.run_all(pr)
        head = self.git("rev-parse", pr["head"] + "^{tree}")
        failed = dict(runs[0], tree=head, exit=1, attempt="first", at="2020-01-01T00:00:00Z",
                      ended="2020-01-01T00:00:01Z", events=[["Example.test_one", "fail"]])
        self.assertNotEqual(head, runs[0]["tree"])
        _, report = self.run_all(pr, previous=[failed, *runs])
        self.assertEqual(report[0]["state"], "failed")

    def test_reuse_preserves_ended_and_overlapping_failure(self):
        pr = dict(self.pr(1), branch="candidate")
        self.git("branch", pr["branch"], pr["head"])
        with TemporaryDirectory() as tmp, patch.object(c, "URL", str(self.root)), \
                patch.object(c, "REF", "base"), patch.object(c, "live", return_value=[pr]), \
                patch.object(c, "checks", return_value=[]):
            def collect(name, expected, *inputs):
                out = Path(tmp) / name
                args = ["collect", self.base, "1:" + pr["head"], "--out", str(out)]
                for path in inputs:
                    args.extend(["--reuse", str(path)])
                with patch.object(sys, "argv", args):
                    self.assertEqual(c.main(), expected)
                return c.read_runs(out / "evidence.json")

            row, = collect("first", 0)
            self.assertIsNotNone(c.pc._ended(row))
            passed = dict(row, at="2020-01-01T00:00:02Z", ended="2020-01-01T00:00:03Z")
            failed = dict(row, at="2020-01-01T00:00:00Z", ended="2020-01-01T00:00:04Z",
                          attempt="slow", exit=1, events=[["Example.test_one", "fail"]])
            good, bad = Path(tmp) / "pass.json", Path(tmp) / "fail.json"
            good.write_text(json.dumps({"runs": [passed]}))
            with patch.object(c.pr_record, "record", side_effect=AssertionError):
                for i, (end, expected) in enumerate(((failed["ended"], 1), (None, 1),
                                                     ("2019-01-01T00:00:00Z", 1),
                                                     ("2020-01-01T00:00:01Z", 0))):
                    prior = dict(failed, ended=end)
                    if end is None:
                        del prior["ended"]
                    bad.write_text(json.dumps({"runs": [prior]}))
                    self.assertEqual(collect(f"forward{i}", expected, bad, good), [prior, passed])
                    self.assertEqual(collect(f"reverse{i}", expected, good, bad), [passed, prior])

    def test_invalid_success_end_cannot_erase_failure(self):
        pr = self.pr(1)
        rows, _ = self.run_all(pr)
        failed = dict(rows[0], attempt="failed", at="2020-01-01T00:00:10Z",
                      ended="2020-01-01T00:00:20Z", exit=1, events=[["Example.test_one", "fail"]])
        with patch.object(c.pr_record, "record", side_effect=AssertionError):
            passed = dict(rows[0], at="2020-01-01T00:00:21Z")
            del passed["ended"]
            _, alone = self.run_all(pr, previous=[passed])
            self.assertEqual(alone[0]["state"], "complete")
            invalid = ("2020-01-01T00:00:19Z", "later", None, 123, "2020-01-01T00:00:22")
            for fields in [{}, *({"ended": value} for value in invalid)]:
                with self.subTest(fields=fields):
                    _, report = self.run_all(pr, previous=[failed, passed | fields])
                    self.assertEqual(report[0]["state"], "failed")
            skipped = dict(rows[0], at="2020-01-01T00:00:21Z", ended="2020-01-01T00:00:22Z",
                           events=[["Example.test_one", "skip"]])
            _, report = self.run_all(pr, previous=[failed, skipped])
            self.assertEqual(report[0]["state"], "failed")
            missing = dict(failed, exit=0, events=[])
            _, report = c.collect(self.repo, self.base, [pr], [missing, skipped], lambda: None,
                                  lambda *_: None, check_only=True)
            self.assertEqual(report[0]["suites"][0]["local"], "incomplete")

    def test_head_skip_does_not_repeat_passed_merge(self):
        pr = self.pr(1)
        skipped = c.pr_record.record(self.root, "unit/test_1.py", "head")
        skipped["events"] = [["Example.test_one", "skip"]]
        self.git("checkout", "-q", "--detach", self.base)
        self.base = self.commit({"note.md": "unrelated"})
        with patch.object(c.pr_record, "record", wraps=c.pr_record.record) as record:
            rows, report = self.run_all(pr, previous=[skipped])
            self.assertEqual(report[0]["state"], "missing")
            self.assertEqual(rows[-1]["events"], [["Example.test_one", "pass"]])
            replay, report = self.run_all(pr, previous=rows)
            self.assertEqual(report[0]["state"], "missing")
            self.assertEqual(report[0]["suites"][0]["action"], "not-run")
            self.assertEqual(replay, rows)
            record.assert_called_once()

    def test_retry_after_pass_depends_on_source_and_base(self):
        self.base = self.commit({"unit/helper.py": "value = 1"})
        pr = self.pr(1, "import helper\n" + GOOD)
        head = c.pr_record.record(self.root, "unit/test_1.py", "head")
        self.git("checkout", "-q", "--detach", self.base)
        self.base = self.commit({"note.md": "old"})
        old, _ = self.run_all(pr)
        for affected in (False, True):
            self.git("checkout", "-q", "--detach", self.base)
            self.base = self.commit({"unit/helper.py": "value = 2"} if affected else {"note.md": "new"})
            current, _ = self.run_all(pr)
            passed = dict(current[0], at="2020-01-01T00:00:01Z", ended="2020-01-01T00:00:02Z")
            foreign = dict(old[0], env=dict(old[0]["env"], os="other"))
            for source, event, retry in ((old[0], "skip", True), (head, "skip", affected),
                                         (foreign, "skip", False), (head, None, affected),
                                         (old[0], "fail", True)):
                later = dict(source, at="2020-01-01T00:00:03Z", ended="2020-01-01T00:00:05Z",
                             events=[["Example.test_one", event]] if event else [], exit=int(event == "fail"))
                with self.subTest(affected=affected, source=source["source"], event=event, retry=retry), \
                        patch.object(c.pr_record, "record", wraps=c.pr_record.record) as record:
                    rows, report = self.run_all(pr, previous=[passed, later])
                    expected = "complete" if retry else "missing"
                    self.assertEqual(report[0]["state"], expected)
                    replay, report = self.run_all(pr, previous=rows)
                    self.assertEqual(report[0]["state"], expected)
                    self.assertEqual(replay, rows)
                    self.assertEqual(record.call_count, int(retry))

    def test_previous_merge_needs_newer_same_os_pass(self):
        pr = self.pr(1)
        self.git("checkout", "-q", "--detach", self.base)
        self.base = self.commit({"note.md": "earlier base"})
        rows, _ = self.run_all(pr)
        row = rows[0]
        self.assertIn(pr["head"], row["parents"])
        self.git("checkout", "-q", "--detach", self.base)
        self.base = self.commit({"note.md": "new base"})
        current, _ = self.run_all(pr)
        self.assertNotEqual(row["tree"], current[0]["tree"])
        # A different clone has the parents but not the old synthetic commit.
        old = dict(row, commit="a"*40, at="2020-01-01T00:00:00Z",
                   ended="2020-01-01T00:00:01Z")
        for events, status, expected in (([], 0, "missing"), ([["Example.test_one", "skip"]], 0, "missing"),
                                         ([["Example.test_one", "fail"]], 1, "failed")):
            prior = dict(old, events=events, exit=status)
            for new, state in ((dict(current[0], at="2019-01-01T00:00:00Z", ended="2019-01-01T00:00:01Z"), expected),
                               (current[0], "complete")):
                _, report = c.collect(self.repo, self.base, [pr], [prior, new], lambda: None,
                                      lambda *_: None, check_only=True)
                self.assertEqual(report[0]["state"], state)
            foreign = dict(prior, env=dict(prior["env"], os="other"))
            _, report = self.run_all(pr, previous=[foreign, *current])
            self.assertEqual(report[0]["state"], expected)

    def test_run_once_after_previous_merge_failure(self):
        pr = self.pr(1, GOOD.replace("pass", "from pathlib import Path; self.assertFalse(Path('fail.flag').exists())"))
        self.git("checkout", "-q", "--detach", self.base)
        self.base = self.commit({"note.md": "old"})
        rows, _ = self.run_all(pr)
        failed = dict(rows[0], exit=1, events=[["Example.test_one", "fail"]], at="2020-01-01T00:00:00Z",
                      ended="2020-01-01T00:00:01Z")
        self.git("checkout", "-q", "--detach", self.base)
        self.base = self.commit({"note.md": "current"})
        head = self.git("rev-parse", pr["head"] + "^{tree}")
        with patch.object(c.pr_record, "record", side_effect=AssertionError):
            for previous, only in (([failed], True), ([failed, dict(failed, tree=head)], False),
                                   ([failed, dict(failed, env=dict(failed["env"], os="other"))], False)):
                _, report = c.collect(self.repo, self.base, [pr], previous, lambda: None,
                                      lambda *_: None, check_only=only)
                self.assertEqual(report[0]["state"], "failed")
        unfinished = failed.copy()
        del unfinished["ended"]
        rows, report = self.run_all(pr, previous=[unfinished])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1]["exit"], 0)
        self.assertEqual(report[0]["state"], "failed")
        for expected in ("complete", "failed"):
            if expected == "failed":
                self.git("checkout", "-q", "--detach", self.base)
                self.base = self.commit({"fail.flag": "fail"})
            with patch.object(c.pr_record, "record", wraps=c.pr_record.record) as record:
                runs, report = self.run_all(pr, previous=[failed])
                self.assertEqual(report[0]["state"], expected)
                self.assertEqual(len(runs), 2)
                self.assertEqual(runs[0], failed)
                _, replay = self.run_all(pr, previous=runs)
                self.assertEqual(replay[0]["state"], expected)
                record.assert_called_once()

    def test_other_os_failure(self):
        pr = self.pr(1)
        runs, _ = self.run_all(pr)
        row = runs[0]
        failed = dict(row, env=dict(row["env"], os="other"), exit=1, attempt="other")
        _, report = self.run_all(pr, previous=[failed, row])
        self.assertEqual(report[0]["state"], "failed")

    def test_ignored_residue(self):
        self.base = self.commit({".gitignore": "cache/\n"})
        first = self.pr(1, GOOD.replace("pass", "from pathlib import Path; Path('cache').mkdir(); "
                                       "Path('cache/x').touch()"))
        second = self.pr(2, GOOD.replace("pass", "from pathlib import Path; "
                                        "self.assertTrue(Path('cache/x').exists())"))
        _, alone = self.run_all(second)
        self.assertEqual(alone[0]["state"], "failed")
        with self.assertRaisesRegex(ValueError, "changed worktree"):
            self.run_all(first, second)
        runs, report = self.saved[-1]
        self.assertFalse(runs[0]["clean"])
        self.assertEqual([r["state"] for r in report], ["dirty"])

    def test_clone_preserves_lf(self):
        with TemporaryDirectory() as tmp:
            config = Path(tmp) / "gitconfig"
            config.write_text("[core]\n    autocrlf = true\n")
            target = Path(tmp) / "clone"
            path = "unit/test_existing.py"
            (self.root / path).write_bytes(b"# LF only\n")
            self.git("-c", "core.autocrlf=false", "add", path)
            self.git("commit", "-qm", "LF")
            with patch.dict(os.environ, GIT_CONFIG_GLOBAL=str(config)), patch.object(c, "URL", str(self.root)):
                c.clone(target)
                with c.Repository(target) as repo:
                    repo.git("checkout", "-q", "--detach", "HEAD")
                    self.assertEqual((target / path).read_bytes(), b"# LF only\n")

    def test_ci_rerun(self):
        rows = [dict(head=self.base, checks=[dict(attempt=1, conclusion="success")])]
        with patch.object(c, "checks", return_value=rows[0]["checks"]):
            c.verify_ci(rows)
        with patch.object(c, "checks", return_value=[dict(attempt=2, conclusion="failure")]):
            with self.assertRaisesRegex(ValueError, "CI changed"):
                c.verify_ci(rows)

    def test_environment_key(self):
        pr = self.pr(1)
        rows, _ = self.run_all(pr)
        row = rows[0]
        env = row["env"]
        legacy = dict(os=env["os"], runtime=env["runtime"])
        for other in (legacy, dict(env, packages="different"), dict(env, node="different")):
            prior = dict(row, env=other)
            _, report = c.collect(self.repo, self.base, [pr], [prior], lambda: None,
                                  lambda *_: None, check_only=True)
            self.assertEqual(report[0]["state"], "missing")

    def test_retargeted_stale_child(self):
        old = self.pr(1)
        child = dict(self.pr(2, parent=old), parent=None)
        self.git("checkout", "-q", "--detach", old["head"])
        lead = dict(old, head=self.commit({"unit/test_1.py": GOOD.replace("pass", "self.fail()")}))
        _, report = self.run_all(lead, child)
        self.assertEqual([r["state"] for r in report], ["failed", "parent-held"])

    def test_damaged_shared_result(self):
        with TemporaryDirectory() as tmp:
            shared = Path(tmp)
            pr = self.pr(1)
            def collect():
                return c.collect(self.repo, self.base, [pr], [], lambda: None,
                                 lambda *_: None, shared=shared)
            collect()
            path, = shared.glob("*.sqlite")
            with c.closing(c.sqlite3.connect(path)) as db, db:
                db.execute("UPDATE result SET body='{'")
            with self.assertRaises(ValueError), patch.object(c.pr_record, "record", side_effect=AssertionError):
                collect()

    def test_base_moves_before_sharing(self):
        with TemporaryDirectory() as tmp:
            shared = Path(tmp)
            pr = self.pr(1)
            verify = unittest.mock.Mock(side_effect=[None, None, ValueError("base moved")])
            with self.assertRaisesRegex(ValueError, "base moved"):
                c.collect(self.repo, self.base, [pr], [], verify, lambda *_: None, shared=shared)
            _, report = c.collect(self.repo, self.base, [pr], [], lambda: None,
                                  lambda *_: None, shared=shared)
            self.assertEqual(report[0]["suites"][0]["action"], "ran")

    def contenders(self, kill):
        pr = self.pr(1)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        shared = Path(tmp.name) / "cache"
        ctx = mp.get_context("spawn")

        def receive(pipe):
            self.assertTrue(pipe.poll(25))
            return pipe.recv()

        def start(name, pause):
            root = Path(tmp.name) / name
            shutil.copytree(self.root, root)
            parent, child = ctx.Pipe()
            proc = ctx.Process(target=lane, args=(root, self.base, pr, shared, child, pause))
            proc.start()
            child.close()
            def cleanup():
                if proc.is_alive():
                    proc.kill()
                proc.join(10)
                parent.close()
            self.addCleanup(cleanup)
            self.assertEqual(receive(parent), "ready")
            return proc, parent

        first, owner = start("one", True)
        self.assertEqual(receive(owner), "started")
        second, waiter = start("two", False)
        if kill:
            first.kill()
            first.join(10)
            self.assertNotIn(first.exitcode, (None, 0))
            self.assertEqual(receive(waiter), "started")
            self.assertEqual(receive(waiter)[0], "ran")
        else:
            owner.send("continue")
            action, attempt = receive(owner)
            self.assertEqual(action, "ran")
            self.assertEqual(receive(waiter), ("same-tree-suite-env", attempt))
            first.join(10)
            self.assertEqual(first.exitcode, 0)
        second.join(10)
        self.assertEqual(second.exitcode, 0)

    def test_same_suite_in_two_lanes(self):
        self.contenders(False)

    def test_dead_lane_releases_lock(self):
        self.contenders(True)

    def test_unreadable_impact(self):
        first = self.pr(1, "invalid python!")
        trial = c.Trial(self.repo, first, self.base)
        self.assertEqual(set(trial.needed), {"unit/test_existing.py", "unit/test_1.py"})


if __name__ == "__main__":
    unittest.main()
