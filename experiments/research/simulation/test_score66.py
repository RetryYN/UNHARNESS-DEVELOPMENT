import unittest

import score66 as s


class RepairForecastTests(unittest.TestCase):
    def test_synthetic_pairs(self):
        stats = s.report(s.evaluate())
        self.assertEqual([stats["all"][m]["full"] for m in "ABC"], [1, 2, 3])
        self.assertEqual(stats["paired"]["full"]["C"], ["R01"])

    def test_reused_or_misordered_repairs(self):
        answers, cases = s.read("answers66"), s.index(s.read("cases66"))
        with self.assertRaisesRegex(ValueError, "duplicate pr"):
            s.check_history(answers + [answers[0]], cases, [])
        with self.assertRaisesRegex(ValueError, "previous fix"):
            s.check_history(answers, cases, [{"fix": answers[0]["fix"]}])
        cases["E01"]["at"] = answers[0]["fixed_at"]
        with self.assertRaisesRegex(ValueError, "order"):
            s.check_history(answers, cases, [])

    def test_abstention_and_missing_evidence(self):
        rows = []
        for phase, g1, g2 in [("U", "X", "X"), ("T", "N", "N"), ("B", "X", "M"),
                              ("B", "M", "M"), ("T", "X", "X")]:
            p = dict(phase=phase, target="", action="", check="")
            rows.append({"A": s.judge(p, "T", [(1, 0, g1), (1, 0, g2)], (0, 0))})
        counts = s.summarize(rows, "A")
        self.assertEqual((counts["n"], counts["rated"], counts["any_x"]), (5, 2, 2))
        self.assertEqual(counts["guards"], dict.fromkeys("UN?MX", 1))

    def test_check_does_not_repair_disagreement(self):
        p = dict(phase="D", target="x", action="y", check="z")
        result = s.judge(p, "D", [(1, 1, "K"), (1, 0, "M")], (1, 1))
        self.assertTrue(result["test"] and result["target"] and result["any_full"])
        self.assertFalse(result["full"])
        self.assertEqual(result["guard"], "?")
