"""Replay frozen predictions and check input validation."""
from hashlib import sha256
import unittest

from doc36_blind import load, score, verify_rows


class BlindScoring(unittest.TestCase):
    def test_count_types(self):
        labels = dict(a=["calls", 0], b=["calls", 1], c=["calls", 1], d=None, e=None)
        predictions = dict(a=["calls", 0], b=["per_unit", 1], c=None, d=["calls", 0], e=None)
        result = score(labels, predictions)
        self.assertEqual(result["counts"], dict(n=5, expected=3, match=1, wrong=1,
                                                missed=1, spurious=1, abstained=1))
        self.assertEqual(result["errors"], {"b": "wrong", "c": "missed", "d": "spurious"})

    def test_bad_predictions(self):
        for pred in ({}, {"x": None, "y": None}, {"x": ["calls", False]},
                     {"x": ["calls", 0.0]}, {"x": ["other", 0]}, {"x": ["calls"]}):
            with self.subTest(pred=pred), self.assertRaises(ValueError):
                score({"x": ["calls", 0]}, pred)
        with self.assertRaises(ValueError):
            load('{"x": null, "x": null}')

    def test_body_coverage(self):
        row = "*extra1/2  仮の対象行 "
        hashes = {"extra1/2": sha256(" 仮の対象行 ".encode()).hexdigest()}
        verify_rows(hashes, [" extra1/1 header", row])
        for rows in ([], [row, row], [row.strip()], [row, "*extra1/3 other"]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                verify_rows(hashes, rows)
