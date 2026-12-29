import unittest

import audit60 as a
import trace60 as t


class DesignAgainstDiagnosis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.results = a.build()

    def test_locked_scores_and_corrections(self):
        trial = self.results["sealed"]
        self.assertEqual(len(trial["cases"]),30)
        self.assertEqual(trial["after"],dict(waiting=4,ok=22,failover=4))
        for case in trial["cases"].values():
            first = case["injected"][0]
            wanted = ("waiting" if first in ("waiting","leak") else
                      "failover" if first in ("shared","failover") else "ok")
            self.assertEqual(case["after"],wanted)
        for mode,expected in zip(t.MODES,[(6,4,0),(14,6,18),(14,4,30),(22,6,26),
                                          (22,4,60),(22,0,210)],strict=True):
            v = trial["scores"][mode]
            self.assertEqual((v["single_hits"],v["multi_wrong"],v["extra"]),expected)
            self.assertEqual(v["single_hits"]+v["single_held"],22)
            self.assertEqual(v["multi_wrong"]+v["multi_held"],8)

    def test_missing_fields_and_duplicate_trials(self):
        for name,row in t.catalogue().items():
            self.assertEqual(t.classify(row,"all")["match"],name)
            self.assertIsNone(t.classify(dict(row,stale=None),"all")["match"])
        with self.assertRaises(ValueError):
            t.freeze([{"id":"dup"},{"id":"dup"}])

    def test_single_operation_guard(self):
        v = t.catalogue()
        self.assertIsNone(a.violations(v["intake"],one_to_one=False))
        for row in (v["waiting"],v["leak"],v["shared"],dict(v["ok"],released=0),
                    dict(v["ok"],signals=None),dict(v["ok"],billed=0)):
            self.assertIsNone(a.violations(row,one_to_one=True))
        for name in ("late","display","restart","notify","intake","charge"):
            self.assertEqual(a.violations(v[name],one_to_one=True),[name])
        self.assertEqual(a.violations(v["failover"],one_to_one=True),[])

    def test_posthoc_combinations_are_separate(self):
        for size,n in (("2",11),("3",20)):
            score = self.results["supplemental_after_opening"][size]
            self.assertEqual(score,dict(total=n,catalogue_held=n,edges_exact=n,cleared=n))

    def test_one_event_can_return_to_two_different_places(self):
        r = next(row for key,row in self.results["examples_after_opening"].items()
                 if a.rx60.sheets()[key][0] == ["charge", "display"])
        self.assertEqual([(p["at"],p["step"]) for p in r["paths"]],
                         [("AT-10","08"),("AT-13","03")])
        self.assertEqual(a.follow(r["observed"],one_to_one=False),[a.return_path(None)])
        self.assertEqual(a.follow(dict(r["observed"],final=None),one_to_one=True),[a.return_path(None)])

    def test_return_path_uses_real_contracts(self):
        for name,f in self.results["triage"].items():
            self.assertTrue((t.ROOT/f["document"]).is_file(),name)
            self.assertTrue(f["expect"] and f["observe"] and f["test"],name)
            self.assertNotIn("proposal",f)
        self.assertEqual(a.return_path("late")["at"],"AT-33")
        self.assertEqual(a.return_path("leak")["at"],"AT-32")
        self.assertEqual(a.return_path("display")["mapping"],"related")
        self.assertEqual(a.return_path("intake")["need"],self.results["triage"]["restart"]["need"])

    def test_do_not_blame_implementation_from_a_symptom(self):
        for opts,step in [({}, "08"), (dict(contract=False),"04"),
                           (dict(contract=True),"08"), (dict(expected=False),"03"),
                           (dict(observed=False,contract=True,reproduced=True),"12"),
                           (dict(contract=True,reproduced=True),"09")]:
            self.assertEqual(a.return_path("late",**opts)["step"],step)
        self.assertEqual(a.return_path("waiting",contract=True,reproduced=True)["step"],"12")
        self.assertEqual(a.return_path("unknown")["step"],"12")
        self.assertEqual(a.return_path("late",comparable=False)["layer"],"L11")
        self.assertIsNone(a.return_path("failover")["step"])

    def test_capacity_and_availability_are_distinct(self):
        alt = self.results["routing"]["alternatives"]
        for k,c in alt.items():
            self.assertEqual(c["during_inlet"],"ready" if k.startswith("split") else "hold")
            self.assertEqual(set(c["missing"].values()),{"hold"})
            for row in c["flow"].values():
                self.assertEqual(row["total"],540)
                self.assertEqual(row["delivered"]+row["pending"]+row["dropped"],540)
        self.assertEqual([c["flow"]["共通設備の停止"]["dropped"] for c in alt.values()],
                         [87,87,5,0,0,0])
        self.assertEqual(alt["split-8-9"]["flow"]["予備回線断"]["dropped"],40)
        self.assertEqual(alt["split-9-9"]["flow"]["主長期断・切替あり"]["pending"],12)
        self.assertEqual(alt["split-9-9"]["flow"]["予備長期断・切替あり"]["pending"],6)
        self.assertTrue(all(v["pending"]==v["dropped"]==0 for v in alt["split-10-10"]["flow"].values()))

    def test_measurement_label_and_gain_are_separate(self):
        self.assertIsNone(self.results["measurements"])
        plan = a.run60.plan()
        rows = [dict(tick_ms=t, repeat=r, arm=k, front=1, job=1, overall=2, lag=0, pending_jobs=0)
                for t in a.run60.RATES for r in range(a.run60.ROUNDS) for k in plan["options"]]
        summary = a.measurements(rows)
        self.assertTrue(all(not v["eligible"] for v in summary.values()))
        with self.assertRaises(ValueError):
            a.run60.summarize(rows[:-1]+rows[:1])
        self.assertIsNone(self.results["choices"]["adopted"])
