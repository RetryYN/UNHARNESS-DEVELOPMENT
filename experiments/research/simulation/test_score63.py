import unittest
import score63 as s


class BlindRepair(unittest.TestCase):
    def setUp(self):
        self.tickets = s.load("tickets")
        self.actual = s.load("answers")
        self.pred = {n:s.load(n) for n in s.METHODS}

    def test_locks_and_pairing(self):
        s.validate(self.tickets,self.actual,self.pred)
        with self.assertRaises(ValueError):
            s.index([self.tickets["O01"]]*2)
        self.pred["plain"].pop("A01")
        with self.assertRaises(ValueError):
            s.validate(self.tickets,self.actual,self.pred)

    def test_history_order_and_identity(self):
        for field,value in [("fixed_at",self.actual["A03"]["before"]),("parent","other"),
                            ("fix",self.actual["O01"]["fix"])]:
            with self.subTest(field=field),self.assertRaises(ValueError):
                s.validate(self.tickets,{**self.actual,"A03":{**self.actual["A03"],field:value}},self.pred)
    def test_different_levels_of_success(self):
        result = s.report()
        self.assertEqual(result["all"]["total"], 5)
        for name in s.METHODS:
            for field in ("phase", "phase_and_target", "all_three", "held"):
                self.assertEqual(sum(result[g][name][field] for g in ("ci","review_and_test","operations")),
                                 result["all"][name][field])

    def test_same_guess_can_still_be_wrong(self):
        result = s.report()["all"]
        self.assertEqual(result["structure_only"], ["A03"])
        self.assertEqual(result["phase_agreement"]["wrong"], ["A01"])

    def test_held_and_disputed_are_not_confirmed(self):
        self.actual["A04"]["judgments"]["plain"][1][1] = 0
        self.pred["structure"]["A04"]["phase"] = "U"
        r = s.tally({"A04"},self.actual,self.pred)
        self.assertEqual(r["neither"],1)
        self.assertEqual(r["plain"]["phase_and_target"],1)
        self.assertEqual(r["structure"]["held"],1)
        self.assertEqual(r["phase_agreement"]["returned"],0)

    def test_supplemental_budget_and_separation(self):
        result = s.report()
        self.assertEqual(s.report()["supplemental_only"]["deep"]["all_three"], 1)
        obs = s.load("ops")
        obs["O01"]["docs"]["inspected"][0]="src/implementation.ts"
        with self.assertRaises(ValueError):
            s.extra(self.actual,obs)
