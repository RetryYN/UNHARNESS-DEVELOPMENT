"""Check receipts and sample shapes. No assertion depends on how fast this machine is."""
import unittest
from unittest.mock import patch

import measure


class LocalReceiver(unittest.TestCase):
    def test_complete_plans_run_and_an_open_question_stays_held(self):
        result = measure.exercise()
        self.assertGreater(result["plans"] - len(result["final_holds"]), 5)
        for name, response in result["final_holds"]:
            self.assertEqual(response, dict(state="held", reason="review_question"))
            self.assertIn(name, result["initial_reviews"])

    def test_a_changed_target_is_reported_as_held(self):
        name, plan = next(row for row in measure.plans() if "test" in row[1]["steps"])
        with patch.object(measure.r, "baseline", side_effect=["old", "new", "new"]):
            result = measure.exercise([(name, plan)])
        self.assertEqual(result["final_holds"], [[name, dict(state="held", reason="target_changed")]])

    def test_benchmark_launches_a_controlled_request_once(self):
        popen, starts = measure.subprocess.Popen, []

        def record(*args, **kwargs):
            starts.append(args)
            return popen(*args, **kwargs)

        with patch.object(measure.subprocess, "Popen", side_effect=record):
            result = measure.benchmark(1)
        self.assertEqual(len(starts), 6)  # Two rounds: two direct launches and one controlled launch each.
        self.assertEqual({k: len(v) for k, v in result["samples_ms"][0].items()}, dict(direct=2, controlled=2))
        with self.assertRaises(ValueError):
            measure.benchmark(0)


if __name__ == "__main__":
    unittest.main()
