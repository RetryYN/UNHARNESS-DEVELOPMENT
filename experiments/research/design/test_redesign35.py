from random import Random
import unittest
import zlib

from redesign35 import configurations, profile, requests, serve
from redesign35_plan import choose, validate
from redesign35_score import outcome


class CapacityPlanning(unittest.TestCase):
    def test_retention(self):
        outputs = {(r,i): bytes([r,i]) for r in range(2) for i in range(64)}
        archive = {k:zlib.compress(v) for k,v in outputs.items()}
        seq = requests(profile("wide", True), Random(0))
        self.assertEqual(len(configurations()), 18)
        for quotas in configurations().values():
            self.assertLessEqual(sum(quotas), 32)
            self.assertEqual(serve(quotas, archive, seq), [outputs[k] for k in seq])

    def test_threshold(self):
        t = {"0+0": [1]*26+[4]*4, "4+0":[1]*27+[4]*3, "0+8":[1]*30}
        self.assertEqual(choose(t, 1, None), "0+0")
        self.assertEqual(choose(t, 1, 90), "4+0")
        self.assertEqual(choose(t, 1, 95), "0+8")
        self.assertIsNone(choose(t, 0, 90))

    def test_skip_and_equal_capacity(self):
        t = {"0+4": [1]*60, "4+0": [2]*60, "0+0": [3]*60}
        self.assertEqual(outcome("4+0", "0+4", t, 2), "minimum")
        self.assertEqual(outcome("0+0", "0+4", t, 2), "violation")
        self.assertEqual(outcome(None, "0+4", t, 2), "miss")
        self.assertEqual(outcome(None, None, t, 0), "skip")

    def test_missing_record(self):
        with self.assertRaises(ValueError):
            validate({"4+0": [1]*30}, 30)
