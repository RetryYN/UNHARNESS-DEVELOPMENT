"""Run python3 -B check_adaptive.py with NumPy and scikit-learn installed."""
import unittest

import adaptive
import adaptive_score


class SyntheticMeasurements(unittest.TestCase):
    def test_all_policies_and_locked_holdout(self):
        values = {format(i, "08b"): 100 + 2 * i.bit_count() for i in range(192)}
        test = set(adaptive.split("rise8", list(values), 0)[0])
        hidden = {k: "hidden" if k in test else v for k, v in values.items()}
        plans = adaptive.run("rise8", hidden, 0)
        self.assertEqual(set(plans), set(adaptive.POLICIES))
        for plan in plans.values():
            self.assertEqual(set(plan["rows"]), test)
            pairs, counts = adaptive_score.audit("rise8", plan, values, 0)
            self.assertEqual(counts["n"], len(test))
            self.assertEqual(counts["checks"], len(test) // 10)
            self.assertEqual(sum(counts[k] for k in ("quote", "direction", "measure", "skip")),
                             len(test))
            self.assertEqual(len({adaptive_score.metrics(v)["improved"] for v in pairs.values()}), 1)


if __name__ == "__main__":
    unittest.main()
