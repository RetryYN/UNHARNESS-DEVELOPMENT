"""Model checks use fixed times, never assume the OS wakes a thread on a deadline."""
import unittest

from wait_model import predict, read_cases, verdict
from sqlite_wait_probe import observe

P = {"hold_ms": 12, "timeout_ms": 20, "pause_ms": 7, "retries": 1, "shared": True}


class Waiting(unittest.TestCase):
    def test_hold_poll_and_pause_are_different(self):
        self.assertEqual(predict(P, "continuous")["end_ms"], 12)
        self.assertEqual(predict(P, "sqlite")["end_ms"], 18)
        self.assertEqual(predict(P, "immediate")["end_ms"], 7)
        self.assertFalse(predict(P, "immediate")["ok"])
        result = predict({**P, "hold_ms": 39}, "sqlite")
        self.assertEqual(result, {"first_ms": 20, "first_ok": False, "retries": 1,
                                  "ok": True, "end_ms": 45})

    def test_deadline_clips_last_poll_and_limits_retries(self):
        for delay, timeout, end in [(12, 15, 15), (229, 500, 328), (329, 360, 360)]:
            plan = {**P, "hold_ms": delay, "timeout_ms": timeout}
            self.assertEqual(predict(plan, "sqlite")["first_ms"], end)
        for mode in ("immediate", "continuous", "sqlite"):
            free = predict({**P, "shared": False}, mode)
            self.assertEqual((free["retries"], free["end_ms"], free["ok"]), (0, 0, True))
            busy = predict({**P, "hold_ms": 120, "timeout_ms": 0}, mode)
            self.assertEqual((busy["retries"], busy["end_ms"], busy["ok"]), (1, 7, False))

    def test_operation_sheets_are_disjoint_and_bounded(self):
        cases = read_cases()
        self.assertEqual([len(g) for g in cases.values()], [6, 20, 6])
        self.assertEqual(len({tuple(sorted(p.items())) for group in cases.values()
                              for p in group.values()}), 32)
        for patch in [{"retries": -1}, {"hold_ms": True}, {"timeout_ms": 2.5},
                      {"expected": 1}, {"shared": "same"}]:
            with self.assertRaises(ValueError):
                predict({**P, **patch}, "sqlite")

    def test_inconsistent_attempts_and_missing_rows_are_held(self):
        valid = {"attempts": [{"start_ms": 0, "end_ms": 12, "ok": True}],
                 "rows": ["A", "B"], "release_ms": 11}
        self.assertIsNone(verdict(P, valid))
        for patch in ({"rows": ["A", "A"]}, {"attempts": []}, {"release_ms": float("nan")},
                      {"attempts": valid["attempts"] * 2},
                      {"attempts": [{"start_ms": 0, "end_ms": 20, "ok": False}], "rows": ["A"]}):
            self.assertIsNotNone(verdict(P, {**valid, **patch}))

    def test_sqlite_receiver_records_the_durable_destination(self):
        for shared in (True, False):
            plan = {**P, "shared": shared, "timeout_ms": 1000}
            actual = observe(plan)
            self.assertIsNone(verdict(plan, actual))
            self.assertEqual(actual["files"], {"x": ["A", "B"]} if shared
                             else {"x": ["A"], "y": ["B"]})
            self.assertEqual(actual["timeout_ms"], 1000)
            self.assertEqual(actual["attempts"][0]["start_ms"], 0)
            self.assertTrue(actual["attempts"][0]["ok"])

    def test_real_time_errors_and_abstentions_are_counted_separately(self):
        from wait_trial import metrics
        base = {"first_ok": False, "first_ms": 20, "ok": True, "retries": 1, "end_ms": 30}
        rows = [{"estimate": {"m": base}, "actual": {**base, "end_ms": n}, "held": None}
                for n in [32, 33, 34]]
        rows.append({"held": "inconsistent"})
        result = metrics(rows, "m")
        self.assertEqual((result["held"], result["joint"], result["n"]), (1, 3, 3))
        self.assertEqual((result["total_mae_ms"], result["total_p95_ms"]), (3, 4))
        self.assertIsNone(metrics([rows[-1]], "m")["first_mae_ms"])

    def test_retry_or_failure_cannot_be_substituted_for_first_success(self):
        from wait_trial import metrics
        expected = {"first_ok": True, "first_ms": 18, "ok": True, "retries": 0, "end_ms": 18}
        actual = {**expected, "first_ok": False, "retries": 1, "end_ms": 27}
        r = metrics([{"estimate": {"m": expected}, "actual": actual, "held": None}], "m")
        self.assertEqual((r["joint"], r["missed_retry"], r["final"]), (0, 1, 1))
