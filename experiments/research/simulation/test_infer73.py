"""Regression checks on received counts, choice, discarded hypotheses and reviews."""
import unittest

from challenge73 import compatible, demo, diagnose, isolate
from evaluate73 import ai_comparison, loss, read, tally
from infer73 import Engine, FIELDS, STRATEGIES, simulate, worlds
from score73 import score
from vote73 import cases, queries, rank


class Simulation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.s = Engine()
        cls.w = Engine(3)
        cls.rows = {c: read(c) for c in worlds(3)}
        cls.basic = {c:r for c,r in cls.rows.items() if len(c)<=2}
        cls.triples = {c:r for c,r in cls.rows.items() if len(c)==3}

    def test_receiver_matches_equations(self):
        self.assertEqual((len(self.basic),len(self.triples)), (56,120))
        self.assertEqual(self.w.outputs, self.rows)

    def test_observation_budget_and_order(self):
        for mode in (*STRATEGIES,"auto"):
            for c,row in self.basic.items():
                log = []

                def measure(k):
                    log.append(k)
                    return row[k]
                r = self.s.infer(measure,mode)
                self.assertEqual(log, list(r["seen"]))
                self.assertLessEqual(len(log),5)
                self.assertIn(c,r["distribution"])
                self.assertAlmostEqual(sum(r["distribution"].values()),1)
                for (_,left),(_,right) in zip(r["stage"],r["stage"][1:]):
                    self.assertTrue(set(right)<=set(left))

    def test_planner_predicts_hit_and_cost(self):
        for mode in STRATEGIES:
            values = tally(self.s,self.basic,mode=mode)["counts"]
            a,b = 0,0
            for pool in {self.s.infer(row.get, budget=0)["stage"][0][1]
                         for row in self.basic.values()}:
                hits, reads, _ = self.s.planning(pool,mode,2)
                a,b = a+hits,b+reads
            self.assertEqual((a,b),(values["first"],values["reads"]))

    def test_prior_and_missing(self):
        engine = Engine(ratio=.1)
        r = engine.infer(simulate(()).get,budget=0)
        self.assertAlmostEqual(r["distribution"][()],1/1.21)
        missing = engine.infer(lambda k: None)
        self.assertEqual(missing["status"],"missing")
        self.assertIsNone(engine.intervention(missing,"charge"))
        self.assertEqual(diagnose(lambda k:None)["next"],"recover_missing_data")
        self.assertEqual(diagnose(lambda k:100)["next"],"review_unmodeled")
        with self.assertRaises(ValueError):
            engine.infer({}.get, width=0)

    def test_early_loss(self):
        c = ("failover",)
        r = self.s.infer(self.basic[c].get,width=2)
        self.assertEqual(loss(self.s,c,r),"early_cut")
        self.assertEqual(r["first"],())
        self.assertNotIn("routes",r["seen"])
        self.assertEqual(self.s.infer(self.basic[c].get)["first"],c)
        self.assertEqual(tally(self.s,self.basic,width=2)["loss"]["early_cut"],34)

    def test_exact_intervention(self):
        c = ("intake","charge")
        r = self.s.infer(self.basic[c].get)
        out = self.s.intervention(r,"charge")
        self.assertEqual(out["change_probability"],1)
        self.assertEqual(out["mean"]["billed"],-2)
        self.assertEqual(set(out["mean"]),set(FIELDS))

    def test_expansion_reopens_false_certainty(self):
        example = demo("intake+restart+late")
        self.assertEqual(example["candidates"],{"intake+restart":1})
        self.assertTrue(example["review"])
        self.assertEqual(example["remaining"],["intake+restart+late"])
        self.assertEqual(tally(self.s,self.triples)["counts"]["wrong_unique"],56)
        self.assertEqual(sum(len(compatible(self.s,row))==1 for row in self.triples.values()),30)

    def test_synthetic_review_control(self):
        a = ai_comparison(self.s,self.w,self.basic)
        b = ai_comparison(self.s,self.w,self.triples)
        for x,expected in ((a,33),(b,6)):
            self.assertEqual(x["counts"]["ai_first"],expected)
            self.assertEqual(x["counts"]["wider_first"],expected)
        self.assertTrue(a["wider_options_per_question"])
        self.assertTrue(b["wider_options_per_question"])

    def test_active_confirmation(self):
        r = demo("notify+shared")
        self.assertEqual(r["suggest_off"],"shared")
        self.assertEqual(r["remaining"],["notify+shared"])
        trials = 0
        for c,row in self.rows.items():
            def rerun(disabled):
                return read(tuple(x for x in c if x not in disabled))
            group = compatible(self.w,row)
            after, steps = isolate(self.w,group,rerun)
            self.assertEqual(after,(c,))
            trials += len(steps)
        self.assertEqual(trials,129)

    def test_larger_inputs_can_deceive(self):
        # Cross-checking three active conditions cannot certify arbitrary faults.
        e = self.w
        pool = compatible(e, read(("restart","shared","late","display")))
        self.assertTrue(pool)
        self.assertTrue(all(len(c) <= 3 for c in pool))


class Repairs(unittest.TestCase):
    def test_review_set(self):
        self.assertEqual({r["id"] for r in queries()}, {"U1", "N1"})
        self.assertEqual(rank(*cases()["U1"])[0][0], 0)

    def test_primary_and_secondary(self):
        u,n = score()["totals"].values()
        self.assertEqual((u["final"], n["final"]), (1,0))
        self.assertEqual((u["ranking_loss"],n["ranking_loss"]), (0,1))

if __name__ == "__main__":
    unittest.main()
