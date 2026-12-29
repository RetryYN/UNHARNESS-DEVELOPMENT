"""Offline comparisons. Here the independent verifier knows the expected outcomes."""
from dataclasses import replace
import unittest

from benchmarks import Evidence, Suite, Trial, score


class Benchmarks(unittest.TestCase):
    def setUp(self):
        self.suite = Suite("review", "sha1", "tools-a", "rubric-1", ("bug", "clean"), ("bug",), "tokens")
        self.bug = Trial.from_attempts("bug", True, 1100, [40, 30])
        self.clean = Trial("clean", False, 700, 20)
        self.proof = Evidence(self.suite, "agent-a.1", "model-2", 100, 200, True, (self.clean, self.bug))

    def evaluate(self, **changes):
        return score(self.suite, "agent-a.1", "model-2", replace(self.proof, **changes), 100)

    def test_optional_miss_and_retries_are_counted(self):
        result = self.evaluate()
        self.assertTrue(result.eligible)
        self.assertIsNone(result.reason)
        self.assertEqual((result.correct, result.total, result.accuracy), (1, 2, 0.5))
        self.assertEqual((result.elapsed_ms, result.usage, result.redos), (1800, 90, 1))
        self.assertEqual(self.evaluate(trials=(self.bug, self.clean)), result)

    def test_same_fraction_but_required_miss(self):
        result = self.evaluate(trials=(replace(self.clean, correct=True), replace(self.bug, correct=False)))
        self.assertEqual((result.eligible, result.reason, result.accuracy, result.usage), (False, "required", 0.5, 90))

    def test_new_stage_variant_or_measurement_unit_needs_own_evidence(self):
        for field in ("stage", "revision", "conditions", "version", "unit"):
            with self.subTest(field=field):
                self.assertEqual(self.evaluate(suite=replace(self.suite, **{field: "other"})).reason, "suite")
        for change in ({"required": ()}, {"cases": ("bug",)}):
            self.assertEqual(self.evaluate(suite=replace(self.suite, **change)).reason, "suite")

    def test_missing_wrong_or_unconfirmed_route_proof(self):
        self.assertEqual(score(self.suite, "agent-a.1", "model-2", None, 100).reason, "unmeasured")
        for change in ({"route_key": "agent-a.2"}, {"actual_model": "model-3"}, {"actual_model": None},
                       {"independent": 1}, {"independent": False}, {"judged_at": 101},
                       {"expires_at": 100}, {"expires_at": None}):
            with self.subTest(change=change):
                result = self.evaluate(**change)
                self.assertFalse(result.eligible)
                self.assertIsNone(result.accuracy)
        unknown = replace(self.proof, actual_model="unknown")
        self.assertFalse(score(self.suite, "agent-a.1", "unknown", unknown, 100).eligible)

    def test_omission_duplicate_and_substitution(self):
        for rows in ((), (self.bug,), (self.bug, self.bug), (self.bug, replace(self.clean, case="other")),
                     (self.bug, self.clean, self.bug)):
            self.assertEqual(self.evaluate(trials=rows).reason, "coverage")
        for change in ({"cases": ()}, {"cases": ("bug", "bug")}, {"required": ("missing",)}, {"unit": ""}):
            suite = replace(self.suite, **change)
            self.assertEqual(score(suite, "x", "y", None, 100).reason, "invalid-suite")

    def test_no_imputed_measurements(self):
        for field, value in (("usage", None), ("usage", True), ("elapsed_ms", -1), ("redos", None), ("correct", 1)):
            self.assertEqual(self.evaluate(trials=(self.bug, replace(self.clean, **{field: value}))).reason,
                             "measurement")
        for attempts in (None, [], [0, None, 1], [-1, 1], [1, True]):
            t = Trial.from_attempts("bug", True, 1000, attempts)
            self.assertIsNone(self.evaluate(trials=(t, self.clean)).usage)
        zero = Trial.from_attempts("bug", True, 0, [0])
        self.assertEqual(self.evaluate(trials=(zero, self.clean)).usage, 20)
