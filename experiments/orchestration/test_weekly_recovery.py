"""Synthetic weekly rollover. The host resubmits its plan, not a new operation per retry."""
from dataclasses import replace
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "unharness"))
from allowance import Ledger, Policy, Reading
from placement import place
from test_placement import TASK, WEEK, option


class WeeklyRecovery(unittest.TestCase):
    def test_only_unbooked_work_resumes_after_delayed_partial_recovery(self):
        path = Path(self.enterContext(TemporaryDirectory())) / "weekly.sqlite"
        ledger = Ledger(path)
        following = replace(WEEK, start=WEEK.end, end=2 * WEEK.end)
        for window in (WEEK, following):
            ledger.configure(window, Policy(protect=True))

        # The same three operation IDs survive the week boundary. A usage
        # settlement confirms consumption, not acceptance of the work product.
        done, uncertain, pending = (replace(TASK, operation=name) for name in ("first", "second", "third"))

        def book(task, window, now):
            return place(ledger, task, [option(window, n=3, task=task)], now, reserve=True)

        ledger.observe(WEEK, Reading(1, WEEK.end, 6))
        self.assertEqual(book(done, WEEK, 10)["state"], "reserved")
        ledger.settle(done.key(), {WEEK: 3}, 11)
        self.assertEqual(book(uncertain, WEEK, 12)["state"], "reserved")
        self.assertEqual(book(pending, WEEK, 13)["state"], "waiting")

        ledger = Ledger(path)
        # The scheduled reset is at 700. No reading, a continuing denial,
        # an unsuccessful probe and a partial refill all leave the job waiting.
        for now, reading, reason in (
            (700, None, "missing"),
            (705, Reading(705, 780, 6, blocked=True), "provider"),
            (710, Reading(710, 780, None), "missing"),
            (720, Reading(720, 780, 2), "allocation"),
        ):
            with self.subTest(now=now):
                if reading is not None:
                    ledger.observe(following, reading)
                result = book(pending, following, now)
                self.assertEqual(result["state"], "waiting")
                self.assertEqual(list(result["reasons"].values()), [reason])
                self.assertEqual(ledger.balance(following, now).unreflected, 0)

        # Exactly one operation fits. Try the previous work first so a repeat
        # cannot hide behind exhaustion of the new window.
        ledger.observe(following, Reading(730, 780, 3))
        for task, receipt in ((done, "settled"), (uncertain, "unconfirmed")):
            result = book(task, following, 731)
            self.assertEqual((result["state"], result["receipt"]), ("existing", receipt))
        self.assertEqual(ledger.balance(following, 731).available, 3)
        self.assertEqual(book(pending, following, 732)["state"], "reserved")
        ledger.settle(pending.key(), {following: 3}, 733)

        # The lost receipt for the second operation arrives only after the
        # next week's remaining work has settled. Replay the whole plan.
        ledger.settle(uncertain.key(), {WEEK: 4}, 734)
        ledger = Ledger(path)
        for task in (pending, uncertain, done):
            result = book(task, following, 735)
            self.assertEqual((result["state"], result["receipt"]), ("existing", "settled"))
        self.assertEqual(ledger.balance(WEEK, 735).unreflected, 7)
        balance = ledger.balance(following, 735)
        self.assertEqual((balance.unreflected, balance.available), (3, 0))


if __name__ == "__main__":
    unittest.main()
