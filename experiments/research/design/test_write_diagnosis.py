import unittest

from write_diagnosis import exclusive, report


class WriteDiagnosis(unittest.TestCase):
    def test_busy_does_not_reserve_or_extend_a_lock(self):
        self.assertEqual(exclusive({"keys": "ABC", "files": "xxx", "release": [2, 3, 3]}),
                         {"writes": 2, "busy": ["B"]})
        self.assertEqual(exclusive({"keys": "ABC", "files": "xyx", "release": [3, 2, 3]}),
                         {"writes": 2, "busy": ["C"]})

    def test_new_dimensions_are_required_and_removable(self):
        data = report()
        for pair in data["contrasts"]:
            self.assertTrue(pair["same_model_input"])
            self.assertEqual(pair["baseline"]["status"], "missing")
            self.assertEqual(pair["candidate"]["status"], "represented")
        self.assertEqual(len(data["contrasts"]), 4)
        self.assertEqual(data["calibration"]["baseline_matches"], 6)
        self.assertEqual(data["calibration"]["exact_matches"], 8)
        # Operation sheets are separate from the forecast and these expectations.
        held = data["evaluation"]
        expected_busy = {"E1": ["B", "C"], "E2": ["B"], "E3": [], "E4": ["A"],
                         "E5": [], "E6": [], "E7": ["A"], "E8": []}
        self.assertEqual({k: r["observed"]["busy"] for k, r in held["rows"].items()}, expected_busy)
        self.assertEqual((held["baseline_matches"], held["count_matches"]), (4, 8))
        self.assertEqual((held["missed"], held["busy"], held["false_alarms"], held["clear"]),
                         (0, 5, 0, 19))
        self.assertEqual(data["evaluation"]["exact_matches"], 8)
        self.assertEqual(data["evaluation"]["final_error_trials"], 0)
        self.assertEqual(len(data["diagnoses"]["AB-xx-12"]["candidates"]), 3)
        self.assertEqual(data["diagnoses"]["AB-xx-22"]["candidates"], ["AB-xx-22"])

    def test_swapped_first_key_is_not_a_match_even_when_retry_repairs_it(self):
        from unittest.mock import patch
        from write_diagnosis import evaluate
        plan = {"keys": "AB", "files": "xx", "release": [2, 2]}
        actual = {"first": {"A": "committed", "B": "SQLITE_BUSY"}, "busy": ["B"],
                  "before_retry": {"x": ["B"]}, "retry": {"B": "committed"},
                  "final": {"x": ["A", "B"]}}
        with patch("write_diagnosis.observe", return_value=actual):
            data = evaluate({"x": plan}, {"x": {"writes": 1}}, {"x": exclusive(plan)})
        self.assertEqual(data["held"], 1)
        self.assertEqual(data["rows"]["x"]["first_errors"]["missing"], ["A"])
        self.assertEqual((data["baseline_matches"], data["exact_matches"], data["busy"]), (0, 0, 0))
        self.assertEqual(data["final_error_trials"], 0)
