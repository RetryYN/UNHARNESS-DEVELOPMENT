"""Re-score the synthetic trials and exercise critical failure paths without external jobs."""
from copy import deepcopy
import unittest

import unharness74 as u
import verify74 as v
import scope74
import revised74
from diagnose74 import check_contract, isolate_capacity

class EndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = u.frozen()
        cls.r = v.synthetic()
        cls.out = v.integrated(cls.f, cls.r)
        cls.out["revised"] = v.revision()

    def test_bound_forecast(self):
        changed = deepcopy(self.f)
        changed["target"] += 1
        with self.assertRaises(ValueError):
            v.audit(changed, self.r)
        result = self.out
        self.assertTrue(result["validation"]["measurement_checks_passed"])
        self.assertEqual(result["validation"]["wire"],219)
        self.assertEqual(result["validation"]["at33"]["counts"]["n"],277)
        self.assertFalse(result["execution_authorized"])
        self.assertIsNone(result["adopted"])
        self.assertEqual(result["review_candidates"],[])

    def test_scope_and_reordering(self):
        p = u.design()
        before = deepcopy(p)
        m = u.model(p,"split-10-10")
        self.assertEqual(p,before)
        self.assertEqual(m["links"][-1]["domain"],"separate")
        rows = v.expanded_grid(self.r,p)
        normal = u.assessment(rows,540,["normal"])
        self.assertEqual(normal["selected"],u.BASE)
        self.assertIsNone(u.assessment(rows,540,deadline=11)["selected"])
        self.assertEqual(u.assessment(dict(reversed(list(rows.items()))),540)["selected"],"split-10-10")
        self.assertEqual(u.assessment(rows,540)["eligible"],self.out["performance_matches"])

    def test_time_and_flow_are_separate(self):
        alt = self.out["additional"]
        late = alt["outside/split-10-10/switch4"]
        self.assertEqual((late["complete"], late["in_time"]),(True,False))
        self.assertEqual(self.r["ledger"]["outside/split-10-10/switch4/0/stop-first"][0],0)
        self.assertFalse(u.reachable(dict(relay10_at=None)))
        self.assertTrue(u.reachable(dict(relay10_at=14)))

    def test_flow_tag_does_not_change_queues(self):
        p = u.design()
        m,ev = p["model"],u.events(p)["inlet"]
        tags = []
        result = u.simulate(m,ev,on_delivery=lambda *a: tags.append(a))
        self.assertEqual(result,u.simulate(m,ev))
        self.assertEqual(sum(t[3] for t in tags),result["delivered"])
        self.assertEqual(min(t[2] for t in tags if t[:2]==("relay",10)),25)

    def test_unknown_and_partial(self):
        table = v.unroll(self.r["controls"])
        row = table["8/8"]
        self.assertEqual(isolate_capacity(table,row,None)["status"],"ambiguous")
        self.assertEqual(isolate_capacity(table,dict(row,sink_dropped=None),None)["status"],"missing")
        self.assertEqual(isolate_capacity(table,dict(row,dropped=5),None)["status"],"unmodeled")
        self.assertEqual(check_contract({},{"final":1})["status"],"missing")

    def test_earliest_and_compound(self):
        diag = self.out["validation"]["at22"]["8/8"]
        self.assertEqual(diag["one"],["link"])
        self.assertEqual(diag["expanded"],{"link":.5,"link+receiver":.5})
        self.assertEqual(diag["remaining"],["link+receiver"])
        self.assertEqual(diag["intervention"]["observed"]["sink_dropped"],40)

    def test_missing_observations_are_not_successes(self):
        bad = deepcopy(self.r)
        bad["ledger"].popitem()
        with self.assertRaises(ValueError):
            v.audit(self.f,bad)
        bad = deepcopy(self.r)
        bad["ledger"]["split-10-10/inlet/0/stop-first"][2] = 0
        self.assertFalse(v.audit(self.f,bad)["measurements_consistent"])

    def test_scoped_identity_and_authority(self):
        p = u.design()
        active = scope74.ACTIVE
        for k in range(len(active)):
            old = list(active)
            old[k] = 1 if type(old[k]) is int else "other"
            self.assertEqual(scope74.candidate(p,active,[tuple(old)]),"hold")
            self.assertEqual(scope74.candidate(p,active,[tuple(old),active]),"ready")
        self.assertEqual(scope74.candidate(p,active,[active],unavailable=["permission"]),"hold")
        self.assertEqual(scope74.candidate(p,active,[active[:-1]]),"hold")

    def test_negative_controls_and_interrupted(self):
        controls = self.out["validation"]["negative_controls"]
        self.assertEqual(controls["missing"]["status"],"missing")
        self.assertEqual(controls["leak"]["wrong"],["released","pending"])
        self.assertEqual(self.r["contests"]["interrupted"]["owners"],[["A","a","pc1"]])
        self.assertEqual(self.r["contests"]["nine"]["starts"],1)

    def test_secondary_boundaries(self):
        plan = revised74.forecast()
        extra = self.out["revised"]
        self.assertEqual(plan["trials"],extra["actual"])
        self.assertFalse(extra["mismatches"])
        for side in ("primary","standby"):
            self.assertIn("3/"+side+"/delivery",extra["missed"])
            self.assertNotIn("4/"+side+"/delivery",extra["missed"])
        self.assertEqual(extra["ledger"]["common_outage"][0],0)
