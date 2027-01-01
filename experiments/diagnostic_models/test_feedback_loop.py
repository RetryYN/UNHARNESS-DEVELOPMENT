import copy
import unittest

from feedback_loop import (
    FeedbackLedger,
    evaluate_calibration_holdout,
    reconcile_stage18,
    rollback_model,
    route_counterexample,
    snapshot_model,
)
from prediction_check import freeze_prediction


def _sample_frozen(
    *,
    prediction_id: str = "pred-s18-001",
    target_version: str = "v1.0.0",
    environment: dict | None = None,
) -> dict:
    spec = {
        "prediction_id": prediction_id,
        "mode": "prospective",
        "target_version": target_version,
        "environment": environment or {"os": "windows", "python": "3.12", "runners": 2},
        "inputs": {"workflow": "ci", "queue_depth": 2},
        "baseline": {
            "wall_time_s": 100.0,
            "request_wait_s": 30.0,
            "disk_peak_mb": 500.0,
        },
        "proposal": "Enable parallel test shards",
        "predictions": {
            "wall_time_s": {
                "predicted": 60.0,
                "interval": [50.0, 70.0],
                "direction": "lower_is_better",
                "denominator": 100.0,
                "domain": "ci_parallel",
                "side_effect": False,
            },
            "request_wait_s": {
                "predicted": 20.0,
                "interval": [15.0, 25.0],
                "direction": "lower_is_better",
                "denominator": 30.0,
                "domain": "review_wait",
                "side_effect": False,
            },
            "disk_peak_mb": {
                "predicted": 480.0,
                "interval": [450.0, 510.0],
                "direction": "lower_is_better",
                "denominator": 500.0,
                "domain": "side_effect",
                "side_effect": True,
            },
        },
        "acceptance": {
            "max_abs_rel_error": 0.2,
            "max_delta_rel_error": 0.2,
            "require_interval_coverage": True,
        },
        "frozen_at": "2027-01-01T00:00:00+00:00",
    }
    return freeze_prediction(spec)


class TestFeedbackLoopLedgerAndReconciliation(unittest.TestCase):
    def test_four_categories_matched_cleanly(self):
        frozen = _sample_frozen()
        obs = {
            "target_version": "v1.0.0",
            "environment": {"os": "windows", "python": "3.12", "runners": 2},
            "actuals": {
                "wall_time_s": 62.0,
                "request_wait_s": 19.0,
                "disk_peak_mb": 490.0,
            },
            "observed_at": "2027-01-01T01:00:00+00:00",
        }
        rec = reconcile_stage18(frozen, obs)
        self.assertEqual(rec["categories"], [])
        self.assertFalse(rec["has_issue"])
        self.assertFalse(rec["authorize_handoff"])
        self.assertFalse(rec["authorize_merge"])
        self.assertEqual(rec["metric_classifications"]["wall_time_s"]["classifications"], ["matched"])

    def test_distinguishes_miss_missing_env_diff_and_unexpected_side_effect(self):
        frozen = _sample_frozen()
        obs = {
            "target_version": "v1.0.1",
            "environment": {"os": "windows", "python": "3.13", "runners": 2},
            "actuals": {
                "wall_time_s": 95.0,  # miss (outside [50, 70])
                "request_wait_s": None,  # missing
                "disk_peak_mb": 650.0,  # unexpected_side_effect (degraded above baseline 500)
                "temp_file_leak_count": 3,  # extra unpredicted metric
            },
            "unexpected_side_effects": [{"kind": "orphan_process", "count": 1}],
            "observed_at": "2027-01-01T01:00:00+00:00",
        }
        rec = reconcile_stage18(frozen, obs)
        self.assertEqual(
            rec["categories"],
            ["miss", "missing", "env_diff", "unexpected_side_effect"],
        )
        self.assertTrue(rec["version_mismatch"])
        self.assertIn("python", rec["env_diffs"])
        self.assertIn("miss", rec["metric_classifications"]["wall_time_s"]["classifications"])
        self.assertIn("missing", rec["metric_classifications"]["request_wait_s"]["classifications"])
        self.assertIn(
            "unexpected_side_effect",
            rec["metric_classifications"]["disk_peak_mb"]["classifications"],
        )
        self.assertEqual(rec["unexpected_side_effects"]["extra_unpredicted_metrics"], ["temp_file_leak_count"])
        self.assertEqual(len(rec["unexpected_side_effects"]["events"]), 1)

    def test_ledger_prevents_overwrite_and_mutation_of_past_predictions(self):
        frozen = _sample_frozen()
        original_snapshot = copy.deepcopy(frozen)
        ledger = FeedbackLedger()

        obs = {
            "target_version": "v1.0.0",
            "environment": {"os": "windows", "python": "3.12", "runners": 2},
            "actuals": {"wall_time_s": 90.0, "request_wait_s": 20.0, "disk_peak_mb": 480.0},
            "observed_at": "2027-01-01T01:00:00+00:00",
        }
        reconcile_stage18(frozen, obs, ledger=ledger, recorded_at="2027-01-01T01:05:00+00:00")
        self.assertEqual(len(ledger), 2)
        self.assertTrue(ledger.verify_chain())

        # Overwriting the same prediction_id is rejected.
        duplicate = _sample_frozen()
        with self.assertRaisesRegex(ValueError, "cannot be overwritten"):
            ledger.append_prediction(duplicate)

        # Mutating caller's returned copy does not affect stored record.
        retrieved = ledger.get_prediction("pred-s18-001")
        retrieved["baseline"]["wall_time_s"] = 9999.0
        self.assertEqual(ledger.get_prediction("pred-s18-001"), original_snapshot)
        self.assertTrue(ledger.verify_chain())

    def test_tampered_prediction_rejected(self):
        frozen = _sample_frozen()
        frozen["predictions"]["wall_time_s"]["predicted"] = 99.0
        obs = {
            "target_version": "v1.0.0",
            "environment": {"os": "windows", "python": "3.12", "runners": 2},
            "actuals": {"wall_time_s": 60.0, "request_wait_s": 20.0, "disk_peak_mb": 480.0},
        }
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            reconcile_stage18(frozen, obs)


class TestCounterexampleRouting(unittest.TestCase):
    def test_unknown_expectation_routes_to_requirements(self):
        frozen = _sample_frozen()
        obs = {
            "target_version": "v1.0.0",
            "environment": {"os": "windows", "python": "3.12", "runners": 2},
            "actuals": {"wall_time_s": 95.0, "request_wait_s": 20.0, "disk_peak_mb": 480.0},
        }
        rec = reconcile_stage18(frozen, obs)
        routed = route_counterexample(
            rec,
            link={
                "requirement_id": "F-034",
                "design_ref": "docs/design/process.md#stage-18",
                "repro_test": "test_wall_time_spike",
                "repro_executed": False,
                "expectation_known": False,
                "expected": None,
            },
        )
        self.assertEqual(routed["route"], "requirements")
        self.assertEqual(routed["route_reason"], "expectation_unknown")
        self.assertEqual(routed["requirement_ids"], ["F-034"])
        self.assertEqual(len(routed["pending_repro_tests"]), 1)
        self.assertEqual(routed["pending_repro_tests"][0]["status"], "pending")

    def test_unexecuted_repro_tests_carry_over_and_never_auto_drop(self):
        frozen = _sample_frozen(prediction_id="pred-s18-002")
        obs = {
            "target_version": "v1.0.0",
            "environment": {"os": "windows", "python": "3.12", "runners": 2},
            "actuals": {"wall_time_s": 95.0, "request_wait_s": 20.0, "disk_peak_mb": 480.0},
        }
        rec = reconcile_stage18(frozen, obs)
        first = route_counterexample(
            rec,
            link={
                "requirement_ids": ["UH-34", "F-034"],
                "design_ref": "docs/design/process.md#stage-18",
                "repro_test": "repro_old_timeout",
                "repro_executed": False,
                "expectation_known": True,
                "expected": "wall_time_s <= 70.0",
            },
        )
        self.assertEqual(first["route"], "design_and_regression")

        second = route_counterexample(
            rec,
            link={
                "requirement_id": "F-035",
                "design_ref": "docs/design/process.md#stage-18",
                "repro_test": "repro_new_spike",
                "repro_executed": False,
                "expectation_known": True,
                "expected": "request_wait_s <= 25.0",
            },
            previous_pending=first["pending_repro_tests"],
        )
        ids = {row["repro_id"]: row["carry_over_count"] for row in second["pending_repro_tests"]}
        self.assertEqual(ids, {"repro_old_timeout": 1, "repro_new_spike": 0})

        # Explicitly resolving the old repro test removes only that item.
        third = route_counterexample(
            rec,
            link={
                "requirement_id": "F-035",
                "design_ref": "docs/design/process.md#stage-18",
                "repro_test": "repro_new_spike",
                "repro_executed": True,
                "resolved_repro_ids": ["repro_old_timeout"],
                "expectation_known": True,
                "expected": "request_wait_s <= 25.0",
            },
            previous_pending=second["pending_repro_tests"],
        )
        self.assertEqual([r["repro_id"] for r in third["pending_repro_tests"]], ["repro_new_spike"])

    def test_invalid_requirement_id_rejected(self):
        frozen = _sample_frozen()
        obs = {
            "target_version": "v1.0.0",
            "environment": {"os": "windows", "python": "3.12", "runners": 2},
            "actuals": {"wall_time_s": 95.0, "request_wait_s": 20.0, "disk_peak_mb": 480.0},
        }
        rec = reconcile_stage18(frozen, obs)
        with self.assertRaisesRegex(ValueError, "invalid requirement id"):
            route_counterexample(rec, link={"requirement_id": "BAD-1", "expectation_known": False})


class TestHoldoutEvaluationAndRollback(unittest.TestCase):
    def _cal_samples(self) -> list[dict]:
        return [
            {"sample_id": "cal-1", "period": "2026-Q4", "actual_label": True},
            {"sample_id": "cal-2", "period": "2026-Q4", "actual_label": False},
        ]

    def test_leakage_overlap_rejected(self):
        cal = self._cal_samples()
        holdout = [
            {
                "sample_id": "cal-1",  # overlaps with calibration period!
                "period": "2027-Q1",
                "actual_label": True,
                "fixed_pred": True,
                "calibrated_pred": True,
                "fixed_cost": 1.0,
                "calibrated_cost": 1.0,
            }
        ]
        with self.assertRaisesRegex(ValueError, "data leakage detected"):
            evaluate_calibration_holdout(cal, holdout)

    def test_four_metrics_and_adopt_when_improved(self):
        cal = self._cal_samples()
        holdout = [
            # TP for both
            {"sample_id": "h-1", "period": "2027-Q1", "actual_label": True, "fixed_pred": True, "calibrated_pred": True, "fixed_cost": 10.0, "calibrated_cost": 8.0},
            # FN for fixed, TP for calibrated (opportunity loss reduced)
            {"sample_id": "h-2", "period": "2027-Q1", "actual_label": True, "fixed_pred": False, "calibrated_pred": True, "fixed_cost": 10.0, "calibrated_cost": 8.0},
            # FP for fixed, TN for calibrated (false approval reduced)
            {"sample_id": "h-3", "period": "2027-Q1", "actual_label": False, "fixed_pred": True, "calibrated_pred": False, "fixed_cost": 10.0, "calibrated_cost": 8.0},
            # TN for both
            {"sample_id": "h-4", "period": "2027-Q1", "actual_label": False, "fixed_pred": False, "calibrated_pred": False, "fixed_cost": 10.0, "calibrated_cost": 8.0},
        ]
        res = evaluate_calibration_holdout(cal, holdout, fixed_version="v1", calibrated_version="v2")
        self.assertEqual(res["overlap_count"], 0)
        self.assertAlmostEqual(res["fixed_metrics"]["accuracy"], 0.5)
        self.assertAlmostEqual(res["fixed_metrics"]["false_approval_rate"], 0.5)
        self.assertAlmostEqual(res["fixed_metrics"]["opportunity_loss_rate"], 0.5)
        self.assertAlmostEqual(res["fixed_metrics"]["measurement_cost"], 40.0)

        self.assertAlmostEqual(res["calibrated_metrics"]["accuracy"], 1.0)
        self.assertAlmostEqual(res["calibrated_metrics"]["false_approval_rate"], 0.0)
        self.assertAlmostEqual(res["calibrated_metrics"]["opportunity_loss_rate"], 0.0)
        self.assertAlmostEqual(res["calibrated_metrics"]["measurement_cost"], 32.0)

        self.assertEqual(res["decision"], "adopt_calibrated")
        self.assertEqual(res["recommended_model_version"], "v2")
        self.assertFalse(res["authorize_handoff"])
        self.assertFalse(res["authorize_merge"])

    def test_degradation_triggers_rollback_and_exact_restore(self):
        fixed_snap = snapshot_model("v1-fixed", {"threshold": 0.7, "weight_wait": 1.2})
        calibrated_active = snapshot_model("v2-calibrated", {"threshold": 0.4, "weight_wait": 2.5})

        cal = self._cal_samples()
        holdout = [
            # Calibrated creates a false approval on h-2 and higher cost.
            {"sample_id": "h-1", "period": "2027-Q1", "actual_label": True, "fixed_pred": True, "calibrated_pred": True, "fixed_cost": 5.0, "calibrated_cost": 9.0},
            {"sample_id": "h-2", "period": "2027-Q1", "actual_label": False, "fixed_pred": False, "calibrated_pred": True, "fixed_cost": 5.0, "calibrated_cost": 9.0},
        ]
        res = evaluate_calibration_holdout(
            cal,
            holdout,
            fixed_version=fixed_snap["version"],
            calibrated_version=calibrated_active["version"],
        )
        self.assertEqual(res["decision"], "rollback")
        self.assertEqual(res["recommended_model_version"], "v1-fixed")
        self.assertIn("accuracy", res["degraded_metrics"])
        self.assertIn("false_approval_rate", res["degraded_metrics"])
        self.assertIn("measurement_cost", res["degraded_metrics"])

        restored = rollback_model(calibrated_active, fixed_snap, reason=res["decision_reason"])
        self.assertEqual(restored["version"], fixed_snap["version"])
        self.assertEqual(restored["params"], fixed_snap["params"])
        self.assertEqual(restored["digest"], fixed_snap["digest"])
        self.assertTrue(restored["restored_exact_match"])
        self.assertEqual(restored["rolled_back_from"], "v2-calibrated")

    def test_rollback_rejects_tampered_snapshot(self):
        fixed_snap = snapshot_model("v1-fixed", {"threshold": 0.7})
        fixed_snap["params"]["threshold"] = 0.1
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            rollback_model({"version": "v2"}, fixed_snap, reason="degraded")


if __name__ == "__main__":
    unittest.main()
