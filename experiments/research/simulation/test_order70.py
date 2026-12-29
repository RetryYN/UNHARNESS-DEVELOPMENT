import copy
import unittest

import order70 as o


class OrderReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.table = o.inputs(o.read("matrix69"))
        cls.stats = o.report(cls.table)

    def test_source_and_coverage_counts(self):
        self.assertEqual(set(o.KEYS), set(self.table))
        self.assertEqual([len(o.projected(o.KEYS, t)) for t in (2, 3, 4)], [47, 98, 100])
        for t in (2, 3, 4):
            stats = self.stats["cover_" + str(t)]
            self.assertEqual(stats["stop"], {"covered": 120})
            self.assertEqual(sum(stats["change_stages"].values()), 9 * 120)
        self.assertEqual(self.stats["cover_2"]["tests"], {7: 24, 8: 96})
        self.assertEqual(self.stats["cover_4"]["detected_per_order"], {8: 120})
        self.assertEqual(self.stats["cover_4"]["target_zero_after"], {16: 120})

    def test_equal_size_subset_and_full_domain(self):
        equal = self.stats["cover_3_exactly_16"]
        self.assertEqual(equal["orders"], 72)
        self.assertEqual(equal["target"], {"picked": 54, "zero_gain": 18})
        self.assertEqual(equal["target_zero_after"], {13: 12, 16: 6})
        self.assertEqual(self.stats["cover_3"]["target"], {"picked": 54, "zero_gain": 66})
        capped = self.stats["plain_3_limit_16"]
        self.assertEqual(capped["target_stages"],
                         {"picked": 54, "zero_before_stop": 24, "zero_at_cover": 6, "budget": 36})
        self.assertEqual(capped["comparisons"], {504: 120})
        self.assertEqual(capped["change_rows"], {"picked": 594, "zero_gain": 450, "budget": 36})

    def test_a_tie_is_not_elimination(self):
        def target(order):
            rows = o.trial(self.table, 3, order, detailed=True)["changes"]
            return next(r for r in rows if r["before"] == "allowed")

        kept = target((0, 2, 3, 4, 1))
        self.assertEqual(kept["tied_not_picked"][-1], 15)
        self.assertEqual(kept["selected"], 16)
        self.assertIsNone(kept["zero_after"])
        missed = target((1, 2, 3, 4, 0))
        self.assertEqual(missed["tied_not_picked"][-1], 12)
        self.assertEqual(missed["gain_after"][-3:], [3, 1, 0])
        self.assertEqual(missed["zero_after"], 13)

    def test_seeding_and_no_lookahead(self):
        seeds = o.contrasts({x: r["before"][1] for x, r in self.table.items()})
        self.assertEqual(len(seeds), 2)
        stats = self.stats["seeded_3_limit_16"]
        self.assertEqual(stats["detected_per_order"], {6: 120})
        self.assertEqual(stats["remaining"], {1: 60, 2: 60})
        no_changes = copy.deepcopy(self.table)
        for row in no_changes.values():
            row["after"] = row["before"]
        for initial in [(), seeds]:
            args = (3, o.AXES, initial, 16, True)
            original = o.trial(self.table, *args)
            altered = o.trial(no_changes, *args)
            self.assertEqual(original["rounds"], altered["rounds"])
            self.assertEqual(altered["changes"], [])
            self.assertEqual(len(original["rounds"]), 16)

    def test_inputs(self):
        with self.assertRaises(ValueError):
            o.plan(3, (0, 0, 0, 0, 0))
        with self.assertRaises(ValueError):
            o.plan(2, o.AXES, o.KEYS[:2], 1)
        with self.assertRaises(ValueError):
            o.plan(3, o.AXES, (o.KEYS[0], o.KEYS[0]))


if __name__ == "__main__":
    unittest.main()
