import unittest

import blind40 as trial
import contrast40
import math38
import probe40
import score40


class FormulaTest(unittest.TestCase):
    def test_tail_has_own_work(self):
        x = math38.features(10,4)
        self.assertEqual((x["calls"],x["quadratic"],x["logwork"],x["prefix"]),(3,36,18,12))
        self.assertEqual(len(set(math38.expressions())),92)
        with self.assertRaises(ValueError):
            math38.features(1,0)

    def test_two_indistinguishable_worlds(self):
        models = [{"n":.9,"calls":.1},{"n":.1,"calls":.9}]
        for n in (1,10,100,1000):
            for m in models:
                self.assertAlmostEqual(math38.predict(m,(n,1)),n)
        self.assertEqual([1000-math38.predict(m,(1000,10)) for m in models],[90,810])


    def test_local_slope(self):
        d = {(n,b):17+3*n+4*math38.features(n,b)["calls"] for n,b in contrast40.TRAIN}
        self.assertEqual(contrast40.slope(d),4.)
        with self.assertRaises(ValueError):
            contrast40.slope({(8,8):3,(8,9):3})

    def test_admission_and_minimum(self):
        self.assertIsNone(math38.agree(("a","b"),("b","a")))
        self.assertEqual(math38.agree(None,("a","b")),("a","b"))
        real = {4:100,6:81,12:80,24:60}
        self.assertEqual(math38.recommend(real),12)
        self.assertEqual([score40.verdict(i,real) for i in (6,12,24,None)],
                         ["violation","minimum","excess","missed"])
        self.assertEqual(score40.verdict(None,{4:100,6:85}),"unavailable")

    def test_relative_time_saved_not_duration(self):
        self.assertEqual(score40.measure_pair(100,92,100,90)["error"],.2)
        self.assertIsNone(score40.measure_pair(100,99,100,99)["error"])
        self.assertIsNone(score40.measure_pair(100,90,100,100)["error"])

    def test_probe_uses_only_two_points(self):
        self.assertIsNone(probe40.select(1))
        for n in probe40.LOADS:
            self.assertEqual(probe40.select(n),16)
            def price(b):
                return n+12*math38.features(n,b)["calls"]
            samples = {f"{n}/{b}":[price(b)] for b in (4,16)}
            r = probe40.forecast(n,"separated",False,samples)
            for b,t in r["times"].items():
                self.assertEqual(t,price(b))

    def test_partition_boundaries(self):
        self.assertFalse(set(contrast40.TRAIN)&set(contrast40.TEST))
        self.assertFalse(set(trial.INITIAL+trial.POOL)&set(trial.TEST))
        self.assertFalse(set(contrast40.TEST)&set(trial.TEST))
        self.assertEqual(set(probe40.TRAIN)&set(probe40.TEST),{(n,4) for n in probe40.LOADS})
        self.assertFalse(set(probe40.LOADS)&set(trial.LOADS+contrast40.LOADS))
