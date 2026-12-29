"""Replay without executing any benchmark or connecting to synthetic."""
import unittest
from unittest.mock import patch
import coverage_probe as sql
import identity_probe as git
import schedule_design_ci as ci
import schedule_design_score as score
import schedule_proposals as advice


class DesignCompletion(unittest.TestCase):
    def test_no_outcome_inputs(self):
        read = ci.load
        def safe(name):
            self.assertIn(name,("before","design","index","forecast"))
            return read(name)
        with patch.object(ci,"load",safe),patch.object(advice,"load",safe):
            self.assertEqual(ci.forecast(),read("forecast"))
            self.assertEqual(len(advice.generate()["ci"]), 7)

    def test_rows_and_overlap(self):
        idx = ci.load("index")
        ci.validate(idx)
        all_rows = [r for v in idx.values() for side in ("before","after") for r in v[side]["runs"]]
        self.assertEqual(len({r[2] for r in all_rows}),48)
        self.assertEqual(sum(r[3] for v in idx.values() for r in v["after"]["runs"]),6)
        idx["marker"]["after"]["runs"].append(idx["shard"]["after"]["runs"][0])
        with self.assertRaises(ValueError):
            ci.validate(idx)

    def test_old_only_cutoff(self):
        idx = ci.load("index")
        j = ci.load("before")["shard"]
        next(t[1] for t in j if isinstance(t[1],dict))["A"][2] = idx["shard"]["cut"]
        with self.assertRaises(ValueError):
            ci.panel(idx,"shard",j,"before")

    def test_job_shape_across_changes(self):
        idx = ci.load("index")
        jobs = ci.load("after")["shard"]
        sample = ci.panel(idx,"shard",jobs,"after")
        self.assertEqual(len(sample),4)
        self.assertNotIn("C",sample[0])
        del sample[0]["W3"]
        with self.assertRaises(ValueError):
            ci.panel(idx,"shard",jobs,"after")

    def test_missing_not_no_change(self):
        cases = advice.generate()["ci"]
        self.assertEqual(cases["early"]["design"],"hold")
        self.assertEqual(cases["marker"]["design"],"hold")
        self.assertEqual(cases["split"]["aided"],"keep")
        self.assertEqual(cases["notice"]["aided"],"prioritize")
        self.assertEqual(cases["shard"]["signal"]["last_before_aggregate"],{"W":4})

    def test_conflicting_scope(self):
        data = advice.generate()
        self.assertEqual(data["git"]["id0"]["aided"],"keep")
        self.assertEqual(data["git"]["id7"]["aided"],"prioritize")
        self.assertEqual(data["sql"]["stats-24000"]["aided"],"prioritize")
        self.assertEqual(data["sql"]["reads-24000"]["aided"],"keep")

    def test_negative_and_boundary(self):
        self.assertEqual(advice.priority(.05),"prioritize")
        self.assertEqual(advice.priority(.049),"keep")
        self.assertIsNone(score.compare(100,4,100,0)["pct"])
        row = score.compare(100,-5,100,0)
        self.assertEqual(row["pct"],100)
        self.assertTrue(row["choice"])
        self.assertFalse(row["correct"])

    def test_guard_probes(self):
        rows = git.load("forecast")["source"]["baseline"]
        rows[0][1] = 1
        with self.assertRaises(ValueError):
            git.checked(rows,True)
        meta = sql.load("design")
        meta["ref"] = "other"
        with self.assertRaises(ValueError):
            sql.predict(meta,sql.load("forecast")["profiles"])


class Predictions(unittest.TestCase):
    def test_separate_panels(self):
        data = score.score()
        self.assertEqual(len(data["fixtures"]), 16)
        self.assertEqual(data["pr_unseen"]["rows"]["shard"]["n"], [4, 3])

    def test_query_shape(self):
        from contextlib import closing
        with closing(sql.database(24, sql.load("design"))) as db:
            self.assertEqual(db.execute(sql.DROP).fetchone()[0], 12)
