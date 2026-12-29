"""Regression checks for the frozen, optional single-worker trials. No timed runs."""
import unittest
from unittest.mock import patch

import serial_field
import serial_lab as lab
import serial_predict as predict
import serial_score as score


class SerialTest(unittest.TestCase):
    def test_prediction_inputs_exclude_results(self):
        def restricted(name):
            self.assertIn(name,{"design.json","briefs.json","inferred.json","pilot.json"})
            return lab.load(name)
        with patch.object(predict,"load",restricted):
            self.assertEqual(predict.predict(),lab.load("forecast.json"))

    def test_disjoint_fixtures(self):
        for groups in lab.SETS.values():
            self.assertEqual(list(map(len,groups)),[4,9,8])
            self.assertEqual(len({pair for group in groups for pair in group}),21)
        lab.validate(lab.load("pilot.json")["before"],"test",5,True)
        with self.assertRaises(ValueError):
            lab.validate(lab.load("runs.json"),"test",5,True)

    def test_inputs_and_inference(self):
        docs = lab.load("design.json")
        self.assertEqual(predict.examples(),docs)
        self.assertEqual(predict.decode(docs),lab.load("inferred.json"))
        self.assertEqual(len(predict.decode(docs)),32)
        docs[0]["cases"][0]["expect"] = "unrelated"
        self.assertEqual(predict.decode(docs),lab.load("inferred.json"))
        docs[0]["cases"][0]["action"] = "件数は不明"
        with self.assertRaises(ValueError):
            predict.decode(docs)


    def test_threshold_is_relative_to_realized_saving(self):
        self.assertTrue(predict.confident(100,24,20,30))
        self.assertFalse(predict.confident(100,24,19.99,30))
        self.assertFalse(predict.confident(100,24,20,30.01))
        self.assertFalse(predict.confident(100,4,4,4))

    def test_reject_truncated_reordered_and_bad_times(self):
        data = lab.load("runs.json")
        rows = data["N1"]
        last = rows.pop()
        with self.assertRaises(ValueError):
            lab.validate(data,"test",9)
        rows.append(last)
        last.reverse()
        with self.assertRaises(ValueError):
            lab.validate(data,"test",9)
        last.reverse()
        last[0][1] = -42
        with self.assertRaises(ValueError):
            lab.validate(data,"test",9)

    def test_regret_keeps_no_change(self):
        r = score.selection_summary([score.select([10,6,11],0),score.select([10,11,13],1)])
        self.assertEqual((r["longer"],r["missed"],r["chosen"]),(1,1,1))
        self.assertAlmostEqual(r["worst_regret_pct"],100*4/6)


class SyntheticTrials(unittest.TestCase):
    def test_selected_alternatives(self):
        prediction = predict.predict()
        for row in prediction["tickets"].values():
            self.assertEqual(sorted(row["rank"]), [0,1,2])
            for entry in row["estimates"]:
                self.assertAlmostEqual((entry["low"]+entry["high"])/2, entry["model"])
        scored = score.score()
        self.assertEqual(scored["formats"]["same"], 32)
        self.assertEqual(len(serial_field.score()["rows"]), len(serial_field.GROUPS))
