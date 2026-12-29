"""Standard-library checks. Run the optional external tools via compare77.py --live."""
from collections import Counter
import json
from pathlib import Path
import unittest

from compare77 import compare, close
from forecast77 import forecast, cases, snapshot
from ledger77 import observe


class TestCross77(unittest.TestCase):
    def test_frozen(self):
        saved = json.loads(Path(__file__).with_name("expected.json").read_text())
        self.assertNotIn("checked", saved)
        self.assertEqual(compare(), saved)

    def test_guard(self):
        self.assertEqual(forecast("FPRC", True)["attempts"][0]["missing"], ["child"])
        self.assertEqual(forecast("FPRCR", True)["start"], 5)
        self.assertEqual(forecast("FPXRR", True)["start"], None)
        self.assertEqual(forecast("FPCRDRR", False)["attempts"][-1]["state"], "duplicate")
        self.assertEqual(forecast("PCRR", True)["start"], None)
        self.assertEqual(forecast("FYCR", True)["start"], None)
        self.assertRaises(ValueError, forecast, "FP?R", True)

    def test_last_request_gaps(self):
        reasons = Counter()
        for _, _, trace, spare in cases(True):
            decision = forecast(trace, spare)
            if snapshot(trace, spare) and decision["start"] is None:
                gaps = decision["attempts"][-1]["missing"]
                reasons[len(gaps) if "F" in trace else "no_finish"] += 1
        self.assertEqual(reasons, {1:768, 2:576, 3:384, 4:192, "no_finish":60})

    def test_change_only_the_final_retry(self):
        # Restore a last authorized retry in SQLite. No automatic activation follows a hold.
        for extra in (False, True):
            for _, _, trace, spare in cases(extra):
                actual, _ = observe(trace + "R", spare)
                self.assertEqual(actual is not None, snapshot(trace, spare) and "F" in trace, trace)
                self.assertEqual(actual, forecast(trace+"R", spare)["start"], trace)

    def test_missing_or_inconsistent_output(self):
        expected = {"test":"1/4"}
        self.assertTrue(close(expected, {"test":0.25}))
        for broken in ({}, {"test":0.5}, {"test":float("nan")}, {"test":None}):
            self.assertFalse(close(expected, broken))


if __name__ == "__main__":
    unittest.main()
