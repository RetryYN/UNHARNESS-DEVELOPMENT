import json
from pathlib import Path
import tempfile
import unittest

import delta_resource as dr


def sample(stage):
    return dict(stage=stage, environment={"study": 1}, records=[
        [b, k, w, [[0, w*1_000_000, 900_000] for _ in range(w)]]
        for b, k, w in dr.design(stage)])


class ResourceExperiment(unittest.TestCase):
    def test_frozen_training_and_extrapolation(self):
        self.assertEqual(dr.predict(10, 12, 4), 16)
        self.assertEqual(dr.predict(10, 9, 3), 10)
        self.assertEqual({w for _, _, w in dr.design("calibration")}, {1, 2})
        self.assertEqual({w for _, _, w in dr.design("evaluation")}, {1, 3, 4})
        with self.assertRaises(ValueError):
            dr.predict(0, 3, 4)

    def test_batch_uses_last_finish_and_all_workers(self):
        data = sample("calibration")
        for row in data["records"]:
            if row[2] == 2:
                row[3][1] = [900_000, 2_400_000, 900_000]
        self.assertEqual(dr.medians(data, "calibration")["copy"][2], 2.4)
        data["records"][0][3].pop()
        with self.assertRaises(ValueError):
            dr.medians(data, "calibration")

    def test_drift_and_deadband(self):
        row = dr.compare(100, 105, 200, 210)
        self.assertTrue(row["hit"])
        self.assertEqual(row["delta_ape"], 50)
        self.assertIsNone(dr.compare(100, 180, 100, 103)["delta_ape"])
        self.assertFalse(dr.compare(100, 110, 100, 95)["hit"])

    def test_freeze_without_holdout_and_detect_edits(self):
        with tempfile.TemporaryDirectory() as raw:
            root = Path(raw)
            def write(key, data):
                (root / f"resource-{key}.json").write_text(json.dumps(data), encoding="utf-8")
            write("calibration", sample("calibration"))
            write("forecast", dr.freeze(root))
            write("evaluation", sample("evaluation"))
            results = dr.score(root)
            self.assertEqual(results["linear"]["within20"], 10)
            self.assertEqual(results["constant"]["hits"], 0)
            self.assertEqual(results["cpu_only"]["hits"], 2)
            write("forecast", {})
            with self.assertRaises(ValueError):
                dr.verify(root)
