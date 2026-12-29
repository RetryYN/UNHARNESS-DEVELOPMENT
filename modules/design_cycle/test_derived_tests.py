"""Regression tests for the oracle, the candidate and the negative control."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import engine
from derived_tests import BOUNDARY_LIMIT, derive, specifications


class DerivedTests(unittest.TestCase):
    def test_fixed_expectations_and_stable_ids(self):
        for name, extra in (("unharness", 8), ("cms", 5), ("media", 8)):
            pack = engine.load_cartridge(name)
            before = deepcopy(pack)
            with patch("engine.decide", side_effect=AssertionError("oracle read the candidate")):
                frozen = specifications(pack)
            report = derive(pack)
            self.assertEqual(before, pack)
            self.assertEqual(report, json.loads(json.dumps(report)))
            self.assertEqual((report["mode"], report["matrix"], report["supplemental"]),
                             ("exhaustive", 256, extra))
            self.assertEqual(len({c["id"] for c in report["cases"]}), 256 + extra)
            self.assertEqual(report["passed"], 256 + extra)
            self.assertEqual(report["mismatches"], [])
            for case, observed in zip(frozen["cases"], report["cases"], strict=True):
                self.assertEqual(case, {key: observed[key] for key in case})
                if case["kind"] != "matrix":
                    self.assertEqual(case["expected"]["status"], "ready" if case["kind"] == "duplicate" else "hold")
            self.assertTrue(report["red"]["detected"])
            fail = next(c for c in report["cases"] if c["id"] == report["red"]["witness"])
            self.assertEqual((fail["expected"]["status"], fail["mutant"]["status"]), ("hold", "ready"))

    def test_return_missing_parent_to_acceptance_examples(self):
        pack = engine.load_cartridge("unharness")
        # Reconstruct the first revision's three examples, irrespective of later additions.
        pack["cases"] = [c for c in pack["cases"] if c["label"] in ("親子と枠", "子が生存中", "枠なし")]
        old = derive(pack)
        self.assertFalse(old["red"]["examplesDetected"])
        fail = next(c for c in old["cases"] if c["id"] == old["red"]["witness"])
        facts = [[f["kind"], f["key"]] for f in fail["input"]["evidence"]]
        self.assertEqual(facts, [["exit", "child"], ["slot", "reserved"]])
        pack["cases"].append(dict(label="親の終了が不明", facts=facts, expect="hold"))
        new = derive(pack)
        self.assertEqual(new["red"]["exampleFailures"], ["親の終了が不明"])
        self.assertEqual(new["cases"], old["cases"])

    def test_fallback_preserves_all_common_guards(self):
        pack = engine.load_cartridge("cms")
        cases = specifications(pack)["cases"]

        def outcome(*outages):
            return next(c["expected"] for c in cases if c["kind"] == "matrix"
                        and len(c["input"]["evidence"]) == 3 and set(c["input"]["unavailable"]) == set(outages))

        self.assertEqual(outcome("web"), {"status": "ready", "entry": "予約公開"})
        for key in ("origin", "permission", "version", "timer"):
            self.assertEqual(outcome("web", key), {"status": "hold", "entry": None})

    def test_candidate_regression_is_separate_from_intentional_mutation(self):
        pack = engine.load_cartridge("media")
        actual = engine.decide

        def stale_accepted(cartridge, target, revision, evidence, **kwargs):
            return actual(cartridge, target, revision, [dict(f, revision=revision) for f in evidence], **kwargs)

        with patch("engine.decide", side_effect=stale_accepted):
            result = derive(pack)
        self.assertEqual(result["mismatches"], [c["id"] for c in result["cases"] if c["kind"] == "late"])
        self.assertEqual(len(result["mismatches"]), 2)
        self.assertEqual(result["passed"], result["total"] - 2)

    def test_large_definition_is_sampled_and_a_single_required_key_can_be_challenged(self):
        pack = engine.load_cartridge("cms")
        pack["rules"][0].update(minimum=1, keys=["unlisted"] + [str(i) for i in range(150)])
        pack["common"].extend(f"edge{i}" for i in range(100))
        pack["labels"].update({k: k for k in pack["common"]})
        report = derive(pack)
        self.assertEqual(report["mode"], "boundary")
        self.assertEqual(report["matrix"], BOUNDARY_LIMIT)
        self.assertEqual(report["passed"], report["total"])
        self.assertTrue(report["red"]["detected"])
        self.assertIn("/unlisted-", report["red"]["witness"])


if __name__ == "__main__":
    unittest.main()
