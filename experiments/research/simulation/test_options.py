import unittest

import options as o


class ProposalGrid(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report = o.build()
        cls.out = cls.report["outputs"]

    def test_common_goal_and_scope(self):
        r = self.report
        self.assertEqual(len(self.out),336)
        self.assertEqual(len(r["performance_matches"]),110)
        self.assertEqual(set(o.i.CHANGES) & set(r["performance_matches"]),{"db_batch"})
        for k,v in self.out.items():
            ok = (v["front_p95_s"]<=13 and v["job_p95_s"] is not None and v["job_p95_s"]<=13
                  and not (v["rejected"] or v["pending_front"] or v["pending_jobs"]))
            self.assertEqual(k in r["performance_matches"],ok)
            self.assertEqual(v["changed_settings"],len(v["change"]))

    def test_frontier_and_priorities(self):
        r = self.report
        self.assertEqual(len(r["pareto"]),8)
        self.assertTrue(all(set(keys)==set(r["pareto"]) for keys in r["rankings"].values()))
        for k in set(r["performance_matches"])-set(r["pareto"]):
            self.assertTrue(any(o.dominates(self.out[p],self.out[k]) for p in r["pareto"]))
        self.assertEqual(r["rankings"]["db_first"][0],"24-15-6-40")
        self.assertEqual(r["rankings"]["checks_first"][0],"24-18-10-40")
        self.assertEqual(r["rankings"]["latency_first"][0],"24-17-4-40")

    def test_preserving_each_stage_changes_the_selection(self):
        ref = self.out["db_batch"]
        k = self.report["alternatives_to_db_batch"][0]
        self.assertEqual(k,"24-15-5-40")
        self.assertEqual(self.out[k][o.LATENCY],ref[o.LATENCY])
        self.assertGreater(self.out[k]["front_p95_s"],ref["front_p95_s"])
        self.assertEqual(set(self.report["preserve_stage_p95_vs_db_batch"]),
                         {"24-17-5-40","24-18-6-40"})
        self.assertEqual(self.out["24-17-5-40"]["extra_db_per_s"],5)
        self.assertGreater(self.out["24-17-5-40"]["peak_db"],ref["peak_db"])

    def test_separate_from_authorization(self):
        self.assertEqual(self.report["approval"]["status"],"hold")
        self.assertEqual(self.report["review_candidates"],[])
        self.assertFalse(self.report["execution_authorized"])
        facts = [dict(target="demo-article",revision=1,kind="approval",key=k) for k in ("A","B")]
        ready = o.build(facts)
        self.assertEqual(ready["review_candidates"],self.report["pareto"])
        self.assertIsNone(ready["adopted"])
        self.assertFalse(ready["execution_authorized"])
