import unittest

from delta_history import compare, paired, report, summary


class HistoryContrasts(unittest.TestCase):
    def test_time_can_be_near_and_delta_far(self):
        row = compare(100, 90, 100, 99)
        self.assertEqual((row["time_error_pct"], row["delta_error_pct"]), (10, 90))
        self.assertFalse(row["direction"])
        self.assertIsNone(compare(100, 99, 100, 90)["delta_error_pct"])

    def test_equal_offsets_cancel_for_change_only(self):
        row = compare(100, 70, 80, 50)
        self.assertEqual(row["delta_error_s"], 0)
        self.assertGreater(row["time_error_pct"], 20)
        self.assertEqual(summary([row])["faster_within20"], 1)

    def test_recent_delta_keeps_baseline(self):
        data = [(50, 20), (60, 30), (70, 65), (80, 74), (90, 84)]
        result = paired(70, 65, 74, data)
        self.assertEqual(result["recent_delta"], 64)
        self.assertNotEqual(result["recent_time"], result["recent_delta"])
        with self.assertRaises(ValueError):
            paired(80, 65, 74, data)


class History(unittest.TestCase):
    def test_combined_history(self):
        result = report()
        self.assertIn("early", result["schedule"]["cases"])
        self.assertIn("corrected", result["allocation"])
