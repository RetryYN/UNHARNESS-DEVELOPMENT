"""No download. The pinned candidate is tested by compare.py."""
from contextlib import chdir
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fixtures import DAY, NEXT, cases, encode, row
from ledger import aggregate


class Synthetic(unittest.TestCase):
    def check_rows(self, rows, expected):
        with TemporaryDirectory() as tmp, chdir(tmp):
            observed = aggregate(encode(rows))
            self.assertEqual({k: tuple(v) for k, v in observed.items()}, expected)

    def test_oracle(self):
        for name, (rows, expected) in cases().items():
            with self.subTest(case=name):
                self.check_rows(rows, expected)

    def test_zero_is_known(self):
        self.check_rows([row(1, cost=0)], {DAY: (12, 0)})

    def test_response_conflict_is_not_another_charge(self):
        with self.assertRaisesRegex(ValueError, "inconsistent settlement"):
            self.check_rows([row(1), row(1, cache=(1, 0))], {})

    def test_cost_is_rounded_once_per_day(self):
        half = 0.0000005
        for costs, expected in (([half], 0), ([half] * 2, 1), ([half] * 3, 2), ([0.0000015], 2),
                                ([0.0000009] * 10, 9)):
            with self.subTest(costs=costs):
                rows = [row(i, cost=cost) for i, cost in enumerate(costs)]
                self.check_rows(rows, {DAY: (12 * len(rows), expected)})
        with self.subTest("a repeated response adds nothing"):
            self.check_rows([row(1, cost=half), row(1, cost=half), row(2, cost=half)], {DAY: (24, 1)})
        with self.subTest("each day on its own"):
            self.check_rows([row(1, cost=half), row(2, cost=half, at="15:00:00")], {DAY: (12, 0), NEXT: (12, 0)})

    def test_broken_row_leaves_every_day_unknown(self):
        broken, today, tomorrow = '{"type":"assistant","message":{', row(1), row(2, at="15:00:00")
        unknown = {DAY: (None, None), NEXT: (None, None)}
        for name, rows, expected in (
                ("first", [broken, today, tomorrow], unknown), ("middle", [today, broken, tomorrow], unknown),
                ("last", [today, tomorrow, broken], unknown), ("only", [broken], {})):
            with self.subTest(broken=name):
                self.check_rows(rows, expected)

    def test_cost_conflict_is_refused_wherever_a_row_is_broken(self):
        for costs in ((0.001, 0.002), (0.0000011, 0.0000014)):
            first, second = (row(1, cost=cost) for cost in costs)
            for name, rows in (("none", [first, second]), ("first", ["{", first, second]),
                               ("middle", [first, "{", second]), ("last", [first, second, "{"])):
                with self.subTest(costs=costs, broken=name):
                    with self.assertRaisesRegex(ValueError, "inconsistent settlement"):
                        self.check_rows(rows, {})

    def test_unreadable_cost_keeps_the_tokens(self):
        for cost in (None, "0.001", "1", "", True, False, -0.001, float("nan"), float("inf"), [], {}):
            unread = dict(row(1), costUSD=cost)
            for rows in ([unread, row(2)], [row(2), unread]):
                with self.subTest(cost=cost, first=rows[0] is unread):
                    self.check_rows(rows, {DAY: (24, None)})


if __name__ == "__main__":
    unittest.main()
