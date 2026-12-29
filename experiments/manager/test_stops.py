"""停止の引き方の比較で、条件ごとの主張を固定する。値は全て仮定。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from stops import APPROACHES, run

OWN_OPEN, OWN_CLOSED, OPEN, CLOSED, PUSH = APPROACHES  # 作業ごと／一覧（読めなければ割当・保留）／出した側が書込み


def pick(key, name, **assumed):
    return [run(a, name, **assumed)[key] for a in APPROACHES]


class Stops(unittest.TestCase):
    def test_a_stop_held_only_on_its_own_record_reaches_other_routes_late_or_never(self):
        self.assertEqual([4, 4, 0, 0, 1], pick("wrong_assign", "公開中の合流停止"))
        self.assertEqual([1, 1, 0, 0, 0], pick("wrong_assign", "一部の経路だけ"))
        self.assertEqual(0, run(PUSH, "公開中の合流停止", late_written=True)["wrong_assign"])  # 後の作業にも書けば消える
        self.assertEqual([False] * 4 + [True], pick("running_told", "公開中の合流停止"))
        self.assertTrue(run(PUSH, "一部の経路だけ", coarse=True)["running_told"])  # 広く記録すれば対象外にも届く

    def test_a_missed_release_costs_more_waiting_when_one_list_holds_everyone(self):
        self.assertEqual([30, 30, 150, 150, 30], pick("lift_delay", "解除の取りこぼし"))
        self.assertEqual(120, run(PUSH, "解除の取りこぼし", all_fail=True)["lift_delay"])
        self.assertEqual([0] * 5, pick("stuck", "解除の取りこぼし"))

    def test_a_release_naming_one_of_two_records_leaves_work_stopped_in_every_approach(self):
        self.assertTrue(all(pick("stuck", "二重の記録")))

    def test_unreadable_records_trade_wrong_assignment_for_wrong_holds(self):
        self.assertEqual([5, 4, 4, 0, 2], pick("wrong_assign", "記録が読めない"))
        self.assertEqual([0, 0, 0, 1, 0], pick("wrong_hold", "記録が読めない"))
        self.assertEqual([6, 16, 12, 55, 42], pick("reads", "記録が読めない"))  # 読めない間の行は数えない
        for blind, holds, listed in (("one", [0, 0], 1), ("all", [1, 1], 4)):  # 読めない範囲をそろえる
            got = {a: run(a, "記録が読めない", blind=blind) for a in (OWN_OPEN, OWN_CLOSED, OPEN, CLOSED)}
            self.assertEqual(holds, [got[a]["wrong_hold"] for a in (OWN_CLOSED, CLOSED)], blind)
            self.assertEqual([5, listed], [got[a]["wrong_assign"] for a in (OWN_OPEN, OPEN)], blind)
        # 書込みの失敗が全件なら、割当を続ける一覧より悪くなる
        self.assertEqual(5, run(PUSH, "記録が読めない", all_fail=True)["wrong_assign"])

    def test_a_coarse_scope_stops_unrelated_work(self):
        self.assertEqual([0] * 5, pick("wrong_hold", "一部の経路だけ"))
        self.assertEqual([0, 0, 3, 3, 2], pick("wrong_hold", "一部の経路だけ", coarse=True))


if __name__ == "__main__":
    unittest.main()
