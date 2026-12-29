import unittest
from unittest.mock import patch

import ledger74 as ledger


class LedgerTests(unittest.TestCase):
    def test_evidence_for_other_attempts_remains_visible_but_not_usable(self):
        row = ledger.observe(reachable=True, missing=("old_child", "other_parent"),
                             order="finish-first")
        self.assertIn("a0.child", row["timeline"])
        self.assertIn("b1.parent", row["timeline"])
        self.assertEqual(row["pending"], 1)
        for key in ("starts", "released", "final", "billed", "stale"):
            self.assertEqual(row[key], 0)

    def test_alive_and_missing_have_separate_evidence(self):
        row = ledger.observe(reachable=True, missing=("parent_alive", "child"),
                             order="stop-first")
        self.assertIn("a1.parent_alive", row["timeline"])
        self.assertNotIn("a1.child", row["timeline"])
        self.assertEqual((row["starts"], row["final"], row["pending"]), (0, 0, 1))

    def test_injected_late_overwrite_is_detected(self):
        deliver = ledger._deliver

        def damaged(db, *args, **kwargs):
            deliver(db, *args, **kwargs)
            if kwargs.get("value") == "late":
                with db:
                    db.execute("UPDATE attempt SET result='bad' WHERE gen=2")

        with patch.object(ledger, "_deliver", side_effect=damaged):
            row = ledger.observe(reachable=True, missing=(), order="finish-first")
        self.assertEqual(row["stale"], 1)
        self.assertEqual(row["before_late"][-1], ["a", 2, "new", None])
        self.assertEqual(row["attempts"][-1], ["a", 2, "new", "bad"])
        self.assertEqual(row["attempts"][0][-1], "completed")
        self.assertLess(row["timeline"].index("a1.child"), row["timeline"].index("a2.start"))
        for key in ("starts", "released", "final", "billed"):
            self.assertEqual(row[key], 1)

    def test_unknown_condition_is_not_silently_treated_as_permission(self):
        with self.assertRaises(ValueError):
            ledger.observe(reachable=True, missing=("unknown",), order="finish-first")

    def test_losing_claim_and_duplicate_do_not_keep_partial_holds(self):
        sample = [("X", "c", "p"), ("X", "d", "q"), ("X", "c", "r")]
        row = ledger._contest("space_sample", sample, ["assigned", "waiting", "duplicate"])
        self.assertTrue(row["ok"])
        self.assertEqual((row["starts"], row["waiting"]), (1, 1))
        self.assertEqual(len(row["reservations"]), 4)
        self.assertTrue(all(job == "c" for _, job, _ in row["reservations"]))


if __name__ == "__main__":
    unittest.main()
