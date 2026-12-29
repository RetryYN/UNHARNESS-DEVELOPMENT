"""Offline queue checks on synthetic fork/join timelines."""
from copy import deepcopy
import unittest

import ext_trace as model
import ext_trace_score as scoring


class Trace(unittest.TestCase):
    def setUp(self):
        def wave(n, width):
            return [[[i * width + 1, (i + 1) * width] for i in range(n)] for _ in "AB"]
        before = {k: {"keep": [wave(len(seq), 10)] * 7} for k, seq in model.CASES.items()}
        self.lock = dict(before=before, prediction=model.forecast(before, self.oracle))
        self.runs = {k: {p: [wave(len(seq), 10 if p != "AB" else 5)] * 11
                         for p in model.PLANS} for k, seq in model.CASES.items()}

    @staticmethod
    def oracle(ends, cuts):
        return max(t - step for t, step in zip(ends,cuts))

    def test_queue_crosses_requests(self):
        spans = [[[1,10],[11,20]],[[1,4],[5,8]]]
        result = model.predict_wave(spans,2,"A",self.oracle)
        self.assertEqual(result["existing"],7.5)
        self.assertEqual(result["parallel"],7.5)
        self.assertEqual(result["queue"],6)
        other = model.predict_wave(spans,2,"B",self.oracle)
        self.assertEqual(set(other.values()),{15})

    def test_bad_clock_and_hash(self):
        with self.assertRaises(ValueError):
            model.pairs([[[1,3],[2,4]],[[1,2],[3,5]]],2)
        data = deepcopy(self.lock)
        data["prediction"]["largeA-4"]["parallel"]["ns"]["B"] += 1
        with self.assertRaises(ValueError):
            scoring.verify(data)

    def test_goal_and_cost(self):
        cost = {"keep":0,"A":30,"B":40,"AB":70}
        self.assertEqual(model.choose({"keep":100,"A":70,"B":40,"AB":10},cost),"A")
        self.assertIsNone(model.choose({"keep":100,"A":75,"B":80,"AB":71},cost))

    def test_synthetic(self):
        result = scoring.report(self.lock, self.runs)
        self.assertEqual(result["single"]["existing"],result["single"]["queue"])
        self.assertEqual(result["all"]["parallel"],result["all"]["existing"])
        self.assertEqual(result["all"]["queue"]["changes"],42)
