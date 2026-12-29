"""Negative controls for the placement of masked rows. No CMS source or log needed."""
import unittest

from cms_position import ordered, place


class Position(unittest.TestCase):
    def setUp(self):
        self.declared = [("a.ts", n, (name,)) for n, name in enumerate(("one", "two", "three"), 1)]
        self.observed = [(("one",), "pass"), (("t***",), "pass"), (("three",), "pass")]

    def test_single_masked_row_has_one_place(self):
        self.assertEqual(place(self.declared, self.observed), [dict(position=1, path="a.ts", line=2, state="pass")])

    def test_refuses_ambiguous_or_shifted_rows(self):
        masked = (("***",), "pass")
        for rows in (self.observed[:2],                                         # a row is missing
                     [self.observed[2], self.observed[1], self.observed[0]],    # another order
                     [self.observed[0], (("other",), "pass"), self.observed[2]],  # a different, unmasked title
                     [self.observed[0], masked, masked]):                       # two masked rows side by side
            with self.assertRaises(ValueError):
                place(self.declared, rows)

    def test_parent_after_children(self):
        records = [dict(path="a.ts", line=n, names=names) for n, names in ((1, ["p"]), (2, ["p", "x"]), (3, ["q"]))]
        self.assertEqual([r[1] for r in ordered(records)], [2, 1, 3])
