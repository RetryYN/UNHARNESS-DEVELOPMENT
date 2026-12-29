import unittest
from unittest.mock import patch

import replay_schedule as model


def example(start, slow_static=True):
    jobs = {"C": [0, 1, 3, None], "P": [4, 6, 9, None],
            "S": [3, 4, 10 if slow_static else 7, None],
            "L": [11, 12, 23, 9], "NL": [11, 12, 14, None],
            "NW": [23, 25, 26, None], "A": [37, 39, 41, None]}
    for i, w in enumerate(model.WINDOWS):
        jobs[w] = [24, 25, 32+2*i, 6+2*i]
    return {k: [c+start, s+start, e+start, t] for k, (c, s, e, t) in jobs.items()}


class SchedulePrediction(unittest.TestCase):
    def test_dependency_gap_and_slack(self):
        self.assertEqual(model.replay(example(100)), 41)
        self.assertEqual(model.replay(example(100), 1), 42)
        self.assertEqual(model.replay(example(100, False), 1), 41)
        with self.assertRaises(ValueError):
            model.replay({**example(100), "A": [101, 102, 104, None]})

    def test_forecast_is_blind(self):
        reader = model.load
        def guarded(name):
            self.assertIn(name, ("before", "index"))
            return reader(name)
        with patch.object(model, "load", guarded):
            result = model.predict()
        self.assertEqual(result["n"], 5)
        self.assertEqual(result["fixed_s"]["dag"], 43)

    def test_id_and_cutoff(self):
        index = {"cut": 141, "runs": [[1, 100, "b"], [2, 141, "a"]]}
        with self.assertRaises(ValueError):
            model.cohort(index, [[1, example(100)]], True)
        with self.assertRaises(ValueError):
            model.cohort(index, [[2, example(100)]], True)

    def test_online_uses_only_completed_and_uses_post_values_unmodified(self):
        before = [(0, 1, example(0))]
        future = [(100, 2, example(100)), (141, 3, example(141)), (142, 4, example(142))]
        self.assertEqual(model.online(before, future),
                         [[2, 1, 42], [3, 1, 42], [4, 2, 41.5]])

    def test_metrics_and_missing_steps(self):
        self.assertEqual(model.direction(100, 95), "faster")
        self.assertEqual(model.direction(100, 105), "slower")
        self.assertEqual(model.evaluate(100, [100, 100], [120, 121])["within20_pct"], 50)
        stages = model.stages([(0, 1, example(0))])
        self.assertEqual(stages["win_excess"]["median_s"], 2)
        self.assertIsNone(stages["added"]["median_s"])

    def test_mock_scoring_without_observations(self):
        index = {"runs": [[n, n*100, str(n)] for n in range(4)], "cut": 100}
        ticket = {"fixed_s": {"unchanged": 41, "dag": 42}}
        data = {"index": index, "before": [[0, example(0)]], "forecast": ticket,
                "after": [[n, example(n*100)] for n in range(1, 4)]}
        with patch.object(model, "load", side_effect=data.__getitem__), \
             patch.object(model, "predict", return_value=ticket):
            result = model.score()
        self.assertEqual(result["fixed"]["dag"]["error_s"], 1)
        self.assertEqual(result["fixed"]["dag"]["per_run"]["direction_hit_pct"], 100)
