import unittest

import integrate as i


class IntegratedReplay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = i.build()

    def test_outputs_are_distinct(self):
        r = self.result
        self.assertEqual(set(r["views"]), {"database","traffic","infrastructure","security","code"})
        self.assertEqual((r["input"]["requests"],r["input"]["write_requests"]), (1080,240))
        for name,case in r["scenarios"].items():
            m = case["forecast"]
            self.assertEqual(case["front_completed"]+m["pending_front"]+m["rejected"],1080,name)
            self.assertEqual(case["writes"],case["jobs_finished"]+m["pending_jobs"],name)
        self.assertEqual(r["scenarios"]["current"]["forecast"]["pending_jobs"],40)
        self.assertEqual(r["scenarios"]["traffic"]["delta_vs_current"]["peak_db"],36)
        self.assertEqual(r["scenarios"]["db"]["delta_vs_current"]["job_p95_s"],1)
        combined = r["scenarios"]["db_batch"]["forecast"]
        self.assertEqual((combined["front_p95_s"],combined["job_p95_s"]),(11,5))

    def test_permission_is_not_a_performance_score(self):
        a = dict(target="demo-article",revision=1,kind="approval",key="A")
        b = dict(a,key="B")
        for trial,status in [(self.result,"hold"),(i.build([a,a,dict(b,revision=2)]),"hold"),
                             (i.build([a,b],["permission"]),"hold"),(i.build([{}]),"deny"),
                             (i.build([a,b]),"ready")]:
            self.assertEqual(trial["views"]["security"]["decision"]["status"],status)
            self.assertEqual(trial["performance_matches"],["db_batch"])
            self.assertEqual(trial["review_candidates"],["db_batch"] if status=="ready" else [])
            self.assertFalse(trial["execution_authorized"])
            self.assertIsNone(trial["adopted"])

    def test_zero_and_missing_have_different_meanings(self):
        base = self.result["scenarios"]["current"]["forecast"]
        good = dict(base,front_p95_s=0,job_p95_s=0,pending_jobs=0)
        self.assertFalse(i.compare(base,good)["missed"])
        for k in ("front_p95_s","job_p95_s","pending_front","pending_jobs","rejected"):
            self.assertIn(k,i.compare(base,good | {k:None if k.endswith("_s") else 1})["missed"])
        run = i.replay({"current":{},"stopped":{"batch":0}})
        actual = run["results"]["stopped"]
        m = i.metrics(actual,1080)
        self.assertIsNone(m["job_p95_s"])
        self.assertEqual((m["rejected"],m["pending_jobs"]),(40,200))
        with self.assertRaises(ValueError):
            i.metrics(actual,1079)
        with self.assertRaises(ValueError):
            i.metrics(actual | {"finished":1},1080)

    def test_cannot_change_the_window_or_the_baseline(self):
        for plans in [{"current":{"db":18}},{"current":{},"x":{"seconds":180}}]:
            with self.assertRaises(ValueError):
                i.replay(plans)

    def test_end_to_end_uses_the_same_requests(self):
        self.assertEqual(i.build(), self.result)
        cases = self.result["scenarios"]
        self.assertEqual(cases["current"]["forecast"]["write_to_job_p95_s"],23)
        self.assertEqual(cases["current"]["last_write_t_s"],123)
        self.assertEqual(cases["db_batch"]["forecast"]["write_to_job_p95_s"],15)
        self.assertEqual(cases["db_batch"]["last_write_t_s"],115)
        # The individual changes save 1 and 3 seconds, together 8 seconds.
        self.assertEqual([cases[k]["delta_vs_current"]["write_to_job_p95_s"]
                          for k in ("db","batch","db_batch")],[-1,-3,-8])
        for row in i.replay({"current":{},"stopped":{"batch":0},"slow":{"db":1}})["results"].values():
            if row["refused"] or row["waiting"]:
                self.assertIsNone(row["writeP95"])

    def test_metrics_have_one_owner_and_missing_interaction_is_unknown(self):
        r = self.result
        keys = [v for domain in r["views"].values() for v in domain.get("outputs",())]
        keys.extend(v for group in r["shared_outputs"].values() for v in group)
        self.assertEqual(len(keys),len(set(keys)))
        self.assertEqual(set(keys),set(r["scenarios"]["current"]["forecast"]))
        self.assertEqual(set(r["views"]),set(r["unmeasured"]))
        self.assertEqual(r["interaction_s"],4)
        values = {name:case["forecast"].copy() for name,case in r["scenarios"].items()}
        values["current"]["write_to_job_p95_s"] = None
        self.assertIsNone(i.interaction(values,"write_to_job_p95_s"))
