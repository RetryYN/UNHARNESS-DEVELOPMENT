from collections import Counter
from itertools import product
import unittest

import trial as t
import score as s


class Timing(unittest.TestCase):
    def test_layout_and_balance(self):
        for r in range(6):
            for reverse in [0,1]:
                for arm in ("group","cycle"):
                    order = t.layout(arm,312+r,reverse)
                    self.assertEqual(Counter(order),Counter({i:7 for i in range(9)}))
                    if arm=="cycle":
                        for i in range(0,63,9):
                            self.assertEqual(sorted(order[i:i+9]),list(range(9)))
                for arm in ("blocks","abba"):
                    order = t.layout(arm,312+r,reverse)
                    self.assertEqual(Counter(order),Counter({i:4 for i in range(16)}))
                    for i in range(0,64,8):
                        chunk = order[i:i+8]
                        self.assertEqual(len({v//2 for v in chunk}),1)
                        if arm=="abba":
                            self.assertEqual([v^chunk[0] for v in chunk],[0,1,1,0,1,0,0,1])
        for i in range(3):
            self.assertEqual(Counter(x[i] for x in t.ORDERS),Counter({0:2,1:2,2:2}))

    def test_endpoints(self):
        self.assertEqual([s.direction(x) for x in (-.05,-.049,.049,.05)],[-1,0,0,1])
        self.assertTrue(s.hit(8,10))
        self.assertTrue(s.hit(12,10))
        self.assertFalse(s.hit(13,10))
        for gains in product((1,2,3,4,7),repeat=4):
            check = max(sum(4*g<=v<=6*g for g in gains) for v in range(43))
            self.assertEqual(s.overlap(gains),check)
        self.assertEqual(s.overlap([]),0)

    def test_paired_reference_and_guard(self):
        rows = [[100]*4,[100]*4]*8
        rows[4:6] = [[200]*4,[160]*4]
        estimate = s.truth("abba",rows)
        self.assertEqual(estimate[6],(.2,80))
        self.assertEqual(s.choose(estimate),6)
        with self.assertRaises(ValueError):
            s.truth("abba",rows[:-1])
        with self.assertRaises(ValueError):
            s.truth("cycle",[[0]*7]*9)

    def test_pass_miss_and_false_proposal(self):
        def option(w):
            return {j:(.2,20) if j==w else (0.,0) for j in t.OTHERS}
        counts = Counter()
        for pred,actual in [(0,0),(6,0),(0,6),(6,6)]:
            s.mark(counts,option(pred),option(actual))
        self.assertEqual([counts[k] for k in ("miss","minimum","correct_pass","violate")],[1]*4)

    def test_held_history_uses_only_first_three(self):
        a = {j:(.3,30) for j in t.OTHERS}
        b = {j:(.07,7) for j in t.OTHERS}
        result = s.evaluate([b],[[a,a,a,b,b,b]])
        self.assertEqual(result["history"]["saved_hit"],0)
        self.assertEqual(result["held"]["saved_hit"],24)
        self.assertEqual(result["upper"]["saved_hit"],24)
        self.assertEqual(result["upper"]["exact"],3)

    def test_all_measurements_and_scores(self):
        for panel in s.replay():
            for arm in t.ARMS:
                data = panel[arm]
                scores = data["model"]
                self.assertEqual(scores["comparisons"],3072)
                self.assertEqual(data["agreement"]["pairs"],960)
                self.assertEqual(data["history"]["loads"],192)
                self.assertEqual(data["history"]["improved"],data["held"]["improved"])
                for key,value in data["upper"].items():
                    self.assertLessEqual(scores[key],value)
                self.assertEqual(scores["exact"],scores["correct_pass"]+scores["minimum"])
                self.assertEqual(sum(scores[k] for k in ("exact","excess","miss","violate")),384)
                self.assertEqual(sum(scores[k] for k in ("flat","slower","better")),3072)
                for key in ("direction","saved_hit","minimum","miss","exact"):
                    self.assertEqual(scores[key],sum(x[arm]["model"][key] for x in panel["tasks"].values()))
            for common in panel["common"].values():
                self.assertLessEqual(common["before"]+common["after"]-common["both"],common["n"])

    def test_fixed_price_bound_and_disjoint_loads(self):
        import transfer
        self.assertFalse(set(transfer.NEW) & set(t.SETS[0]+t.SETS[1]))
        # At n=120 the call counts for widths 4, 6, 12 are 30, 20, 10.
        # A single price of 1 covers both positive reductions, but no
        # nonnegative price can predict a reduction at a smaller width.
        points = {w:(0,0) for w in t.OTHERS}
        points.update({2:(.1,10),6:(.1,10),12:(.2,20)})
        self.assertEqual(s.best_q([120],[[points]]),2)

    def test_transfer_predictions_and_shared_outcomes(self):
        import transfer
        arms = transfer.replay()
        self.assertEqual(set(arms),{"original","near","history"})
        for row in arms.values():
            self.assertEqual(row["upper"],arms["original"]["upper"])
            for k in ("improved","loads","possible","comparisons"):
                self.assertEqual(row["model"][k],arms["original"]["model"][k])
            for k in ("direction","exact","saved_hit","violate","miss","worse"):
                self.assertEqual(row["model"][k],sum(v[k] for v in row["tasks"].values()))
            self.assertEqual(row["model"]["loads"],384)
