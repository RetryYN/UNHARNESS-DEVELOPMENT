"""An intentional prediction miss is a successful reproduction, not a passing model."""
import sqlite3
import unittest
from collections import Counter
from unittest.mock import Mock

from sqlite_probe import insert, observe
from write_trial import calibration, forecast, discrepancies, run


class WriteTrial(unittest.TestCase):
    def test_original_matrix_including_controls(self):
        result = run()
        trials = result["trials"]
        self.assertEqual(result["summary"]["held"], 0)
        self.assertEqual(Counter(row["case"] for row in trials),
                         Counter({key: 5 for key in calibration()}))
        self.assertEqual(len(calibration()), 8)
        misses = []
        for row in trials:
            case = result["inputs"][row["case"]]
            order = case["keys"]
            actual = row["observed"]
            busy = case["files"] == "xx" and case["release"][0] == 2
            self.assertEqual(row["prediction"], {"writes": 2, "waiting": 0, "refused": 0})
            self.assertEqual(actual["timeout_ms"], [0, 0])
            self.assertEqual(actual["busy"], [order[1]] if busy else [])
            self.assertEqual(actual["retry"], {order[1]: "committed"} if busy else {})
            self.assertEqual(actual["first"], {order[0]: "committed",
                             order[1]: "SQLITE_BUSY" if busy else "committed"})
            self.assertEqual(row["first_count"], 1 if busy else 2)
            self.assertEqual(actual["before_retry"], {"x": [order[0]]} if busy else actual["final"])
            self.assertEqual(actual["final"], {"x": ["A", "B"]} if case["files"] == "xx"
                             else {"x": [order[0]], "y": [order[1]]})
            self.assertFalse(any(row["final_errors"].values()))
            if not row["matched"]:
                misses.append(row["case"])
        self.assertEqual(Counter(misses), {"AB-xx-22": 5, "BA-xx-22": 5})

    def test_capacity_one_leaves_work_queued_not_busy(self):
        plans = calibration()
        rows = forecast(plans, db=1)["predictions"]
        for key in plans:
            self.assertEqual(rows[key], {"writes": 1, "waiting": 1, "refused": 0})

    def test_independent_receiver_finds_wrong_destination_and_duplicate(self):
        case = calibration()["AB-xy-22"]
        diff = discrepancies(case, {"x": ["A", "C"], "y": ["A"]})
        self.assertEqual(diff, {"missing": ["B"], "duplicates": ["A"],
                                "unexpected": ["C"], "misplaced": ["A"]})
        self.assertEqual(discrepancies(case, {"x": ["B"], "y": ["A"]})["misplaced"],
                         ["A", "B"])

    def test_unrelated_failures_are_not_retried_as_contention(self):
        db = Mock()
        error = sqlite3.OperationalError("database is locked")
        error.sqlite_errorcode = sqlite3.SQLITE_LOCKED
        db.execute.side_effect = error
        with self.assertRaises(sqlite3.OperationalError):
            insert(db, "A")
        self.assertEqual(db.execute.call_count, 1)

    def test_no_paths_or_expected_answers_in_operation_input(self):
        for patch in ({"files": ".."}, {"files": None}, {"release": [1, 1]}, {"keys": "AA"}, {"expect": 2}):
            with self.assertRaises(ValueError):
                observe({**calibration()["AB-xy-12"], **patch})
