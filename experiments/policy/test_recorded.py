"""Verify the four isolated decisions before comparing any optional policy engine."""
import json
from pathlib import Path
import sys
import unittest

import compare

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "independent"))
import test_pr_check as source


class RecordedCases(unittest.TestCase):
    def test_synthetic_cases(self):
        results = {}

        def judge(name, repo, snapshot, expected):
            report = source.check.inspect(repo, snapshot)
            self.assertEqual(len(report["pulls"]), 1)
            self.assertIs(report["pulls"][0]["ready"], expected, name)
            self.assertEqual(len(compare.facts(source.check, repo, snapshot, report)), 1)
            results[name] = expected

        data = json.loads((HERE / "recorded.json").read_text("utf8"))
        compare.replay_recorded(data, source, judge)
        self.assertEqual(results, {"synthetic: draft": False, "synthetic: ready": True,
                                   "synthetic: no run": False, "synthetic: author review": False})

    def test_incomplete_writer_table_never_supplies_a_merge_grant(self):
        fixture = source.Synthetic()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        paired = fixture.paired_inputs()
        known = paired["writers"]["2"]
        for writers, ready in [(["openai"], [False, False]), ("invalid", [False, False]),
                               ({"1": ["openai"], "2": known}, [False, True])]:
            with self.subTest(writers=writers):
                inputs = paired | {"writers": writers}
                report = source.check.inspect(fixture.repo, inputs)
                self.assertEqual([row["ready"] for row in report["pulls"]], ready)
                converted = compare.facts(source.check, fixture.repo, inputs, report)
                self.assertEqual(converted[1]["writers"], {"complete": False, "families": []})
                self.assertEqual(converted[2]["writers"], known if ready[1] else converted[1]["writers"])

    def test_hosted_identity_preserves_types_before_conversion(self):
        fixture = source.Synthetic()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        data = fixture.paired_inputs()
        pull = data["pulls"][1]
        original, = pull["checks"]
        good = original | {"details": {"count": 1}}
        changed = good | {"details": {"count": True}}
        pull["checks"] = [good, changed]
        self.assertIsNotNone(compare.reordered(data))
        pull["checks"] = [good, dict(reversed(good.items())), changed]
        report = source.check.inspect(fixture.repo, data)
        converted = compare.facts(source.check, fixture.repo, data, report)[2]
        suite = next(s for s in converted["suites"] if s["path"] == "tools/test_a.py")
        first, same, other = suite["hosted"]
        self.assertEqual(first["record"], same["record"])
        self.assertNotEqual(first["record"], other["record"])

    def test_other_head_cannot_supply_a_result_or_break_the_fact_schema(self):
        fixture = source.Synthetic()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        data = fixture.paired_inputs()
        pull = data["pulls"][1]
        good, = pull["checks"]
        old = good | {"head": fixture.base, "env": {"os": [None]}, "steps": {"tools": {"conclusion": True}}}
        pull["checks"] = [old, good]
        report = source.check.inspect(fixture.repo, data)
        converted = compare.facts(source.check, fixture.repo, data, report)[2]
        suite = next(s for s in converted["suites"] if s["path"] == "tools/test_a.py")
        past, current = suite["hosted"]
        self.assertIs(past["same_head"], False)
        self.assertEqual((past["os"], past["conclusion"]), ("unknown", "unavailable"))
        self.assertIs(current["same_head"], True)
        self.assertEqual((current["os"], current["conclusion"]), ("Linux", "success"))

    def test_invalid_fixture(self):
        with self.assertRaises(ValueError):
            compare.replay_recorded({"fixture": "other"}, source, self.fail)
        with self.assertRaises(ValueError):
            compare.replay_recorded({"fixture": "independent.synthetic.v1", "cases": []}, source, self.fail)


if __name__ == "__main__":
    unittest.main()
