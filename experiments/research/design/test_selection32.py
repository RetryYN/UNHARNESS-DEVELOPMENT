"""No ML packages required to check policy and study contracts."""
from collections import Counter
import unittest
from unittest.mock import patch

import loss34
import selection32 as model
import selection32_score as check
import steps32 as study
from steps32_compare import features


class TransferTest(unittest.TestCase):
    def test_first_study_budget(self):
        keys = [format(i, "08b") for i in range(192)]
        test, base, rest = model.split("rise8", dict.fromkeys(keys, ""), 0)
        self.assertEqual([len(x) for x in (test,base,rest)], [38,12,84])
        self.assertEqual(len(set(test+base+rest)), 134)

    def test_restricted_baseline(self):
        groups = {format(i, "010b"): i % 4 for i in range(1024)}
        unused = set(study.untouched("cores", groups))
        for seed in range(10):
            test, base, rest = model.split("cores", groups, seed)
            self.assertEqual(Counter(groups[k] for k in base), dict.fromkeys(range(4), 3))
            self.assertTrue(unused.isdisjoint(test+base+rest))
            self.assertEqual(len(set(test+base+rest)), 300)

    def test_fit_without_test_labels(self):
        groups = {format(i, "08b"): "" for i in range(192)}
        test, base, rest = model.split("rise8", groups, 0)
        calls = []
        def fake(train, targets, roots, sign):
            calls.append(len(train))
            self.assertTrue(set(test+targets).isdisjoint(train))
            self.assertTrue(all(roots[k] in base for k in targets))
            return {k:{"g":[0]*5} for k in targets}
        with patch.object(model, "forecasts", side_effect=fake):
            cal, pred, _ = model.prepare("rise8", dict.fromkeys(base+rest, "1"), groups, 0)
        self.assertEqual([75]*4+[96], calls)
        self.assertEqual(len(cal), 84)
        self.assertCountEqual(test, pred)
        self.assertFalse(any("truth" in row for row in pred.values()))

    def test_transfer_uses_only_donor_products(self):
        run = {n:({str(i):dict(name=n, g=[0]*5, truth=0) for i in range(84)}, {"k":dict(g=[.1]*5)}, {"k":"root"})
               for n in model.NAMES}
        for target in model.NAMES:
            def fake(donors, rows, fields):
                self.assertEqual({v["name"] for v in donors}, set(model.prev.APPS)-{target})
                return dict.fromkeys(rows, 0)
            with patch.object(model, "select", side_effect=fake):
                self.assertEqual(model.transfer(target, run)["k"][-1], 84)

    def test_steps(self):
        k = "0"*6 + "11000" + "111000" + "100000"
        a,b,x = study.terms("grid",k,52)
        self.assertEqual((len(a), b[2], x[2:]), (6, 1, [-2/6, 0, 0]))
        self.assertEqual(features("grid",k,52,"profile",True),study.columns("grid",k,52,True))
        with self.assertRaises(ValueError):
            study.terms("grid","0"*23,52)

    def test_cost_choice(self):
        rows = {str(i): ["r",[.05 if i == 0 else .2],0,0,0,0,67 if i==2 else 84]
                for i in range(10)}
        choices = loss34.decide(rows,"demo",0,"base")
        self.assertEqual(choices["net"][1], {"2"})
        self.assertEqual(choices["near"][1], {"0"})
        self.assertEqual(choices["net"][0], set(rows)-{"2"})
        rows["2"][-1] = 84
        self.assertEqual(loss34.decide(rows,"demo",0,"base")["net"][1], set())

    def test_check_cost_and_residual_errors(self):
        a = ({"a","b"},{"a","c"})
        self.assertEqual(check.penalty(a, {"b","c"}, "base")["loss"], .4)
        self.assertEqual(check.penalty(a, {"b","c"}, "imperfect")["loss"], 1.4)
        self.assertEqual(check.penalty(a, {"b","c","d"}, "base")["missed"], 1)
