"""Run python3 -B check_math40.py with NumPy and SciPy installed."""
import unittest

import blind40 as trial
import math38


class NumericalTest(unittest.TestCase):
    def test_estimability(self):
        just_counts = [(n,1) for n in (10,100,1000)]
        change = ((1000,1),(1000,10))
        self.assertFalse(math38.identified(just_counts,*change))
        self.assertTrue(math38.identified(just_counts+[(100,2)],*change))
        pair = [(100,1),(100,2)]
        self.assertEqual(math38.design_rank(pair),2)
        self.assertTrue(math38.identified(pair,*change))
        self.assertFalse(math38.identified(pair,(100,1),(200,1)))
        self.assertEqual(math38.design_rank(trial.INITIAL,("calls","smooth")),1)
        self.assertEqual(math38.design_rank(trial.INITIAL+[(101,8)],("calls","smooth")),2)

    def test_recover_known_work(self):
        def price(n, width):
            return 7 + 2 * n + 3 * math38.features(n, width)["calls"]
        data = {point: price(*point) for point in trial.INITIAL}
        fitted = math38.fit(data, ("one", "n", "calls"))
        self.assertAlmostEqual(math38.predict(fitted, (127, 9)), price(127, 9))


if __name__ == "__main__":
    unittest.main()
