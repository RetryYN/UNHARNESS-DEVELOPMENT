"""呼ぶ時点の扱いを小例で確かめ、column_move.py の全順列の再生と照合する。"""
import unittest

import api_switch
from calls import run
from check_calls import compare

BASE = dict(version="v1", entry="合成", removal="removable", basis="record", used_by=[], frees=[], enables=[], restore="")


def row(ident, guarantee, needs=(), **extra):
    return dict(BASE, id=ident, part=ident, guarantee=guarantee, needs=list(needs), **extra)


ROWS = {r["id"]: r for r in (
    row("old", "部品"), row("new", "部品"), row("keep", "部品", removal="keep"), row("window", "部品", [["new"]]),
    row("screen-old", "画面", [["old"], ["window"]]), row("screen-new", "画面", [["new"]]))}
SCREEN = "画面（v1／合成）"
START = {"old", "keep", "screen-old"}
SWITCH_FIRST = [[("add", "screen-new"), ("remove", "screen-old")], [("add", "new")]]


class CallsTest(unittest.TestCase):
    def test_a_gap_nobody_calls_is_not_a_failure(self):
        quiet = run(ROWS, START, SWITCH_FIRST, {SCREEN: {2}})
        self.assertEqual((quiet["verdict"], quiet["gaps"]), ("成立", [(1, SCREEN)]))
        called = run(ROWS, START, SWITCH_FIRST, {SCREEN: {1, 2}})
        self.assertEqual((called["verdict"], called["first"][:2]), ("不成立", (1, SCREEN)))

    def test_unobserved_call_time_never_passes(self):
        for operations in (SWITCH_FIRST, SWITCH_FIRST[::-1]):
            self.assertEqual(run(ROWS, START, operations, {SCREEN: None})["verdict"], "保留", operations)

    def test_the_operation_itself_is_judged_even_without_calls(self):
        got = run(ROWS, START, [[("add", "window")], [("add", "new")]], {SCREEN: {2}})
        self.assertEqual((got["verdict"], got["first"][:2]), ("不成立", (1, "operation")))
        self.assertNotIn("window", got["present"])
        gone = run(ROWS, START, [[("remove", "window")]], {SCREEN: set()})
        self.assertEqual(gone["first"][2], "対象が無い: window")

    def test_keep_removal_does_not_advance_the_state(self):
        got = run(ROWS, START, [[("remove", "keep")]], {SCREEN: {1}})
        self.assertEqual((got["verdict"], "keep" in got["present"]), ("不成立", True))

    def test_an_unusable_alternative_is_held_not_passed(self):
        broken_window = [[("add", "new")], [("add", "window")], [("remove", "new")]]  # 正解側は窓口を優先して失敗する
        both_bound = [[("add", "screen-new")]]  # 接続が2つ在り、片方は使えない
        for operations in (broken_window, both_bound):
            got = run(ROWS, START, operations, {SCREEN: {len(operations)}})
            self.assertEqual(got["verdict"], "保留", operations)
            self.assertIn("代替の優先順位が未観測", got["held"][0])
            self.assertEqual(run(ROWS, START, operations, {SCREEN: set()})["verdict"], "成立")  # 呼ばなければ問わない
        only_window = [[("add", "new")], [("add", "window")], [("remove", "old")]]  # 無い代替は数えない
        self.assertEqual(run(ROWS, START, only_window, {SCREEN: {1, 2, 3}})["verdict"], "成立")

    def test_events_of_one_operation_happen_together(self):
        for events in ([("add", "new"), ("add", "window")], [("add", "window"), ("add", "new")]):
            got = run(ROWS, START, [events], {SCREEN: {1}})
            self.assertEqual((got["verdict"], got["present"]), ("成立", START | {"new", "window"}), events)
        results = [run(ROWS, START | {"new"}, [events], {SCREEN: {1}}) for events in (
            [("remove", "new"), ("add", "window")], [("add", "window"), ("remove", "new")])]
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0]["first"][2], "条件不足: window")  # 同じ手番で消える前提は使えない
        with self.assertRaises(ValueError):
            run(ROWS, START, [[("add", "new"), ("remove", "new")]], {SCREEN: {1}})

    def test_adding_a_broken_row_again_is_still_judged(self):
        got = run(ROWS, START | {"window"}, [[("add", "window")]], {SCREEN: set()})
        self.assertEqual((got["first"][2], "window" in got["present"]), ("条件不足: window", True))

    def test_a_call_outside_the_operations_is_an_input_error(self):
        for at in ({0}, {2}, {1, 2}):
            with self.assertRaises(ValueError, msg=at):
                run(ROWS, START, [[("remove", "old")]], {SCREEN: at})
        self.assertEqual(run(ROWS, START, [[("remove", "old")]], {SCREEN: set()})["verdict"], "成立")  # 本当に呼ばない
        with self.assertRaises(ValueError):
            run(ROWS, START, [[("remove", "old")]], {"画面（v2／合成）": {1}})  # どの行にも無い利用先

    def test_matches_every_order_of_the_old_api_switch(self):
        for condition, valid in (("calls", 126), ("no_calls", 840)):
            self.assertEqual(compare(api_switch)[condition],
                             dict(total=5040, valid=valid, false_pass=0, false_drop=0, first_differs=0))


if __name__ == "__main__":
    unittest.main()
