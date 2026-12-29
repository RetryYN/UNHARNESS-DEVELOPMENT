import unittest
from unittest.mock import patch

from replay_lab import read
import replay_allocation as model
import score_allocation as scorer


class AlternativeAllocations(unittest.TestCase):
    def test_whole_partitions_held_out_and_models_fixed(self):
        def guard(name):
            self.assertIn(name, {"lab-forecast", "lab-results", "calibration"})
            return read(name)
        with patch.object(model, "read", guard):
            ticket = model.predict()
        self.assertEqual(ticket, read("allocation-forecast"))
        ids = lambda data: {model.fingerprint(p["jobs"]) for p in data["plans"].values()}
        self.assertEqual(len(ids(ticket)), 12)
        self.assertTrue(ids(ticket).isdisjoint(ids(read("lab-forecast"))))
        self.assertEqual(len(set(tuple(t) for t in ticket["pairs"])), 17)
        with self.assertRaises(ValueError):
            scorer.measurements(ticket, [])

    def test_selection_delay_and_change_are_separate(self):
        out = scorer.report({"a":3, "b":2}, {"a":[3]*5, "b":[6]*5}, [["a","b"]])
        self.assertEqual(out["selection"], "b")
        self.assertEqual(out["cost_pct"], 100)
        self.assertEqual(out["primary"]["correct"], 0)

    def test_synthetic_evidence(self):
        results = scorer.score()
        self.assertEqual(len(results["medians"]), 12)
        self.assertEqual(set(results["totals"]), {"elapsed", "runner"})
