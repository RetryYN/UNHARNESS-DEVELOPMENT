"""Replay-only tests. Normal checks never run the timed service."""
import unittest

import speed27 as model
import speed27_score as scoring
from speed27_trial import batch
from speed27_sensitivity import ideal_ms


class Speed27(unittest.TestCase):
    def test_virtual_clock(self):
        block = {case: {str(n): [[24000000, int(delay * 4000000 / n)]] * count
                        for n in model.CALLS}
                 for case, (count, _, delay) in model.CASES.items()}
        result = model.predict([block] * model.BLOCKS, True)
        self.assertEqual(result["single-9"]["gain_pct"]["2"], 50)
        self.assertEqual(result["single-18"]["gain_pct"]["2"], 25)
        self.assertEqual(result["single-30"]["gain_pct"]["2"], 0)

    def test_guard_and_choices(self):
        with self.assertRaises(ValueError):
            model.original([1, 2, 3, 4], 2)
        with self.assertRaises(ValueError):
            model.latency([[4, 5]], 2)
        self.assertEqual(scoring.choice({"3": 15, "2": 25}), 3)
        self.assertEqual(scoring.choice({"3": 14, "2": 14}), 4)
        self.assertEqual(scoring.choice({"3": 14, "2": 15}), 2)

    def test_denominator(self):
        actual = {"a": {"gain_pct": {"3": -5, "2": 5}}}
        forecasts = {"a": {"gain_pct": {"3": 30, "2": 4}}}
        score = scoring.score(forecasts, actual, "gain_pct", ["a"])
        self.assertEqual((score["improved"], score["within20"]), (1, 1))
        self.assertEqual(score["correct_choice"], 0)

    def test_batch(self):
        keys = (1, 2, 3, 4)
        self.assertEqual(batch(keys, 4), model.original(keys, 4))
        self.assertEqual(batch(keys, 3), [(1, 2), (3,), (4,)])
        self.assertEqual(batch(keys, 2), [(1, 2), (3, 4)])

    def test_fifo(self):
        self.assertEqual(ideal_ms("single-9", 4), 24)
        self.assertEqual(ideal_ms("single-30", 2), 30)
        self.assertEqual(ideal_ms("held-9", 4), 38)
        self.assertEqual(ideal_ms("yield-9", 4), 48)
