"""Offline checks of the two cache models using synthetic streams."""
from collections import Counter
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import ext_cache as model
import ext_cache_score as audit


class CacheForecast(unittest.TestCase):
    def test_distance_boundaries(self):
        hist = model.reuse([1, 2, 1, 1, 3, 2])
        self.assertEqual(hist, Counter({-1:3, 0:1, 1:1, 2:1}))
        self.assertEqual(model.counts(hist, [1, 2, 3]), {1:5, 2:4, 3:3})

    def test_aggregate_equals_independent_lru(self):
        for trace in product(range(3), repeat=5):
            counts = model.counts(model.reuse(trace), range(1, 4))
            for c, misses in counts.items():
                self.assertEqual(audit.replay(trace, c)[0], misses)

    def test_prefix_only(self):
        with TemporaryDirectory() as temp:
            source = Path(temp) / "input.csv"
            source.write_text("# time, object, size, next_access_vtime\n0,42,8,320\n1,12,1,8\nstop\n",
                              encoding="utf-8")
            self.assertEqual(model.read_keys(source, "csv", 2), [42,12])
            with self.assertRaises(ValueError):
                model.forecast([42,12])

    def test_carried_state_is_copied(self):
        _, before = audit.replay([1,2,3,1], 2)
        self.assertEqual(audit.replay([3,1,2], 4, before)[0], 1)
        self.assertEqual(list(before), [3,1])

    def test_missing_measurement_rejected(self):
        with self.assertRaisesRegex(ValueError, "missing dataset"):
            audit.score({}, dict.fromkeys(model.FILES))
