"""No training dependencies needed when checking the split."""
from itertools import product
import unittest
from ext_novel import split
from ext_novel_score import summarize


class Novel(unittest.TestCase):
    def test_equal_budget(self):
        keys = ["".join(t) for t in product("01", repeat=7)]
        test, probes, cold, warm = split("check",keys,1,3)
        self.assertEqual(len(cold),len(warm))
        self.assertFalse(any(k[1]==k[3]=="1" for k in cold))
        for base,a,b,key in test:
            self.assertNotIn(key,cold|warm)
            self.assertTrue({base,a,b} <= cold & warm)
        for base,a,b,key in probes:
            self.assertIn(key,warm)
            self.assertTrue({base,a,b}<=cold)
        self.assertIsNone(split("check",keys[:20],1,3))

    def test_score(self):
        s = summarize([(0,[0]*5),(.1,[.1]*5),(-.06,[.5]*5)])
        self.assertEqual(s["seen"]["matched"],2)
        self.assertEqual(s["seen"]["moved"],2)
        self.assertEqual(s["seen"]["moved_within20"],1)
        self.assertEqual(s["one"]["within20"],1)
