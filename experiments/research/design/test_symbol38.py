"""Selection and reproducibility checks independent of the optional ML stack."""
from collections import Counter
import unittest

import symbol38 as model
from symbol38_score import evaluate
from symbol38_units import allowed, margin


class SymbolicTests(unittest.TestCase):
    def test_human_types_only(self):
        self.assertEqual(allowed(["cells", "pre", "numCore", "post"]), [(1, 3)])
        self.assertEqual(allowed(["cells", "numCore", "pre", "other"]), [])

    def test_margin_boundary(self):
        for n, expected in ((9, "base"), (10, "base"), (11, "base"), (12, "new")):
            self.assertEqual(margin("base", "new", {"base":10, "new":n}), expected)


    def test_covers_any_axis_pair(self):
        candidates = list(model.candidates([2, 5, 8]))
        self.assertEqual(len(set(candidates)), 60)
        self.assertEqual(Counter(x[:2] for x in candidates), {(2,5):20,(2,8):20,(5,8):20})
        self.assertEqual({x[2] for x in candidates}, set(model.OPS))

    def test_validation_priority(self):
        truth = [.1,-.2]
        self.assertLess(model.loss([.1,.7],truth), model.loss([.06,-.2],truth))
        self.assertLess(model.loss([.1,-.2],truth), model.loss([.1,-.1],truth))

    def test_historical_controls(self):
        actual = {"a":100, "b":80}
        plan = {"roots":["a"], "predictions":{"x":[.19]}, "selected":{"base5":"x"},
                "n_valid":5, "valid_hits":{"x":2}}
        previous = {"selected":["x","x"],"hits":dict(n=1,improved=1,local5=1,local7=1,
                                                       direction5=1,direction7=1)}
        self.assertEqual(evaluate(plan,actual,["b"],previous)["methods"]["base5"]["hits"],1)
        previous["hits"]["local5"]=0
        with self.assertRaises(ValueError):
            evaluate(plan,actual,["b"],previous)
