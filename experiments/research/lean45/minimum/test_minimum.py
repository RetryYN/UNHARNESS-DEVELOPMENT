import unittest

import cost
import history
import study



def row():
    def samples(points):
        return {study.b.encode((n,w)):[3*n+7*cost.calls(n,w)] for n,w in points}
    return dict(initial=samples(study.b.INITIAL),pool=samples(study.b.POOL))


class ReductionTest(unittest.TestCase):
    def test_two_terms_and_tail(self):
        data = {(n,w):3*n+7*cost.calls(n,w) for n,w in study.ORDER[:3]}
        rates = cost.fit(data)
        self.assertAlmostEqual(rates[0],3)
        self.assertAlmostEqual(rates[1],7)
        self.assertAlmostEqual(cost.predict(rates,101,10),380)
        self.assertIsNone(cost.recommend((2,0),101,(4,8,16)))
        self.assertEqual(cost.recommend((0,2),100,(16,6,12)),6)

    def test_insufficient_or_bad_samples(self):
        for rows in [{},{(10,1):4},{(10,1):3,(20,1):8},{(10,0):3},{(10,2):-1}]:
            with self.assertRaises(ValueError):
                cost.fit(rows)
        self.assertEqual(cost.fit({(64,1):1,(64,32):10})[1],0)

    def test_standard_library_matches_reference(self):
        sample = study.b.values(row()["initial"],study.ORDER[:3])
        rates = cost.fit(sample)
        for n in study.LOADS:
            predicted = {w:3*n+7*cost.calls(n,w) for w in study.b.WIDTHS}
            for w,t in predicted.items():
                self.assertAlmostEqual(cost.predict(rates,n,w)/t,1,places=9)
            self.assertEqual(cost.recommend(rates,n,study.b.WIDTHS),study.m.recommend(predicted))

    def test_predeclared_inputs(self):
        self.assertEqual(set(study.ORDER),set(study.b.INITIAL))
        self.assertFalse(set(study.LOADS)&{n for n,_ in study.b.POOL+study.b.INITIAL+study.b.TEST})
        sample = row()
        slim = study.b.values(sample["initial"],study.ORDER[:3])
        chosen = next(v for k,v in study.models(sample) if k=="two3")
        self.assertEqual(list(chosen.values()),list(cost.fit(slim)))

    def test_history_window_and_reference(self):
        prior = [(False,20),(True,75),(False,120),(True,80)]
        self.assertEqual(history.estimate(prior,False,1),80)
        self.assertEqual(history.estimate(prior,False,3),120)
        for result in history.replay().values():
            self.assertEqual(result["ablation"]["10"],result["scores"]["gate"])

    def test_four_points_reproduce_choices(self):
        self.assertEqual(list(cost.POINTS),study.ORDER[:4])
        self.assertFalse(set(study.CONFIRM)&(set(study.LOADS)|{n for n,_ in study.b.POOL+study.b.INITIAL+study.b.TEST}))
        sample = row()
        seen = []
        def read(n,w):
            seen.append((n,w))
            return sample["initial"][f"{n}/{w}"][0]
        rates = cost.calibrate(read)
        self.assertEqual(tuple(seen),cost.POINTS)
        for n in study.CONFIRM:
            table = {w:3*n+7*cost.calls(n,w) for w in study.b.WIDTHS}
            self.assertEqual(cost.recommend(rates,n,study.b.WIDTHS),study.m.recommend(table))
