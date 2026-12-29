import unittest

import replay69 as exp
import score69 as score


class DecisionTests(unittest.TestCase):
    def test_missing_or_conflicting_decision(self):
        rules = {"a": {0: "retain", 1: "hold"}, "b": {0: "retain", 1: "skip"}}
        self.assertTrue(exp.review({0: "retain"}, rules)[1]["needs_decision"])
        self.assertEqual(exp.review({1: "hold"}, rules)[1]["options"], ["hold"])
        with self.assertRaises(ValueError):
            exp.review({0: "hold"}, rules)
        with self.assertRaises(ValueError):
            exp.review({}, {**rules, "c": {0: "retain"}})

    def test_reject_incomplete_or_repeated_cases(self):
        rows = exp.read("matrix69")
        for invalid in [rows[:-1], rows + [rows[0]], rows[::-1] + rows]:
            with self.assertRaises(ValueError):
                exp.inputs(invalid)
        rows[0]["after"][1] = "allowed"
        with self.assertRaises(ValueError):
            exp.inputs(rows)

    def test_decision_coverage(self):
        result = exp.report()
        self.assertEqual(result["usable"], 40)
        x = result["contrast"]
        self.assertEqual(x["changes"], [8, 9])
        self.assertEqual(x["after_hold"]["tagged"], 0)
        self.assertEqual(x["after_poc"]["tagged"], 20)
        self.assertEqual(x["allowed_to_denied"], [("pull", "CLOSED", True, True, True)])
        self.assertEqual(x["without_that_transition"][4], (100, 100))
        self.assertEqual(x["without_that_transition"][5], (39, 40))

    def test_known_case_budget(self):
        a, b = (exp.report()["budget"][k] for k in ("absent", "present"))
        self.assertEqual(a["adapt"]["original"], 4)
        self.assertEqual(b["repeat"]["broad"], 0)
        self.assertEqual(b["adapt"]["both"], 3)
        self.assertEqual(a["two"], b["adapt"])
        self.assertFalse(any(x["false_alarm"] for group in (a, b) for x in group.values()))

    def test_injected_wrong_observation(self):
        table = exp.portfolios()
        base = table["approval"][0]
        table["approval"][0] = (base[0], base[1], not base[2], *base[3:])
        self.assertEqual(exp.budget(table, False, "repeat")["false_alarm"], 2)


class RatingTests(unittest.TestCase):
    def test_disagreement_is_not_known(self):
        pred = dict(case={"D": dict(decided=False)})
        ratings = dict(case=dict(prior=[dict(decided=True),dict(decided=False)]))
        self.assertEqual(score.detect(pred,ratings,pred)["split"], ["case"])
        self.assertEqual(score.detect(pred,ratings,pred,1)["hit"], ["case"])

    def test_revised_or_reused_answer(self):
        prior = dict(case=dict(head_at="2000-01-01",before="2000-01-01"))
        chronology = dict(reported_at="2000-01-01",first_test=dict(at="2000-01-02"),
                          first_fix=dict(sha="synthetic", at="2000-01-03"))
        answer = dict(case=dict(pr=1,fix="synthetic",fixed_at="2000-01-03",
                                merged="2000-01-04",chronology=chronology))
        score.verify_history(prior, answer, [])
        with self.assertRaisesRegex(ValueError,"overlap"):
            score.verify_history(prior, answer, [answer["case"]])
        prior["case"]["before"] = "2000-01-03"
        with self.assertRaisesRegex(ValueError,"chronology"):
            score.verify_history(prior, answer, [])

    def test_blinding_and_splits(self):
        a = {"order": "CD", "marks": [0, 1], "why": "one pair"}
        b = {"order": "DC", "marks": [1, 1], "why": "two pairs"}
        self.assertEqual(score.judge([a, b], "CD"), {"C": [0, 1], "D": [1, 1]})
        for bad in [[a], [a, dict(b, order="CC")], [a, dict(b, marks=[2, 1])]]:
            with self.assertRaises(ValueError):
                score.judge(bad, "CD")


if __name__ == "__main__":
    unittest.main()
