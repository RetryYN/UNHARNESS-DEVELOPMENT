"""Replay the two synthetic changes offline."""
import unittest
from unittest.mock import patch

import transfer24 as model
import transfer24_score as audit


class Transfer(unittest.TestCase):
    def test_frozen_no_outcomes(self):
        read = model.read

        def safe(name):
            self.assertIn(name, ("before.json", "index.json", "design"))
            return read(name)

        with patch.object(model, "read", safe):
            self.assertEqual(model.forecast(), read("forecast.json"))

    def test_order_and_cutoff(self):
        rows = model.read("before.json")["shard"]
        with self.assertRaises(ValueError):
            list(model.sample("shard", 0, rows[::-1]))
        rows[-1]["jobs"][model.END][2] = model.clock(model.CUT["shard"])
        with self.assertRaises(ValueError):
            list(model.sample("shard", 0, rows))

    def test_reject_missing_shard(self):
        rows = model.read("after.json")["shard"]
        rows[0]["jobs"][model.FULL + "bulk-1"][3].clear()
        with self.assertRaises(ValueError):
            audit.panels("shard", 1, rows)


class Panels(unittest.TestCase):
    def test_synthetic_score(self):
        scores = audit.score()
        self.assertEqual(scores["shard"]["valid"], [3, 3])
        self.assertEqual(scores["shard"]["total"]["delta_s"], 13)
        self.assertEqual(scores["biome"]["lint"]["delta_s"], 30)
