"""No CMS source, CI logs or parser installation needed for these negative controls."""
import unittest

from cms_registry import CHECKOUT, compare_group, group_for, log_rows


def result(*names, skip=0):
    return {"tests": len(names), "pass": len(names)-skip, "fail": 0,
            "cancelled": 0, "todo": 0, "suites": 0, "skipped": skip}


class Registry(unittest.TestCase):
    def setUp(self):
        self.spec = [dict(path=n, names=[n], suite=False) for n in ("a", "b")]
        self.passed = [(("a",), "pass"), (("b",), "pass")]

    def test_joint_omission(self):
        r = compare_group("pipeline", self.spec, ["a"], self.passed[:1], result("a"))
        self.assertEqual((r["status"], r["missing"]), ("selection_gap", 1))

    def test_same_count_other_id_or_redaction(self):
        for alternate in ("other", "***", "a"):
            r = compare_group("plugin", self.spec, ["a", "b"],
                              [self.passed[0], ((alternate,), "pass")], result("a", alternate))
            self.assertEqual((r["status"], r["missing"], r["unexpected"]), ("event_gap", 1, 1))

    def test_skipped_not_pass_and_totals_checked(self):
        events = [self.passed[0], (("b",), "skip")]
        r = compare_group("pipeline", self.spec, ["a", "b"], events, result("a", "b", skip=1))
        self.assertEqual((r["status"], r["named_pass"]), ("incomplete", 1))
        with self.assertRaises(ValueError):
            compare_group("pipeline", self.spec, ["a", "b"], events, result("a", "b"))

    def test_nested_titles_and_job_identity(self):
        log = "\n".join("time "+s for s in [
            "Working directory is '/tmp/test root'", "git log -1 --format=%H", CHECKOUT,
            "node: v24.15.0", "##[group]Run npm test -- pipeline", "▶ parent",
            "  ✔ nested (1ms)", "✔ parent (2ms)", "##[group]Run npm test -- plugin",
            "﹣ nested (0.1ms) # SKIP"])
        rows, _ = log_rows(log)
        self.assertEqual(rows["pipeline"], [(("parent", "nested"), "pass"), (("parent",), "pass")])
        self.assertEqual(rows["plugin"], [(("nested",), "skip")])
        for changed in [log.replace(CHECKOUT, "other"), log.replace("24.15.0", "24.15.1")]:
            with self.assertRaises(ValueError):
                log_rows(changed)

    def test_partition(self):
        self.assertEqual(group_for("pipeline/test/sample.test.ts"), "pipeline")
        self.assertEqual(group_for("packages/example/test/sample.test.ts"), "plugin")
        self.assertEqual(group_for("packages/example-addon/test/type_names.test.ts"), "installed")
        self.assertEqual(group_for("scripts/run_cms_tests.test.mjs"), "runner")
