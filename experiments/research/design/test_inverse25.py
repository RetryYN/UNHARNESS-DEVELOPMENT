from contextlib import closing
import sqlite3
import unittest

import inverse25 as model
import inverse25_score as audit


class InverseDesign(unittest.TestCase):
    def test_cost_precedence_and_infeasible(self):
        costs = {"a": dict(ms=4, extra=10), "A": dict(ms=2, extra=14)}
        self.assertEqual(model.choose(costs, 4, 14), "a")
        self.assertEqual(audit.fastest(costs, 4, 14), "A")
        self.assertEqual(model.choose(costs, 2, 14), "A")
        self.assertIsNone(model.choose(costs, 2, 10))
        self.assertEqual(audit.assess("A", "a", costs, 4, 14), "excess")
        self.assertEqual(audit.assess("A", None, costs, 2, 10), "violation")
        self.assertEqual(audit.assess(None, "a", costs, 4, 14), "missed")

    def test_probes_isolate_writes(self):
        answers = []
        for d in model.DESIGNS:
            with closing(sqlite3.connect(":memory:")) as db:
                model.setup(db, model.rows(100, 5), d)
                _, values = model.bench(db, (2, 1, 10), model.rows(10, 6))
                answers.append(values)
                self.assertEqual(db.execute("SELECT count(*) FROM sale").fetchone(), (100,))
        self.assertTrue(all(v == answers[0] for v in answers))

    def test_reject_incomplete_grid_and_nan(self):
        with self.assertRaises(ValueError):
            audit.observed({}, "owner")
        grid = {d: {"owner": [float("nan")]*5, "extra": 1} for d in model.DESIGNS}
        with self.assertRaises(ValueError):
            audit.observed(grid, "owner")
