import unittest
from unittest.mock import patch

import design_trial as model
from design_score import direction, evaluate, score, summary


class FrozenDesign(unittest.TestCase):
    def test_forecast_does_not_open_results(self):
        original = model.load
        def guarded(name):
            self.assertIn(name, {"before.json", "design.json"})
            return original(name)
        with patch.object(model, "load", guarded):
            self.assertEqual(model.freeze(), original("forecast.json"))

    def test_no_intersection_or_same_second(self):
        d = {"cut": 10, "before": {"runs": [[1, 1, "x"]], "blob": "a"},
             "after": {"runs": [[2, 10, "y"]], "blob": "b"}}
        model.validate_design({"example": d})
        with self.assertRaises(ValueError):
            model.validate_design({"one": d, "two": d})
        with self.assertRaises(ValueError):
            model.panel(d, [[1, "ok", {"A": [1, 2, 10, {}]}]], "before")
        with self.assertRaises(ValueError):
            model.panel(d, [[2, "empty"]], "before")
        with self.assertRaises(ValueError):
            model.panel(d, [[1, "ok", {"A": [1, 8, 7, {}]}]], "before")

    def test_missing_runs_never_turn_into_instant_success(self):
        self.assertEqual(model.predict("shard", []), {"n": 0})
        self.assertEqual(model.predict("node", [{}, {}]), {"n": 2})
        self.assertEqual(model.panel({"after":{"runs":[[3, 10, "z"]]}},
                                     [[3, "not_green"]], "after"), [])

    def test_parallel_work_and_critical_path(self):
        jobs = {"L": [0, 2, 42, {}], "W": [0, 1, 101, {"test": 90}],
                "NL": [0, 2, 12, {}], "NW": [0, 4, 24, {}], "A": [101, 103, 108, {}]}
        self.assertEqual(model.metrics(jobs), (108, 175))
        self.assertEqual(model.windows([jobs], 3), [49, 195])
        self.assertEqual(model.windows([jobs], 4), [49, 205])

    def test_band_boundary_and_zero(self):
        self.assertEqual([direction(v) for v in (-5, -4.99, 0, 4.99, 5)], [-1,0,0,0,1])
        self.assertIsNone(score(100, 90, 100)["amount_pct"])
        self.assertEqual(score(100, 124, 120)["amount_pct"], 20)
        self.assertEqual(score(100, 120, 80)["amount_pct"], 200)
        self.assertIsNone(summary([])["weighted_pct"])

    def test_order_penalizes_ties(self):
        data = [score(100, 90, 70), score(100, 92, 80), score(100, 130, 130)]
        stats = summary(data)
        self.assertEqual((stats["pairs"], stats["ties"], stats["correct_order"]), (3, 1, 2))

    def test_altered_ticket_rejected(self):
        with patch("design_score.load", return_value={}):
            with self.assertRaisesRegex(ValueError, "ticket"):
                evaluate()


    def test_frozen_design_cannot_share_an_execution_or_head(self):
        selected = [row for c in model.load("design.json").values()
                    for side in ("before", "after") for row in c[side]["runs"]]
        self.assertEqual(len(selected), 70)
        for col in (0, 2):
            self.assertEqual(len({r[col] for r in selected}), len(selected))

class Reports(unittest.TestCase):
    def test_cohort_counts(self):
        from design_review import review
        self.assertEqual(len(evaluate()["cases"]), 5)
        self.assertEqual(len(review()["leave_one_out"]), 5)
