"""No network, NumPy or scikit-learn needed for the standard test suite."""
import itertools
import unittest
from unittest.mock import patch

import ext_options as model
import ext_options_score as audit


class ExternalOptions(unittest.TestCase):
    def test_split(self):
        keys = ["".join(bits) for bits in itertools.product("01", repeat=7)]
        train, groups, omitted = model.plan("dummy", keys)
        self.assertIn(keys[0], train)
        self.assertIn(keys[1], train)
        seen = set(train)
        for base, cases in groups:
            self.assertIn(base, train)
            for target, (a,b) in cases.items():
                self.assertTrue({a,b} <= train)
                self.assertNotIn(target, seen)
                seen.add(target)
                self.assertEqual(sum(x!=y for x,y in zip(base,target)), 2)
                for v in (base,target):
                    for w in (a,b):
                        self.assertEqual(sum(x!=y for x,y in zip(v,w)), 1)
        self.assertFalse(seen.intersection(omitted))
        self.assertEqual(seen.union(omitted), set(keys))

    def test_hidden_unreadable_performance(self):
        keys = ["".join(bits) for bits in itertools.product("01", repeat=8)]
        known = model.plan("rise8", keys[:192])[0]
        raw = ",".join("abcdefgh")+",PERF\n" + "\n".join(
            ",".join(k)+(",10" if k in known else ",hidden") for k in keys[:192])
        with patch.object(model, "forecast", return_value={}) as fn:
            model.prepare("rise8", raw)
        self.assertEqual(set(fn.call_args.args[0]), known)

    def test_units_sign_and_choices(self):
        groups = [("base", {"a":None,"b":None})]
        true = dict(base=100, a=95, b=110)
        pred = dict(a=92, b=111)
        duration = audit.score(groups,pred,true,-1)
        capacity = audit.score(groups,pred,true,1)
        self.assertEqual((duration["improved"],duration["direction"]), (1,2))
        self.assertEqual((duration["within20"],capacity["within20"]), (0,1))
        self.assertEqual((duration["within5"],capacity["within5"]), (1,1))
        self.assertEqual(duration["gain_median_pct"],60.0)
