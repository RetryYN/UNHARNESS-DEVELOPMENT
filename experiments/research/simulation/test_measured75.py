"""Regression cases for the data gates in both halves of the cross-check."""
from copy import deepcopy
from itertools import product
import unittest

import unharness74 as u
import verify74 as v
import measured75 as m


class MeasurementGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.f = u.frozen()
        cls.baseline = v.synthetic()

    def test_only_integer_zero_is_evidence(self):
        self.assertFalse(m.clean_ids({}))
        for a,b in product((0,1,None,False,"0",0.0),repeat=2):
            valid = type(a) is type(b) is int and a==b==0
            self.assertEqual(m.clean_ids(dict(missing=a,duplicates=b)),valid)

    def test_probe_and_selected_and_control(self):
        winner = self.f["chosen"]
        for table,key in (("wire",winner+"/inlet"),("wire","outside/"+winner+"/switch4"),
                          ("controls","8/8")):
            for a,b in product((None,0,1),repeat=2):
                raw = deepcopy(self.baseline)
                row = raw[table][key]
                row[v.WIRE.index("missing")] = a
                row[v.WIRE.index("duplicates")] = b
                out = v.integrated(self.f,raw)
                good = (a,b)==(0,0)
                self.assertEqual(out["validation"]["measurement_checks_passed"],good)
                self.assertFalse(out["execution_authorized"])
                if key==winner+"/inlet":
                    self.assertEqual(winner in out["views"]["infrastructure"]["matched"],good)
                if key.startswith("outside/"):
                    self.assertEqual(out["additional"][key]["complete"],good)

    def test_measurements_require_counters_forecasts_do_not(self):
        winner = self.f["chosen"]
        rows = {winner:{"inlet":v.forecast_rows(self.f)[winner+"/inlet"]}}
        self.assertEqual(u.assessment(rows,540)["selected"],winner)
        self.assertIsNone(m.assessment(rows,540)["selected"])

    def test_identity_does_not_hide_other_failures(self):
        rows = v.expanded_grid(self.baseline,u.design())
        before = m.assessment(rows,540)
        rows[u.BASE]["normal"]["duplicates"] = None
        after = m.assessment(rows,540)
        failed = after["missed"][u.BASE]
        self.assertEqual(failed,before["missed"][u.BASE]+["normal/identity"])
        self.assertEqual(len(failed),after["costs"][u.BASE]["missed"])

    def test_synthetic_observations_are_isolated(self):
        copy = v.synthetic()
        copy["controls"].clear()
        self.assertTrue(v.synthetic()["controls"])
        with self.assertRaises(ValueError):
            v.audit(self.f, copy)
