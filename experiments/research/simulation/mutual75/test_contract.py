"""Local contract tests. These do not invoke P."""
import unittest

import build
from predict import forecast, panel, rank
from run import compare_scan


class Boundaries(unittest.TestCase):
    def test_nulls_and_failures(self):
        original, repaired = panel(), panel(fixed=True)
        self.assertEqual(len(original["data"]), 219)
        self.assertEqual(set(original["data"].values()), {"100000111"})
        self.assertEqual(set(repaired["data"].values()), {"100000000"})
        self.assertNotEqual(build.project(original), build.project(repaired))
        rows = forecast()["runs"]
        self.assertEqual(len(rows), 63)
        self.assertEqual(rank(rows), {"Forward": 9, "Reverse": 3, "Mixed": 6})
        for expected in rows.values():
            actual = expected.copy()
            actual.pop("case")
            self.assertEqual(compare_scan(actual, expected)["status"], "missing")

    def test_malformed_panel(self):
        d = panel()
        d["pairs"].pop()
        with self.assertRaises(ValueError):
            build.project(d)
