import unittest
from unittest.mock import patch

import replay_lab as lab
import replay_model as model
import replay_score as scoring


class ReplayLab(unittest.TestCase):
    def test_duplicate_overhead_and_balanced_assignment(self):
        weights = dict.fromkeys(lab.WORK, 1)
        weights[lab.WORK[-1]] = 20
        groups = model.split(weights, 2, True)
        self.assertEqual(groups[0], [lab.WORK[-1]])
        self.assertEqual(groups[1], lab.WORK[:-1])
        with self.assertRaises(ValueError):
            model.split(weights, 0, False)
        sample = [0, 5, 4, 4, {"a":[1, 1, 1], "b":[1, 3, 3]}]
        plan = {"gate":False, "jobs":[["a"],["b"]], "slots":2, "cores":2}
        self.assertEqual(model.estimate(plan, sample, "full"), (4,6,0))
        self.assertEqual(model.estimate(plan, sample, "no_setup"), (3,4,0))

    def test_slots_and_cores_are_distinct(self):
        self.assertEqual(model.simulate([1, 3], 1, 2, False), (4,4,1))
        self.assertEqual(model.simulate([1, 3], 2, 1, False), (4,6,0))
        self.assertEqual(model.simulate([1, 3], 2, 2, False), (3,4,0))
        self.assertEqual(model.simulate([1, 3], 2, 2, True), (4,4,0))
        self.assertEqual(model.simulate([2, 2, 1], 2, 1, False), (5,9,4))
        with self.assertRaises(ValueError):
            model.simulate([1], 0, 1, False)

    def test_baseline_and_ties(self):
        actual = {"a":100, "b":90, "c":94}
        preds = {"a":120, "b":112, "c":112}
        score = scoring.compare(preds, actual, [("a","b"), ("b","c")])
        self.assertEqual((score["correct"], score["within20"], score["moved"]), (2,1,1))
        self.assertEqual(score["median_error_pct"], 20)
        self.assertEqual(scoring.directions(100, 105), -1)

    def test_counts_and_timestamps(self):
        plan = dict(gate=True, slots=1, jobs=[["a"],["b"]])
        rows = [[0,2,1,1,{"a":[1,1,1]}],[2,4,1,1,{"b":[2,1,1]}]]
        self.assertEqual(scoring.metrics(plan, rows, {"a":1, "b":2}), [4,4,0,2,2])
        with self.assertRaises(ValueError):
            scoring.metrics(plan, rows, {"a":1, "b":1})
        rows[1][0] = 1
        for gate in (True, False):
            with self.assertRaises(ValueError):
                scoring.metrics(dict(plan, gate=gate), rows, {"a":1, "b":2})

    def test_no_outcomes_and_no_missing_trial(self):
        def only_prior(name):
            self.assertEqual(name, "calibration")
            return lab.read(name)
        with patch.object(model, "read", only_prior):
            ticket = model.forecast()
        self.assertEqual(ticket, lab.read("lab-forecast"))
        for v in ticket["plans"].values():
            self.assertEqual(sorted(sum(v["jobs"], [])), sorted(lab.MODULES))
        with self.assertRaises(ValueError):
            scoring.panel(ticket, [])


class Synthetic(unittest.TestCase):
    def test_gate_and_serial(self):
        results = scoring.score()["medians"]
        self.assertGreater(results["gate1"][0], results["one"][0])
        self.assertLess(results["one"][0], results["serial"][0])
