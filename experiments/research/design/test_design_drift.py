import unittest
from unittest.mock import patch

import design_drift as drift
from design_trial import load


class ExistingTimeControls(unittest.TestCase):
    def test_boundary_excludes_equal_second_and_ongoing(self):
        events = [(t, t, {"A": [t, t, end]}) for t, end in
                  [(1, 3), (2, 5), (3, 6), (4, 24), (5, 21), (21, 23), (22, 24), (23, 25)]]
        result = drift.placebo(events, [1, 2, 3, 4, 5, 21, 22, 23, 24, 25])
        self.assertEqual(result["cut"], 21)
        self.assertEqual((result["overlap"], result["n"]), (2, [3, 3]))
        self.assertEqual(result["elapsed"]["before"], 3)
        self.assertNotIn("elapsed", drift.placebo(events[:5], [1, 21]))

    def test_candidate_inputs_never_read_after_outcomes(self):
        def guarded(name):
            self.assertIn(name, {"before.json", "design.json"})
            return load(name)
        with patch.object(drift, "load", guarded):
            recent, _, _ = drift.candidates()
        self.assertNotIn("node", recent)
        self.assertEqual(recent["branch"], 68)

    def test_parallel_slow_worker_can_switch_and_aggregation_gap_survives(self):
        jobs = {"L": [0, 1, 8], "W": [1, 2, 10], "NL": [0, 1, 2], "NW": [0, 2, 3],
                "A": [12, 15, 20]}
        self.assertEqual(drift.elapsed(jobs, {}, {}), 20)
        self.assertEqual(drift.elapsed(jobs, {"L": -3}, {}), 20)
        self.assertEqual(drift.elapsed(jobs, {"W": -4}, {"A": 1}), 16)
        with self.assertRaises(ValueError):
            drift.elapsed({**jobs, "W2": [0, 2, 4]}, {}, {})
        with self.assertRaises(ValueError):
            drift.elapsed(jobs, {"W": -12}, {})


class Report(unittest.TestCase):
    def test_controls(self):
        report = drift.report()
        self.assertIn("branch", report["posthoc"])
        self.assertEqual(len(report["between_versions"]["cases"]), 5)
