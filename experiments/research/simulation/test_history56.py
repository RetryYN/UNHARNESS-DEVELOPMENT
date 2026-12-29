import unittest

import evaluate as e
import history56 as h
import transfer
import study


class ForecastTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = e.evaluate()

    def test_commitments(self):
        used = set(sum(h.t.SETS,())+transfer.NEW+study.LOADS)
        used.update(n for n,_ in study.b.POOL+study.b.INITIAL+study.b.TEST)
        self.assertFalse(used.intersection(h.LOADS))
        self.assertTrue(set(h.budgets(h.development())).issubset(h.BUDGETS))

    def test_prior_scores(self):
        for row in h.development():
            self.assertEqual(set(row),set(map(str,h.BUDGETS)))
            self.assertLessEqual(row["48"]["saved_hit"],row["48"]["improved"])

    def test_prefix_only(self):
        first = h.old_samples()["A"]
        sparse = [[None]*8]
        for j in h.ORDER[:2]:
            sparse[0][j] = first[0][j]
        self.assertEqual(h.profile(sparse,2),h.profile(first,2))

    def test_consistency(self):
        for name,item in self.result.items():
            lim = item["limits"]
            self.assertLessEqual(lim["shared"],lim["by_width"])
            self.assertLessEqual(max(lim["by_width"],lim["by_item"]),lim["free"])
            self.assertLessEqual(lim["free"],lim["n"])
            for k,r in item["scores"].items():
                self.assertEqual(r["improved"],lim["n"])
                self.assertEqual(r["loads"],48*len(name))
                self.assertEqual(r["comparisons"],r["loads"]*8)
                self.assertEqual(r["loads"],sum(r[x] for x in ("exact","excess","miss","violate")))
                self.assertLessEqual(r["saved_hit"],lim["shared" if k=="four" else "by_item"])

    def test_repeated_history_choices(self):
        table = e.sensitivity(self.result)
        self.assertEqual([r["subsets"] for r in table.values()],[6,15,20,15,6])
        for r in table.values():
            self.assertLessEqual(r["all_ten"],min(r["pooled"],r["sqlite"],r["stream"]))
