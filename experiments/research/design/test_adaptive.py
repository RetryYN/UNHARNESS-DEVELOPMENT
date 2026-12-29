"""Check isolation, procurement budgets, decision rules and scoring without ML imports."""
import unittest
from unittest.mock import patch

import adaptive as model
import adaptive_score as audit


class MeasurementPlan(unittest.TestCase):
    def setUp(self):
        self.keys = [format(i, "08b") for i in range(192)]

    def test_fixed_holdout(self):
        a = model.split("rise8", self.keys, 0)
        b = model.split("rise8", self.keys[::-1], 1)
        self.assertEqual(a[0], b[0])
        self.assertEqual(a[3][:12], b[3][:12])
        self.assertEqual([len(s) for s in a], [38, 24, 24, 24, 82])
        self.assertCountEqual(sum(a, []), self.keys)
        self.assertNotEqual(a[1], b[1])

    def test_measurement_priority(self):
        pool = ["100", "110", "111"]
        self.assertEqual(model.request("distance", {"000": 1}, pool, 1), ["111"])
        votes = {"100": [3, 4], "110": [1, 3], "111": [1, 1]}
        with patch.object(model, "predict", return_value=votes):
            self.assertEqual(model.request("disagreement", {"000": 1}, pool, 1), ["110"])
        with self.assertRaises(ValueError):
            model.request("random", {"100": 1}, pool, 1)

    def test_replay_leaves_holdout_unread(self):
        test, valid, cal, start, _ = model.split("rise8", self.keys, 0)
        seen = []
        def fake(train, queries):
            self.assertTrue(set(train).isdisjoint(test))
            self.assertTrue(set(train).isdisjoint(queries))
            seen.append(len(train))
            return {k: [1.0]*4 for k in queries}
        records = {k: "unseen" if k in test else "1" for k in self.keys}
        with patch.object(model, "predict", side_effect=fake):
            plans = model.run("rise8", records, 0)
        self.assertEqual(seen, [48,72,96]*2 + [24,32,40,48,72,96])
        for plan in plans.values():
            self.assertCountEqual(plan["rows"], test)
            batches = sum(plan["batches"], [])
            self.assertEqual(len(set(batches)), 24)
            self.assertTrue(set(batches).isdisjoint(test+valid+cal+start))

    def test_gain_selection(self):
        self.assertEqual(model.gain(110, 100, 1), model.gain(90, 100, -1))
        self.assertTrue(model.hit(.12, .10))
        self.assertFalse(model.hit(.04, .04))
        self.assertEqual(model.choose([(.1, [.01, .11, .25, .20])]), 1)
        self.assertEqual(model.choose([(.0, [.02, .03, .01, .07])]), 2)

    def test_calibration(self):
        self.assertEqual(model.radius(list(range(1,25))), 23)
        with self.assertRaises(ValueError):
            model.radius([.01])
        self.assertEqual(model.decide(.3,.03), "quote")
        self.assertEqual(model.decide(.3,.06), "direction")
        self.assertEqual(model.decide(.03,.03), "measure")
        self.assertEqual(model.decide(-.2,.05), "skip")

    def test_check_cost_not_scored_as_success(self):
        plan = dict(model="linear", radius=.02,
                    rows={"a": ["b", [.04]*4, "measure", [.04]*4],
                          "c": ["b", [.0]*4, "skip", [.0]*4]})
        pairs, c = audit.audit("rise8", plan, {"a":110,"b":100,"c":110}, 0)
        self.assertEqual((c["errors"], c["measure"], c["miss"]), (2,1,1))
        self.assertEqual(audit.metrics(pairs["auto"])["within20"], 0)
