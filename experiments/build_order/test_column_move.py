from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from column_move import CASES, compare, replay, search

RESULTS = {name: compare(*case) for name, case in CASES.items()}


class ColumnMove(unittest.TestCase):
    def test_counts_of_the_posted_run(self):
        self.assertEqual({n: (len(r["passing"]), r["cost"]["orders"]) for n, r in RESULTS.items()},
                         dict(paused=(42, 5040), live=(2, 5040), screen_only=(1, 720), with_report=(0, 720)))
        self.assertEqual(RESULTS["live"]["passing"], ["ADBRUNX", "ADBURNX"])
        self.assertLessEqual(set(RESULTS["live"]["passing"]), set(RESULTS["paused"]["passing"]))
        self.assertEqual(RESULTS["screen_only"]["passing"], ["ADBUNX"])

    def test_first_break_and_its_consumer(self):
        self.assertEqual(replay("ADBUNX", 6)[:4], (5, "N", "report", "data"))
        self.assertEqual(replay("ABDURNX", 7)[:4], (4, "U", "screen", "data"))
        self.assertIsNone(replay("ABDURNX", 7, writes=False))
        self.assertEqual(replay("UADBRNX", 7)[:4], (1, "U", "screen", "sql"))

    def test_pruned_search_matches_every_order(self):
        for name, result in RESULTS.items():
            with self.subTest(name):
                self.assertEqual([result[k] for k in ("false_pass", "false_drop", "break_differs")], [[], [], []])
                self.assertLess(result["cost"]["replays"], result["cost"]["orders"])

    def test_same_applied_steps_differ_by_their_order(self):
        """在る操作の集合だけでは判定できない。order.py を使わない理由。"""
        self.assertIsNone(replay("ADBU", 7))
        self.assertEqual(replay("ABDU", 7)[:3], (4, "U", "screen"))

    def test_unobserved_report_asks_for_more_unless_excluded_with_grounds(self):
        unknown = search("ADBUNX", report=None)
        self.assertEqual((unknown["verdict"], unknown["checked"]), ("追加調査", ["screen"]))
        excluded = search("ADBUNX", report="帳票の廃止を確認した記録")
        self.assertEqual((excluded["verdict"], excluded["excluded"]), ("成立順あり", "帳票の廃止を確認した記録"))
        self.assertEqual(search("ADBUNX")["verdict"], "成立順なし")
        for empty in ("", "  ", False, 1):
            with self.subTest(empty=empty), self.assertRaises(ValueError):
                search("ADBUNX", report=empty)

    def test_unobserved_report_leaves_no_order_counted_as_passing(self):
        unknown = search("ADBUNX", report=None)
        self.assertEqual(([], ["ADBUNX"]), (unknown["passing"], unknown["undetermined"]))
        self.assertEqual([], search("ADBUNX")["undetermined"])  # 照合できた時は未確定を作らない
        checked = compare("ADBUNX", report=None)
        self.assertEqual(([], []), (checked["false_pass"], checked["false_drop"]))


if __name__ == "__main__":
    unittest.main()
