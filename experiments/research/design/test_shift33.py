"""Boundary and isolation checks for the workload detector."""
import unittest

from shift33 import PILOT, fingerprint, gap, misses, preflight
from shift33_score import counts


class ShiftAlarm(unittest.TestCase):
    def test_lru_and_fifo(self):
        keys = list("ABACA")
        self.assertEqual(misses(keys, 2, "LRU", 0), 3)
        self.assertEqual(misses(keys, 2, "FIFO", 0), 4)
        self.assertEqual(misses(keys, 2, "LRU", 3), 1)
        self.assertEqual(misses(keys, 2, "FIFO", 3), 2)
        with self.assertRaises(ValueError):
            misses(keys, 2, "unknown", 0)

    def test_pilot_scope(self):
        cold = list(range(PILOT))
        self.assertEqual(fingerprint(cold), [0]*11)
        self.assertEqual(gap(fingerprint(cold), fingerprint([1]*PILOT)), PILOT-1)
        fitted = dict(refs=[[0]*11], gain=[.01, .05, .1], limit=0)
        flag = preflight(fitted, cold, "FIFO")
        self.assertFalse(flag["novel"])
        self.assertTrue(flag["unseen"])
        self.assertEqual(flag["flip"], [False, True, True])
        with self.assertRaises(ValueError):
            preflight(fitted, cold+[0], "LRU")

    def test_no_acceptance(self):
        result = counts([True, True], [False, True])
        self.assertEqual(result["kept"], 0)
        self.assertIsNone(result["error_pct_kept"])
        self.assertEqual(result["false_alarm"], 1)


    def test_no_eviction_is_uninformative(self):
        keys = [k % 128 for k in range(PILOT)]
        for policy in ("LRU", "FIFO"):
            self.assertEqual(misses(keys, 128, policy, 0), misses(keys, 512, policy, 0))
