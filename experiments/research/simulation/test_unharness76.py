"""Regression cases for evidence validation, controls and the integrated receiver."""
from copy import deepcopy
import unittest

import unharness76 as a
import unharness74 as u
import verify74 as v


class CapacityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f=u.frozen()
        cls.raw=v.synthetic()
        cls.cat=v.unroll(cls.raw["controls"])

    def test_no_early_normal(self):
        for sink,expected in [(1,"unmodeled"),(None,"missing"),(0,"candidate")]:
            row=dict(self.cat["10/16"],sink_dropped=sink)
            r=a.isolate_capacity(self.cat,row,self.fail)
            self.assertEqual(r["status"],expected)
            self.assertEqual(r["remaining"],["ok"] if sink==0 else [])
            self.assertEqual(r["aggregate"],["ok"])

    def test_remeasurement_does_not_erase_contradictions(self):
        row=self.cat["8/8"]
        for after,status in [({"dropped":None},"missing"),
                             ({"delivered":None,"pending":991},"unmodeled")]:
            r=a.isolate_capacity(self.cat,row,lambda f:dict(self.cat["10/8"],**after))
            self.assertEqual(r["status"],status)
            self.assertEqual(r["remaining"],[])
            self.assertEqual(r["intervention"]["restored"],"link")

    def test_no_unnecessary_probe(self):
        row=self.cat["8/16"]
        all_equal={k:row for k in self.cat}
        r=a.isolate_capacity(all_equal,row,self.fail)
        self.assertEqual(r["status"],"ambiguous")
        self.assertEqual(len(r["remaining"]),4)
        self.assertNotIn("intervention",r)
        self.assertEqual(a.isolate_capacity(self.cat,row)["remaining"],["link","link+receiver"])

    def test_release_receiver_only_when_informative(self):
        # 0, 2 and 3 look alike. Restoring the link leaves 0 and 2,
        # also identical. Restoring the receiver separates 3 from 0 and 2.
        cat=dict(self.cat)
        cat["10/8"]=cat["10/16"]
        cat["8/8"]=cat["10/16"]
        calls=[]
        def restore(f):
            calls.append(f)
            return cat["8/16"]
        result=a.isolate_capacity(cat,cat["10/16"],restore)
        self.assertEqual(calls,["receiver"])
        self.assertEqual(result["remaining"],["link+receiver"])

    def test_regression_synthetic_data(self):
        result=a.integrated(self.f,self.raw)
        self.assertTrue(result["validation"]["measurement_checks_passed"])
        self.assertFalse(result["execution_authorized"])
        diag=result["validation"]["at22"]
        self.assertTrue(all(r["correct"] and r["without_section"]=="missing" for r in diag.values()))
        self.assertEqual(diag["8/8"]["remaining"],["link+receiver"])
        self.assertEqual(result["views"]["infrastructure"]["measured"],self.f["chosen"])
        self.assertEqual(result["validation"]["at33"]["counts"]["n"],277)

    def test_unknown_total_does_not_raise_or_grant(self):
        raw=deepcopy(self.raw)
        raw["controls"]["10/16"][v.WIRE.index("dropped")]=None
        report=a.integrated(self.f,raw)
        self.assertFalse(report["validation"]["measurement_checks_passed"])
        self.assertEqual(report["validation"]["at22"]["10/16"]["status"],"missing")
        self.assertFalse(report["execution_authorized"])

    def test_invalid_input(self):
        for bad in (-1,False,"0",0.0):
            with self.assertRaises(ValueError):
                a.isolate_capacity(self.cat,dict(self.cat["10/16"],dropped=bad))
        row=deepcopy(self.cat["10/16"])
        del row["sink_dropped"]
        self.assertEqual(a.isolate_capacity(self.cat,row)["status"],"missing")
