import json
import unittest
from copy import deepcopy
from itertools import product
from pathlib import Path

from capacity import capacity
from estimate import estimate, multiplier


def example():
    return json.loads(Path(__file__).with_name("example.json").read_text(encoding="utf-8"))


class Capacity(unittest.TestCase):
    def setUp(self):
        self.base=example()

    def test_three_decisions(self):
        a=capacity(**self.base)
        self.assertEqual(a["max_systems"],[11,15,17])
        self.assertEqual(a["x_limit"],1.25)
        self.assertEqual(a["state"],"measure")
        self.assertFalse(a["execution_authorized"])
        for n,want in ((11,"fits"),(17,"measure"),(18,"over")):
            self.assertEqual(capacity(**dict(self.base,systems=n))["state"],want)

    def test_exact_boundary_and_background(self):
        stream=self.base["streams"][0]
        stream["x_hi"]=1.25
        self.assertEqual(capacity(**self.base)["state"],"fits")
        for b in [700,790]:
            out=capacity(**dict(self.base,background_ms=b))
            self.assertEqual(out["max_systems"],[0,0,0])
            self.assertIsNone(out["x_limit"])
            self.assertEqual(out["state"],"over")

    def test_heterogeneous(self):
        req=deepcopy(self.base)
        req["streams"].append(dict(ms=4,per_sec=1,x_lo=1,x_hi=1))
        out=capacity(**req)
        self.assertEqual(out["max_systems"],[10,12,14])
        self.assertEqual(out["total_cpu_ms"],[652,688,760])
        self.assertAlmostEqual(out["x_limit"],300/288)

    def test_monotone_inverse(self):
        for rate,time in product([.2,1,7],[1,4,12]):
            self.base["streams"][0].update(per_sec=rate,ms=time)
            limit=capacity(**self.base)["max_systems"][0]
            self.assertEqual(capacity(**dict(self.base,systems=limit))["state"],"fits")
            self.assertNotEqual(capacity(**dict(self.base,systems=limit+1))["state"],"fits")

    def test_bad_units(self):
        for k,v in [("utilization",70),("cores",0),("cores",True),("systems",1.5),
                    ("background_ms",-1),("streams",[])]:
            with self.assertRaises(ValueError):
                capacity(**dict(self.base,**{k:v}))
        for k,v in [("per_sec",-1),("ms",float("nan")),("x_lo",1.2),("x_hi",0.9)]:
            stream=dict(self.base["streams"][0],**{k:v})
            with self.assertRaises(ValueError):
                capacity(**dict(self.base,streams=[stream]))


class Adjustment(unittest.TestCase):
    def test_completed_groups(self):
        self.assertEqual(multiplier([]), 1.0)
        self.assertAlmostEqual(multiplier([[1, 4, 4, 100]]), 4 ** .75)
        self.assertAlmostEqual(multiplier([[1] * 4, [16] * 4]), 4 ** .75)

    def test_review_under_shift(self):
        case=example()
        initial=estimate(recent=[],**case)
        busy=estimate(recent=[[1.8]*4],**case)
        self.assertEqual(initial["decision"]["state"],"measure")
        self.assertEqual(busy["decision"]["state"],"over")
        self.assertEqual(busy["nominal_limit"],initial["nominal_limit"])
        self.assertEqual(initial,estimate(recent=[],**case))

    def test_reject_partial_or_invalid(self):
        for bad in [[[1,1,1]], [[1,0,1,1]], [[1,1,True,1]], [[1]*4]*3]:
            with self.assertRaises(ValueError):
                multiplier(bad)


if __name__=="__main__":
    unittest.main()
