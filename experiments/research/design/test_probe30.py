"""Verify that a single probe cannot use unselected design results."""
import unittest

import probe30 as study


class DecisionTest(unittest.TestCase):
    def test_only_selected_probe_can_change_plan(self):
        costs = {d: {"extra": 2, "ms": 5} for d in study.db.DESIGNS}
        costs["-"]["extra"] = 0
        errors = {d: [-2, 2] for d in study.OPTIONS}
        spec = study.target(costs, errors)
        plans = {"1/owner": dict(costs=costs, **spec)}
        grid = {"1": {d: {"owner": [5] * 5, "extra": 2} for d in costs}}
        original = study.revise(plans, grid)
        for d in study.OPTIONS:
            if d not in (spec["near"], spec["pivot"]):
                grid["1"][d]["owner"] = [1] * 5
        revised = study.revise(plans, grid)
        for strategy in ("none", "near", "pivot", "selective"):
            self.assertEqual(revised["1/owner"][strategy], original["1/owner"][strategy])
        self.assertNotEqual(original, revised)
        self.assertTrue(all(r["n"] == len(study.db.LIMITS)
                            for r in study.score(revised, grid).values()))
