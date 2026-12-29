from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from api_switch import judge, replay, survey

RESULTS = survey()


class ApiSwitch(unittest.TestCase):
    def test_counts_of_every_order(self):
        self.assertEqual({c: (r["valid"], r["total"]) for c, r in RESULTS.items()},
                         dict(calls=(126, 5040), no_calls=(840, 5040)))

    def test_with_calls_order_py_matches_every_order(self):
        """撤去対象が在るという条件が order.py に入り、誤通過は216件から0件になった。"""
        steps = RESULTS["calls"]["steps"]
        self.assertEqual((steps["false_pass"], steps["false_drop"], RESULTS["calls"]["first_differs"]), ([], [], []))
        self.assertEqual((judge("ARWUBES")[0], judge("ARWUBES")[2]), (False, 2))

    def test_without_calls_order_py_still_judges_every_step(self):
        result = RESULTS["no_calls"]
        self.assertEqual((len(result["steps"]["false_pass"]), len(result["steps"]["false_drop"])), (0, 714))
        self.assertEqual(len(result["endpoint"]["false_pass"]), 4200)
        self.assertIsNone(replay("UAWBESR", calls=False))  # 新APIより先に画面を切り替えても、呼ばれなければ通る
        self.assertEqual(replay("UAWBESR"), (1, "U", "screen"))
        self.assertFalse(judge("UAWBESR")[0])

    def test_an_old_consumer_left_behind_needs_the_window(self):
        self.assertIsNone(replay("AWUBS"))
        self.assertEqual(replay("AWUBSR"), (6, "R", "external"))
        self.assertEqual((judge("AWUBS")[0], judge("AWUBSR")[2]), (True, 6))

    def test_rollback_depends_on_what_is_already_removed(self):
        self.assertIsNone(replay("AWUBESu"))
        self.assertEqual(replay("AWUBESRu"), (8, "u", "screen"))
        self.assertEqual((judge("AWUBESu")[0], judge("AWUBESRu")[2]), (True, 8))
        self.assertEqual(replay("AWSa"), (4, "a", "screen"))


if __name__ == "__main__":
    unittest.main()
