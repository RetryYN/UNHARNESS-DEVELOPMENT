"""Replay the SQLite combination study without timing or fitting on outcomes."""
import unittest

import mix23 as lab
import mix23_score as score


class Mix23Test(unittest.TestCase):
    def setUp(self):
        self.baseline = {"coefficients": {"S": [
            {"build": 0.000001, "read": 0.000002}, {"build": 0.000002, "read": 0.000001}]}}
        before = {k: [10_000_000] * 7 for k in lab.CASES}
        self.lock = dict(before_ns=before, predictions=lab.forecast(before, self.baseline))
        self.trials = {k: [[[p, 10_000_000 - 500_000 * lab.PLANS.index(p)] for p in order]
                           for order in lab.orders(k)] for k in lab.CASES}

    def test_freeze_only_uses_prior_and_baseline(self):
        rows = lab.frozen(self.lock, self.baseline)["predictions"]["rows"]
        self.assertEqual(len(rows), 20)
        for k, row in rows.items():
            n, q, u = lab.CASES[k]
            if q == u:
                self.assertEqual(row["add"], row["overlap"])
            else:
                for p in ("I", "V"):
                    marginal = row["overlap"]["ms"]["C"+p] - row["overlap"]["ms"][p]
                    self.assertAlmostEqual(marginal, (q - u) * n * lab.prior(self.baseline)[p]["read"])

    def test_no_reuse_possible_on_sparse_requests(self):
        rows = lab.frozen(self.lock, self.baseline)["predictions"]["rows"]
        for k, row in rows.items():
            _, q, u = lab.CASES[k]
            if q == u:
                self.assertEqual(row["overlap"]["ms"]["C"], 0)
                self.assertNotIn("C", row["overlap"]["pick"])

    def test_reject_incomplete_or_invalid_clocks(self):
        trials = self.trials
        first = next(iter(trials))
        trials[first][0][0][1] = 0
        with self.assertRaises(ValueError):
            score.validate(trials)
        trials[first][0][0][1] = 100
        trials[first].pop()
        with self.assertRaises(ValueError):
            score.validate(trials)

    def test_score_synthetic_measurements(self):
        report = score.score(self.lock, self.baseline, self.trials)
        for method in lab.METHODS:
            summary = report[method]
            self.assertEqual(summary["selection"]["n"], 20)
            self.assertEqual(summary["combined"]["n"], 40)
            self.assertEqual(summary["chosen"]["n"], summary["selection"]["chosen"])
            self.assertEqual(summary["distinct"]["n"], 16)
            self.assertEqual(summary["repeated"]["n"], 24)

    def test_missing_or_invalid_prior(self):
        sample = self.lock["before_ns"]
        sample[next(iter(sample))][0] = float("inf")
        with self.assertRaises(ValueError):
            lab.forecast(sample, self.baseline)
        with self.assertRaises(ValueError):
            lab.forecast({}, self.baseline)
