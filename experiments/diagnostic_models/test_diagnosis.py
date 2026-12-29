import unittest

from diagnosis import matching


class Matching(unittest.TestCase):
    def test_absent_evidence_neither_rules_out_nor_selects_a_candidate(self):
        candidates = {"a": {"lost": 0}, "b": {"lost": 1}, "c": {}}
        self.assertEqual(matching(candidates, {"lost": None}), ["a", "b", "c"])
        self.assertEqual(matching(candidates, {"lost": 0}), ["a"])
        self.assertEqual(matching(candidates, {"lost": 2}), [])
        self.assertEqual(matching(candidates, {"unmodelled": 3}), [])


class Coverage(unittest.TestCase):
    def test_only_measured_contrasts_can_reveal_gaps(self):
        from diagnosis import contrast
        reference = ({"writes": 2, "busy": []}, {"writes": 1, "busy": ["B"]})
        same = ({"writes": 2}, {"writes": 2})
        split = ({"writes": 2}, {"writes": 1})
        self.assertEqual(contrast(reference, same)["status"], "missing")
        self.assertEqual(contrast(reference, split)["status"], "partial")
        self.assertEqual(contrast(reference, split)["collapsed"], ["busy"])
        self.assertEqual(contrast(reference, reference)["status"], "represented")
        # Even a wrong direction can express the split. It will fail exact matching.
        self.assertEqual(contrast(reference, reference[::-1])["status"], "represented")
        self.assertEqual(contrast(({}, {"writes": 0}), same)["status"], "unobservable")
        self.assertEqual(contrast(same, same)["status"], "unobservable")
        self.assertEqual(contrast(({}, {}), same, exclude="no pool")["status"], "out_of_scope")

    def test_requested_measurement_must_distinguish_remaining_candidates(self):
        from diagnosis import diagnose
        candidates = {"a": {"total": 8, "loss": 0}, "b": {"total": 8, "loss": 2}}
        self.assertEqual(diagnose(candidates, {})["next"], "loss")
        self.assertEqual(diagnose({"a": candidates["a"]}, {})["status"], "hold:missing")
