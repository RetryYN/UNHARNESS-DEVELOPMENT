import unittest
import follow
from study import read,CAL,TEST,old


class Comparisons(unittest.TestCase):
    def test_local_panel_never_silently_uses_examples(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch
        import study
        with TemporaryDirectory() as folder, patch.object(study, "INPUTS", Path(folder)):
            with self.assertRaises(FileNotFoundError):
                read("forecast")
            with self.assertRaises(KeyError):
                read("../unexpected")
            (Path(folder) / "cpu-obs.json").write_text('{"samples": {}}', encoding="utf-8")
            self.assertEqual(read("../accept86/cpu-obs"), {"samples": {}})

    def test_input_split(self):
        used=set(old.CAL+old.TEST+CAL+TEST)
        self.assertFalse(used.intersection(follow.NEW))
        self.assertEqual(len(set(follow.NEW)),6)

    def test_time_order(self):
        raw=read("follow-cpu")
        prices=follow.original()
        early=follow.simulate(raw,prices)
        for i,k in enumerate(raw):
            if i>=96:
                raw[k]=[t*2 for t in raw[k]]
        changed=follow.simulate(raw,prices)
        ids=list(raw)
        self.assertTrue(all(early[k]==changed[k] for k in ids[:100]))
        self.assertNotEqual(early[ids[100]],changed[ids[100]])

    def test_swapped_jobs_rejected(self):
        raw=read("follow-cpu")
        k=next(iter(raw))
        raw[k]=raw.pop(k)
        with self.assertRaises(ValueError):
            follow.simulate(raw,follow.original())

    def test_same_request_count(self):
        plans=follow.targets()
        self.assertEqual(sum(p["limit"] for p in plans),sum(p["point"] for p in plans))

    def test_paired_results(self):
        result = follow.score()
        control = result["control"]
        self.assertEqual(control["range"]["allocated"], control["flat"]["allocated"])
        self.assertEqual(control["range"]["within"]["n"], 24)
        self.assertEqual(result["chronological"]["coverage_after"]["n"], 192)
        plan = follow.targets()
        sample = read("follow-bundles")
        sample["samples"][0].pop()
        with self.assertRaises(ValueError):
            follow.equal_score(plan, sample)


if __name__=="__main__":
    unittest.main()
