"""Isolated comparison of the host's pinned manifest and the existing quota coordinator."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from route_probe import EXECUTE, Ledger, Need, REQUIRED, WEEK, bind, compare, scopes_match, synthetic_log, upstream


class Routing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with TemporaryDirectory() as folder:
            cls.seen = compare(Ledger(Path(folder) / "local.db"), EXECUTE)

    def test_source_and_receipt_identity(self):
        with self.assertRaisesRegex(ValueError, "router fixture"):
            upstream(b"{}", b"{}")
        forged = synthetic_log()
        forged["samples"][0]["uuid"] = "attempt-a"
        with self.assertRaisesRegex(ValueError, "attempt"):
            bind(forged, receipt="attempt-a")
        self.assertEqual(self.seen["receipt_rejections"], ["attempt", "check", "receipt"])

    def test_proof_and_authority(self):
        self.assertEqual(self.seen["denied"], {
            "stage": "benchmark-suite", "revision": "benchmark-suite",
            "generation": "benchmark-route", "effort": "benchmark-route", "skills": "benchmark-route",
            "independence": "benchmark-independence", "unmeasured": "benchmark-unmeasured",
            "permission": "permission"})

    def test_replayed_debits(self):
        self.assertEqual(self.seen["evaluated_tokens"], 51)
        self.assertEqual([self.seen[k] for k in ("first", "retry", "full")],
                         ["reserved", "existing", "waiting"])
        self.assertEqual([self.seen[k] for k in ("before", "pending", "settled")],
                         [[2500, 1], [2200, 0], [2280, 0]])

    def test_host_verifies_required_scope_before_reserving(self):
        self.assertEqual(self.seen["guarded"], ["scope-mismatch"] * 3)
        self.assertTrue(scopes_match((REQUIRED[1], Need(WEEK, 300, 40)), REQUIRED))
        self.assertFalse(scopes_match(REQUIRED * 2, REQUIRED))
        self.assertFalse(scopes_match((), ()))
        self.assertFalse(scopes_match((Need(WEEK, True),), (Need(WEEK, 1),)))


if __name__ == "__main__":
    unittest.main()
