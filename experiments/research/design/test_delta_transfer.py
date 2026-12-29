import unittest
from unittest.mock import patch

import delta_model as model
import delta_score as scoring
from delta_work import runs, load
import delta_overlap
import score_overlap


class DeltaTransfer(unittest.TestCase):
    def test_directions_and_small_changes(self):
        self.assertEqual(scoring.direction(100,5), 1)
        self.assertEqual(scoring.direction(100,-5), -1)
        self.assertIsNone(scoring.compare(100,0,100,104)["amount_pct"])
        rows = [scoring.compare(100,8,100,90), scoring.compare(100,8,100,110),
                scoring.compare(100,8,100,101)]
        stats = scoring.summarize(rows)
        self.assertEqual((stats["correct"], stats["reversed"], stats["saved"]), (1,1,1))
        self.assertEqual(stats["shorter"], dict(n=1,within20=1,median_pct=20))
        self.assertEqual(stats["moved"]["n"], 2)

    def test_parallel_tail_and_allocation(self):
        self.assertEqual(model.event_cost([7,4,1], {1:1,2:2,3:3}), 12)
        self.assertEqual(model.allocate({0:2,1:1,2:9}, 2, "long"), [[2],[0,1]])
        self.assertEqual(len(set(map(tuple, model.PAIRS))),17)
        self.assertEqual(len(delta_overlap.DIRECT),4)

    def test_frozen_no_outcome_reads(self):
        def checked(filename):
            self.assertIn(filename, {"pr-index.json","pr-before.json","serial.json",
                                     "factors"})
            return load(filename)
        with patch.object(model,"load",checked):
            self.assertEqual(model.forecast(), load("forecast.json"))
        def previous_only(name):
            self.assertIn(name, {"forecast.json", "serial.json", "results.json"})
            return load(name)
        with patch.object(delta_overlap,"load",previous_only):
            self.assertEqual(delta_overlap.predict(), load("overlap-forecast.json"))

    def test_single_correction_only_when_same_width(self):
        for spec in load("forecast.json")["systems"].values():
            preds = spec["predicted_ms"]
            self.assertEqual(preds["hybrid"][:8], preds["scaled"][:8])
            self.assertEqual(preds["hybrid"][8:], preds["raw"][8:])
            self.assertEqual(preds["original"][8:], preds["raw"][8:])

    def test_wrong_execution_and_timestamps(self):
        before = load("pr-before.json")
        with self.assertRaises(ValueError):
            model.validate_pr("before", before[:-1])
        next(j for i,j in before if isinstance(j,dict))["W"][1] = 0
        with self.assertRaises(ValueError):
            model.validate_pr("before", before)
        with self.assertRaises(ValueError):
            scoring.observed(load("forecast.json"), [])
        rows = runs(load("overlap-forecast.json"))
        rows[0][-1][0][0][0] = 100
        with self.assertRaises(ValueError):
            score_overlap.collect(load("overlap-forecast.json"), rows)


class Systems(unittest.TestCase):
    def test_coverage(self):
        cases = scoring.score()
        self.assertEqual(cases["schedule"]["n"], 4)
        self.assertEqual(len(score_overlap.score()), 3)
