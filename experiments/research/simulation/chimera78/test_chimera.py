import json
import unittest
from fractions import Fraction

import bridge
import grade
import model
from follow import plan
from predict import predict

EXAMPLE = dict(groups=["F","P","C","VR","DR"], spare=True, until=5, weight=3)


class CheckVariants(unittest.TestCase):
    def test_review(self):
        x = predict(EXAMPLE)
        self.assertEqual(x["first"], {"0":"3/16","4":"3/4","5":"1/16"})
        self.assertEqual(x["ask"],dict(group=4,before=[["R",1],["V",1]]))
        self.assertEqual(predict(EXAMPLE,replies=[True])["first"], {"4":"1"})
        self.assertEqual(predict(EXAMPLE,replies=[False])["first"], {"0":"3/4","5":"1/4"})
        self.assertEqual(predict(EXAMPLE,replies=[False,True])["first"], {"5":"1"})
        self.assertEqual(predict(EXAMPLE,replies=[False,False])["first"], {"0":"1"})
        self.assertRaises(ValueError,predict,EXAMPLE,replies=[True,True])
        self.assertRaises(ValueError,predict,EXAMPLE,replies=[1])
        self.assertRaises(ValueError,predict,EXAMPLE,"linear")

    def test_bounds(self):
        for field,bad in (("weight",True),("weight",0),("until",False),("spare",0),
                          ("groups",[]),("groups",["F","P","C","R","?"]),("groups",["FPCDR"]),
                          ("groups",["FPC","DR","DRR","RVR","C"])):
            for mode in ("auto","linear","chimera"):
                with self.assertRaises(ValueError):
                    predict(dict(EXAMPLE,**{field:bad}),mode)
        self.assertRaises(ValueError,predict,{})
        self.assertRaises(ValueError,predict,dict(EXAMPLE,extra=True))

    def test_budget(self):
        limited = plan(EXAMPLE,limit=3)
        self.assertTrue(limited["capped"])
        self.assertEqual(limited["tree"]["no"]["first"],{"0":"3/4","5":"1/4"})
        self.assertEqual(limited["expanded"],0)

    def test_ordered(self):
        for extended in (True,False):
            for _, _, trace, spare in model.forecast77.cases(extended):
                baseline = model.forecast77.forecast(trace,spare)["start"] or 0
                row = dict(groups=list(trace),spare=spare,until=len(trace),weight=1)
                actual = predict(row)
                self.assertEqual(actual["route"],"linear")
                self.assertEqual(actual["first"],{str(baseline):"1"})

    def test_all_branches(self):
        for name in ("dev","holdout","fresh81"):
            for row in grade.rows(name):
                fast,full = predict(row),predict(row,"chimera")
                self.assertEqual({**fast,"route":"chimera"},full)
                self.assertEqual(set(fast["first"]),set(predict(dict(row,weight=4-row["weight"]))["first"]))
                for replies in ([True],[False]) if fast["ask"] else ():
                    follow = predict(row,replies=replies)
                    self.assertTrue(set(follow["first"]) <= set(fast["first"]))
                    self.assertFalse(follow["execution_authorized"])
                    self.assertEqual(sum(map(Fraction,follow["first"].values())),1)
                for path,t,_ in grade.observe(row):
                    exact = dict(row,groups=list("".join(path)),
                                 until=sum(map(len,path[:row["until"]])))
                    instant, = predict(exact)["first"]
                    tick_of = [0]+[i for i,g in enumerate(path,1) for _ in g]
                    self.assertEqual(tick_of[int(instant)],t)

    def test_order_even_when_start_is_certain(self):
        row = dict(EXAMPLE,groups=["F","P","CR","R"],until=4)
        self.assertEqual(predict(row)["p_start"],"1")
        self.assertEqual(predict(row)["status"],"ask")
        self.assertEqual(predict(row)["first"],{"3":"1/4","4":"3/4"})

    def test_gate(self):
        f = bridge.u.frozen()
        raw = bridge.v.synthetic()
        raw["controls"]["10/16"][0] = None
        for name in ("linear","chimera"):
            blocked = bridge.integrated(f,raw,name)
            self.assertIsNone(blocked["recheck"])
            self.assertFalse(blocked["report"]["execution_authorized"])


if __name__=="__main__":
    unittest.main()
