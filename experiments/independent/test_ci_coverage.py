"""Offline fixtures. Never run code from the PR being inspected."""
from dataclasses import replace
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

if __package__:
    from . import ci_coverage as ci
else:
    import ci_coverage as ci

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vendor_oss import selective
sys.path.pop(0)


class PRCoverage(unittest.TestCase):
    def setUp(self):
        self.batch = ci.Batch("merge-tree", "attempt-1", "fixture", "python", "all")

    def test_design_and_local_routes(self):
        for paths, required, expected in (
            (("experiments/independent/gui_issue_feed.py", "experiments/independent/test_gui_issue.py"),
             "gui_regression", ()),
            (("unharness/runtime.py",), "python_runtime", ("design", "tools", "unharness")),
        ):
            with self.subTest(required=required):
                plan = ci.triggered(paths)
                self.assertEqual(plan, expected)
                selected = [key for key in plan if key == required]
                before = ci.assess(self.batch, [required], selected, [(self.batch, key, "pass") for key in selected])
                self.assertEqual(before["missing_selection"], [required])
                self.assertEqual(before["missing_events"], [required])
                self.assertEqual(before["status"], "selection_gap")
                local = ci.triggered(paths, regression=True)
                self.assertIn(required, local)
                # Compare the same required ID, not the raw number of groups in the route.
                selected = [key for key in local if key == required]
                after = ci.assess(self.batch, [required], selected, [(self.batch, key, "pass") for key in selected])
                self.assertEqual(after["status"], "observed")

    def test_root_glob_does_not_trigger_on_an_unrelated_nested_readme(self):
        self.assertFalse(ci.triggered(["experiments/independent/notes.md"]))
        for path in ["ROOT.md", ".github/workflows/design.yml", "docs/a/b.md",
                     "tools/anything", "experiments/pyramid/fixture"]:
            self.assertTrue(ci.triggered([path]))

    def test_same_count_wrong_id_or_duplicate(self):
        required = ["case-1", "case-2"]
        for other in ("case-3", "case-1"):
            observed = [(self.batch, key, "pass") for key in ("case-1", other)]
            wrong = ci.assess(self.batch, required, required, observed)
            self.assertEqual(wrong["status"], "event_gap")
            self.assertEqual(wrong["missing_events"], ["case-2"])
            self.assertEqual(wrong["unexpected_events"], [other])
            both = ci.assess(self.batch, required, ["case-1", other], observed)
            self.assertEqual(both["missing_selection"], ["case-2"])
            self.assertEqual(both["status"], "selection_gap")

    def test_stale_attempt_or_different_tree_cannot_fill_a_gap(self):
        batch = self.batch
        for stale in [replace(batch, tree="old-tree"), replace(batch, attempt="previous")]:
            receipt = ci.assess(batch, ["a"], ["a"], [(stale, "a", "pass")])
            self.assertEqual(receipt["status"], "wrong_run")
            self.assertEqual(receipt["observed"], [])
            self.assertEqual(receipt["missing_events"], ["a"])

    def test_incomplete_and_failed_checks_are_distinct(self):
        for state, outcome in (("skip", "incomplete"), ("unknown", "incomplete"), ("fail", "defect")):
            row = ci.assess(self.batch, ["a"], ["a"], [(self.batch, "a", state)])
            self.assertEqual(row["status"], outcome)
            self.assertTrue(row["reasons"])
        self.assertEqual(ci.assess(self.batch, ["a"], ["a"], [])["status"], "event_gap")
        self.assertEqual(ci.assess(self.batch, [], [], [])["status"], "no_source")

    def test_override_new_rule_and_lost_event_against_full_control(self):
        rows, _ = selective.trial()
        for step, target in [("override", "cli"), ("discover", "docs"), ("lost-event", "site")]:
            batch = replace(self.batch, attempt=step)
            for mode in ["git", "scoped"]:
                with self.subTest(step=step, mode=mode):
                    states = {"allow": "pass", "reject": "fail", "unknown": "unknown"}
                    selected = [project for label, project, policy, _, ran, _, _ in rows
                                if label == step and policy == mode and ran]
                    events = [(batch, project, states[result])
                              for label, project, policy, _, ran, result, _ in rows
                              if label == step and policy == mode and ran]
                    full = [result for label, project, policy, _, _, result, _ in rows
                            if label == step and policy == "full" and project == target]
                    self.assertEqual(full, ["reject"])
                    report = ci.assess(batch, [target], selected, events)
                    if mode == "git":
                        self.assertEqual(report["missing_selection"], [target])
                    else:
                        self.assertEqual(report["status"], "defect")
                        self.assertEqual(report["failed"], [target])

    def test_git_replay_does_not_infer_observations_from_trigger_paths(self):
        blobs = ("\n".join([ci.DESIGN_BLOB, ci.LOCAL_BLOB] * 2) + "\n").encode()
        for revision, path, key, reason in (
            (ci.GUI_REV, "experiments/independent/gui_issue_feed.py", "gui_regression", "path_not_triggered"),
            (ci.RUNTIME_REV, "unharness/runtime.py", "python_runtime", "not_in_workflow"),
        ):
            data = [revision.encode(), b"base", blobs, path.encode() + b"\0"]
            with patch.object(ci, "git", side_effect=data):
                replay = ci.inspect_revision(revision[:8])
            self.assertEqual(replay["required"], [key])
            self.assertEqual(replay["design"]["missing"], {key: reason})
            self.assertIn(key, replay["regression"]["planned"])
            self.assertEqual(replay["regression"]["missing"], {key: "no_record"})
            self.assertIsNone(replay["regression"]["observed"])
        with patch.object(ci, "git", side_effect=[b"head", b"base", b"changed-workflow"]):
            with self.assertRaises(ValueError):
                ci.inspect_revision("head", ["design"])

    @staticmethod
    def report(**groups):
        checkout = dict(state="passed", head="current", worktree_changes=False)
        return {"checks": dict(checkout=dict(checkout, snapshot="current"),
                               checkout_end=dict(state="passed"), **groups)}

    def test_default_design_needs_a_pinned_source_too(self):
        checks = self.report(design=dict(state="passed", exit_code=0))["checks"]
        del checks["checkout"]["snapshot"]
        del checks["checkout_end"]
        with self.assertRaisesRegex(ValueError, "unbound"):
            ci.local_events({"checks": checks}, "current")

    def test_regression_needs_both_snapshot_and_final_checkout(self):
        for change in ("old", "different", "drift", "incomplete"):
            report = self.report(gui_regression=dict(state="passed"))
            checks = report["checks"]
            if change == "old":
                del checks["checkout"]["snapshot"]
            elif change == "different":
                checks["checkout"]["snapshot"] = "other"
            elif change == "drift":
                checks["checkout_end"]["state"] = "unverified"
            else:
                del checks["checkout_end"]
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "unbound"):
                ci.local_events(report, "current")

    def test_pass_label_cannot_hide_a_missing_or_failed_execution(self):
        report = self.report(design=dict(state="passed", exit_code=1), cli=dict(state="passed"))
        self.assertEqual(ci.local_events(report, "current"), {"design": "unknown", "cli": "unknown"})

    def test_one_test_and_no_ids_cannot_prove_a_group(self):
        for name, (directory, pattern) in ci.REGRESSIONS.items():
            row = dict(state="passed", tests=1, skipped=0, exit_code=0,
                       directory=directory, pattern=pattern)
            with self.subTest(name=name):
                self.assertEqual(ci.local_events(self.report(**{name: row}), "current"), {name: "unknown"})

    def test_false_is_not_an_exit_code_or_a_skip_count(self):
        row = dict(state="passed", tests=1, skipped=False, exit_code=False,
                   directory="experiments/independent/", pattern="test_gui_*.py")
        self.assertEqual(ci.local_events(self.report(gui_regression=row), "current"),
                         {"gui_regression": "unknown"})

    def test_design_and_cli_require_matching_execution_evidence(self):
        design = dict(state="passed", exit_code=0)
        cli = dict(state="passed", exit_code=0, requests=3, launches=1)
        report = self.report(design=design, cli=cli)
        self.assertEqual(ci.local_events(report, "current"), {"design": "pass", "cli": "pass"})
        for key, value in (("exit_code", False), ("launches", True), ("launches", 2),
                           ("requests", 0), ("tests", 0), ("skipped", 1)):
            invalid = self.report(design=design, cli=dict(cli, **{key: value}))
            self.assertEqual(ci.local_events(invalid, "current"), {"design": "pass", "cli": "unknown"})

    def test_a_local_report_only_covers_its_own_groups(self):
        ids = ["test_gui.X.test_a", "test_gui.X.test_b"]
        expected = {"gui_regression": ids}
        gui = dict(state="passed", tests=2, skipped=0, exit_code=0, test_ids=ids[::-1],
                   directory="experiments/independent/", pattern="test_gui_*.py")
        report = self.report(gui_regression=gui)
        self.assertEqual(ci.local_events(report, "current", expected), {"gui_regression": "pass"})
        for key, value in (("skipped", 1), ("skipped", False), ("tests", 0), ("tests", True),
                           ("exit_code", 1), ("exit_code", False), ("pattern", "test_one.py"),
                           ("test_ids", ids[:1]), ("test_ids", [ids[0], ids[0]]),
                           ("test_ids", [ids[0], "test_gui.X.test_c"]), ("test_ids", [None, ids[1]])):
            broken = self.report(gui_regression=dict(gui, **{key: value}))
            self.assertEqual(ci.local_events(broken, "current", expected), {"gui_regression": "unknown"})
        self.assertEqual(ci.local_events(report, "current"), {"gui_regression": "unknown"})
        with self.assertRaises(ValueError):
            ci.local_events(report, "other", expected)
        report["checks"]["checkout"]["worktree_changes"] = True
        with self.assertRaises(ValueError):
            ci.local_events(report, "current", expected)

    def test_git_declarations_survive_removal_and_detect_new_ids_without_import(self):
        def tree(oid):
            return f"100644 blob {oid}\tunharness/test_runtime.py\0".encode()

        def body(suffix):
            return f"raise RuntimeError('never import')\nclass X:\n    def test_{suffix}(self): pass\n".encode()

        data = [tree("old"), body("a"), tree("new"), body("b")]
        with patch.object(ci, "git", side_effect=data):
            ids = ci.git_test_ids("base", "current")
        self.assertEqual(ids, {"python_runtime": ["test_runtime.X.test_a", "test_runtime.X.test_b"]})
        data = [tree("old"), body("a"), tree("new"), b"unreadable("]
        with patch.object(ci, "git", side_effect=data):
            self.assertNotIn("python_runtime", ci.git_test_ids("base", "current"))

    def test_local_receipts_match_the_frozen_declarations(self):
        ids = ["test_runtime.X.test_a", "test_runtime.X.test_b"]
        row = dict(state="passed", directory="unharness", pattern="test_*.py",
                   skipped=0, exit_code=0, tests=1, test_ids=ids[:1])
        blobs = ("\n".join([ci.DESIGN_BLOB, ci.LOCAL_BLOB, ci.DESIGN_BLOB, ci.SNAPSHOT_BLOB]) + "\n").encode()

        def replay():
            data = [b"current", b"base", blobs, b"unharness/runtime.py\0"]
            with patch.object(ci, "git", side_effect=data), patch.object(ci, "git_test_ids",
                    return_value={"python_runtime": ids}):
                result = ci.inspect_revision("current", ["python_runtime"], self.report(python_runtime=row))
            return result["regression"]["missing"]

        self.assertEqual(replay(), {"python_runtime": "unknown"})
        row.update(tests=2, test_ids=[ids[0], "test_runtime.X.test_c"])
        self.assertEqual(replay(), {"python_runtime": "unknown"})
        row.update(test_ids=ids)
        self.assertEqual(replay(), {})


if __name__ == "__main__":
    unittest.main()
