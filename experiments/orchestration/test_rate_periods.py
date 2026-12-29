"""合成例。日付・倍率・残量はこの試験だけの値。"""
from dataclasses import replace
from datetime import datetime
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parents[1] / "unharness")]
from allowance import Window
from rate_periods import OPEN, Condition, Use, charge, judge


def ms(text):
    return int(datetime.fromisoformat(text).timestamp() * 1000)


BACK = ms("2027-01-04T09:00:00+09:00")
DAY, HOUR = 86_400_000, 3_600_000
WEEK = Window("t", "plan", "claude", "shared", "weekly", BACK - 3 * DAY, BACK + 4 * DAY, "pt")
HALF = Condition("holiday", 1, "claude", "plan", "shared", "weekly", ("*",), ("plan",),
                 "0.5", BACK - 14 * DAY, BACK, BACK - 15 * DAY, "synthetic")
BEFORE = Use("before", 6, BACK - HOUR, "claude", "plan", "shared", "m", "plan")
AFTER = replace(BEFORE, op="after", at=BACK + HOUR)


def total(uses, conditions=(HALF,), window=WEEK, as_of=BACK - 2 * DAY):
    return charge(window, uses, conditions, as_of)


def point(uses, conditions=(HALF,), **options):
    got = total(uses, conditions, **options)
    assert got.low == got.high and not got.held
    return got.low


class RatePeriods(unittest.TestCase):
    def test_eight_points_left_at_the_switch(self):
        for first, second, extra, spent, verdict in ((6, 6, 0, 9, "short"), (8, 4, 0, 8, "fits"),
                                                     (8, 4, 1, 9, "short")):
            uses = [replace(BEFORE, amount=first), replace(AFTER, amount=second),
                    replace(AFTER, op="handover", amount=extra)]
            self.assertEqual(spent, point(uses))
            self.assertEqual(verdict, judge(total(uses), 8, 100, 100))

    def test_boundary_and_work_without_a_split(self):
        for at, spent in ((BACK - 1, 3), (BACK, 6), (BACK + 1, 6), (HALF.start - 1, 6), (HALF.start, 3)):
            window = replace(WEEK, start=HALF.start - DAY)
            self.assertEqual(spent, point([replace(BEFORE, at=at)], window=window))
        across = total([replace(BEFORE, until=BACK + HOUR)])
        self.assertEqual((3, 6, ("before",)), (across.low, across.high, across.unconfirmed))
        self.assertEqual("unknown", judge(across, 5, 100, 100))
        self.assertEqual(3, point([replace(BEFORE, until=BACK)]))

    def test_other_scopes_and_counted_amounts_are_not_discounted(self):
        for change in (dict(model="other"), dict(route="api"), dict(route="credits"), dict(counted=True)):
            condition = replace(HALF, models=("m",))
            self.assertEqual(6, point([replace(BEFORE, **change)], (condition,)), change)
        for change in (dict(source="x"), dict(contract="x"), dict(pool="x"), dict(kind="short")):
            self.assertEqual(6, point([BEFORE], (replace(HALF, **change),)), change)
        self.assertEqual(0, point([replace(BEFORE, contract="x")]))

    def test_rate_of_one_matches_the_plain_sum(self):
        uses = [BEFORE, AFTER, replace(BEFORE, op="across", until=BACK + HOUR)]
        self.assertEqual(18, point(uses, ()))
        self.assertEqual(18, point(uses, (replace(HALF, multiplier="1"),)))

    def test_later_knowledge_makes_a_new_version_and_keeps_the_first_result(self):
        seen = BACK - 2 * DAY
        first = total([BEFORE, AFTER])
        for end, spent in ((BACK + DAY, 6), (BACK - 2 * HOUR, 12), (HALF.start, 12), (OPEN, 6)):
            history = (HALF, replace(HALF, version=2, end=end, known_at=seen + 1))
            self.assertEqual(first, total([BEFORE, AFTER], history))
            self.assertEqual(spent, point([BEFORE, AFTER], history, as_of=seen + 1), end)
        self.assertEqual((("holiday", 2),), total([BEFORE], history, as_of=seen + 1).conditions)
        self.assertEqual(12, point([BEFORE, AFTER], (replace(HALF, known_at=seen + 1),)))
        with self.assertRaises(ValueError):
            total([BEFORE], (HALF, replace(HALF, multiplier="2")))

    def test_overlap_and_a_changed_limit_are_held(self):
        both = total([BEFORE], (HALF, replace(HALF, id="bonus")))
        self.assertEqual((("before",), "hold"), (both.held, judge(both, 100, 100, 100)))
        # 倍率が戻ると同時に上限も変わる: 古い残量では判定しない
        self.assertEqual("hold", judge(total([BEFORE, AFTER]), 100, 100, 200))

    def test_reset_recovery_late_arrival_and_retry(self):
        short = replace(WEEK, kind="short", start=BACK, end=BACK + 5 * HOUR)
        self.assertEqual("fits", judge(total([BEFORE, AFTER], window=short), 8, 10, 10))
        self.assertEqual("short", judge(total([BEFORE, AFTER]), 8, 100, 100))
        reset = replace(WEEK, start=BACK)  # 手動リセット後の枠。旧期間分の遅着は入らない
        self.assertEqual(6, point([BEFORE, AFTER, AFTER, BEFORE], window=reset))
        self.assertEqual(9, point([BEFORE, AFTER, AFTER, BEFORE]))
        straddling = total([replace(BEFORE, until=BACK + HOUR)], window=reset)
        self.assertEqual((0, 6), (straddling.low, straddling.high))
        with self.assertRaises(ValueError):
            total([BEFORE, replace(BEFORE, amount=7)])


if __name__ == "__main__":
    unittest.main()
