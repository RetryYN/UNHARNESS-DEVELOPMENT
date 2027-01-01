import copy
import unittest

from prediction_check import (
    DOMAIN_METRICS,
    _evaluate_metric,
    evaluate_prediction,
    freeze_prediction,
    separate_domain_metrics,
    summarize_evaluations,
    verify_frozen,
)


def _sample_spec(mode: str = "prospective") -> dict:
    return {
        "prediction_id": f"pred-{mode}-001",
        "mode": mode,
        "target_version": "2182d67fe99165c5857f2d8e1c2cf541e06991d2",
        "environment": {"os": "windows", "python": "3.12", "runners": 4},
        "inputs": {"workflow": "ci", "queue_depth": 3},
        "baseline": {
            "wall_time_s": 100.0,
            "cumulative_resource_s": 200.0,
            "request_wait_s": 30.0,
            "startup_s": 10.0,
            "background_test_s": 40.0,
            "decision_s": 20.0,
            "recovery_time_s": 60.0,
            "missed_opportunity_count": 2.0,
            "disk_peak_mb": 500.0,
        },
        "proposal": "Split test shards across 2 workers",
        "predictions": {
            "wall_time_s": {
                "predicted": 60.0,
                "interval": [50.0, 70.0],
                "direction": "lower_is_better",
                "denominator": 100.0,
                "domain": "ci_parallel",
                "side_effect": False,
            },
            "cumulative_resource_s": {
                "predicted": 190.0,
                "interval": [175.0, 210.0],
                "direction": "lower_is_better",
                "denominator": 200.0,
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
            "startup_s": {
                "predicted": 8.0,
                "interval": [5.0, 12.0],
                "direction": "lower_is_better",
                "denominator": 10.0,
                "domain": "review_wait",
                "side_effect": False,
            },
            "background_test_s": {
                "predicted": 30.0,
                "interval": [25.0, 35.0],
                "direction": "lower_is_better",
                "denominator": 40.0,
                "domain": "review_wait",
                "side_effect": False,
            },
            "decision_s": {
                "predicted": 15.0,
                "interval": [10.0, 20.0],
                "direction": "lower_is_better",
                "denominator": 20.0,
                "domain": "review_wait",
                "side_effect": False,
            },
            "recovery_time_s": {
                "predicted": 45.0,
                "interval": [40.0, 55.0],
                "direction": "lower_is_better",
                "denominator": 60.0,
                "domain": "handoff",
                "side_effect": False,
            },
            "missed_opportunity_count": {
                "predicted": 1.0,
                "interval": [0.0, 2.0],
                "direction": "lower_is_better",
                "denominator": 2.0,
                "domain": "handoff",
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


def _good_actuals() -> dict:
    return {
        "wall_time_s": 58.0,
        "cumulative_resource_s": 192.0,
        "request_wait_s": 21.0,
        "startup_s": 9.0,
        "background_test_s": 29.0,
        "decision_s": 14.0,
        "recovery_time_s": 44.0,
        "missed_opportunity_count": 1.0,
        "disk_peak_mb": 490.0,
    }


class PredictionCheckTests(unittest.TestCase):
    def test_freeze_and_evaluate_prospective_never_authorizes_actions(self):
        frozen = freeze_prediction(_sample_spec("prospective"))
        result = evaluate_prediction(
            frozen,
            {
                "observed_at": "2027-01-01T01:00:00+00:00",
                "actuals": _good_actuals(),
                "stop_causes": {
                    "ci_parallel": {"cause": "queue_saturation", "observed": True},
                    "review_wait": {"cause": None, "observed": False},
                    "handoff": {"cause": None, "observed": False},
                },
            },
        )
        self.assertEqual(result["mode"], "prospective")
        self.assertEqual(result["decision"], "adopt_candidate")
        self.assertEqual(result["absolute_hit_rate"], 1.0)
        self.assertEqual(result["delta_hit_rate"], 1.0)
        self.assertEqual(result["interval_coverage_rate"], 1.0)
        self.assertGreater(result["mean_interval_width"], 0.0)
        self.assertEqual(result["side_effects"]["count"], 1)
        self.assertEqual(result["side_effects"]["degraded"], [])
        self.assertFalse(result["authorize_handoff"])
        self.assertFalse(result["authorize_merge"])
        self.assertEqual(result["domains"]["ci_parallel"]["stop_cause"], "queue_saturation")
        self.assertEqual(result["domains"]["review_wait"]["stop_cause"], "unknown")
        self.assertEqual(result["domains"]["handoff"]["stop_cause"], "unknown")

    def test_tampered_prediction_is_rejected(self):
        frozen = freeze_prediction(_sample_spec("prospective"))
        for mutate in (
            lambda d: d["predictions"]["wall_time_s"].__setitem__("predicted", 55.0),
            lambda d: d["predictions"]["wall_time_s"].__setitem__("interval", [40.0, 80.0]),
            lambda d: d["baseline"].__setitem__("wall_time_s", 120.0),
            lambda d: d.__setitem__("mode", "retrospective"),
            lambda d: d["acceptance"].__setitem__("max_abs_rel_error", 0.9),
        ):
            tampered = copy.deepcopy(frozen)
            mutate(tampered)
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                verify_frozen(tampered)
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                evaluate_prediction(tampered, {"actuals": _good_actuals()})

    def test_prospective_rejects_observation_before_freeze(self):
        frozen = freeze_prediction(_sample_spec("prospective"))
        with self.assertRaisesRegex(ValueError, "frozen before observation"):
            evaluate_prediction(
                frozen,
                {
                    "observed_at": "2026-12-31T23:59:59+00:00",
                    "actuals": _good_actuals(),
                },
            )

    def test_retrospective_and_prospective_are_summarized_separately(self):
        p_eval = evaluate_prediction(
            freeze_prediction(_sample_spec("prospective")),
            {"observed_at": "2027-01-01T01:00:00+00:00", "actuals": _good_actuals()},
        )
        r_actuals = _good_actuals()
        r_actuals["wall_time_s"] = 130.0  # degrades wall_time_s
        r_eval = evaluate_prediction(
            freeze_prediction(_sample_spec("retrospective")),
            {"observed_at": "2026-12-01T00:00:00+00:00", "actuals": r_actuals},
        )
        summary = summarize_evaluations([p_eval, r_eval])
        self.assertEqual(summary["prospective"]["count"], 1)
        self.assertEqual(summary["prospective"]["absolute_hit_rate"], 1.0)
        self.assertEqual(summary["retrospective"]["count"], 1)
        self.assertLess(summary["retrospective"]["absolute_hit_rate"], 1.0)
        self.assertFalse(summary["authorize_handoff"])
        self.assertFalse(summary["authorize_merge"])

        with self.assertRaisesRegex(ValueError, "cannot be mixed"):
            summarize_evaluations([p_eval, r_eval], expected_mode="prospective")

    def test_three_domains_keep_metrics_separate(self):
        ci = separate_domain_metrics(
            "ci_parallel",
            {"wall_time_s": 50.0, "cumulative_resource_s": 240.0},
            stop_cause=None,
            cause_observed=False,
        )
        review = separate_domain_metrics(
            "review_wait",
            {"request_wait_s": 10.0, "startup_s": 5.0, "background_test_s": None, "decision_s": 8.0},
            stop_cause=None,
            cause_observed=False,
        )
        handoff = separate_domain_metrics(
            "handoff",
            {"recovery_time_s": 30.0, "missed_opportunity_count": 1.0},
            stop_cause="context_lost",
            cause_observed=True,
        )
        self.assertEqual(tuple(ci["metrics"].keys()), DOMAIN_METRICS["ci_parallel"])
        self.assertTrue(ci["complete"])
        self.assertEqual(ci["stop_cause"], "unknown")
        self.assertEqual(tuple(review["metrics"].keys()), DOMAIN_METRICS["review_wait"])
        self.assertEqual(review["missing_metrics"], ["background_test_s"])
        self.assertFalse(review["complete"])
        self.assertEqual(review["stop_cause"], "unknown")
        self.assertEqual(tuple(handoff["metrics"].keys()), DOMAIN_METRICS["handoff"])
        self.assertEqual(handoff["stop_cause"], "context_lost")
        self.assertTrue(handoff["cause_observed"])

    def test_unobservable_stop_cause_cannot_be_guessed(self):
        with self.assertRaisesRegex(ValueError, "must be 'unknown'"):
            separate_domain_metrics(
                "ci_parallel",
                {"wall_time_s": 50.0, "cumulative_resource_s": 200.0},
                stop_cause="network_flake",
                cause_observed=False,
            )

    def test_mixed_improvement_and_degradation_holds(self):
        frozen = freeze_prediction(_sample_spec("prospective"))
        actuals = _good_actuals()
        # CI wall time improves, but cumulative resource consumption worsens.
        actuals["cumulative_resource_s"] = 250.0
        result = evaluate_prediction(frozen, {"actuals": actuals})
        self.assertIn("wall_time_s", result["improved_metrics"])
        self.assertIn("cumulative_resource_s", result["degraded_metrics"])
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(result["decision_reason"], "mixed_improvement_and_degradation")
        self.assertFalse(result["authorize_handoff"])
        self.assertFalse(result["authorize_merge"])

    def test_side_effect_degradation_with_primary_improvement_holds(self):
        frozen = freeze_prediction(_sample_spec("prospective"))
        actuals = _good_actuals()
        actuals["disk_peak_mb"] = 620.0
        result = evaluate_prediction(frozen, {"actuals": actuals})
        self.assertEqual(result["side_effects"]["degraded"], ["disk_peak_mb"])
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(result["decision_reason"], "mixed_improvement_and_degradation")

    def test_abs_hit_and_delta_hit_reported_separately(self):
        spec = _sample_spec("prospective")
        spec["predictions"] = {
            "wall_time_s": {
                "predicted": 98.0,
                "interval": [90.0, 110.0],
                "direction": "lower_is_better",
                "denominator": 100.0,
                "domain": "ci_parallel",
                "side_effect": False,
            }
        }
        spec["baseline"] = {"wall_time_s": 100.0}
        frozen = freeze_prediction(spec)
        # Error is 4/100 = 0.04 (within 0.2), but actual moved in the opposite direction.
        result = evaluate_prediction(frozen, {"actuals": {"wall_time_s": 102.0}})
        self.assertEqual(result["absolute_hit_rate"], 1.0)
        self.assertEqual(result["delta_hit_rate"], 0.0)
        self.assertEqual(result["decision"], "reject")

    def test_zero_denominator_and_missing_actuals_are_handled_safely(self):
        bad_spec = _sample_spec("prospective")
        bad_spec["predictions"]["wall_time_s"]["denominator"] = 0.0
        with self.assertRaisesRegex(ValueError, "positive finite number"):
            freeze_prediction(bad_spec)

        row_zero = _evaluate_metric(
            "wall_time_s",
            100.0,
            {
                "predicted": 60.0,
                "interval": [50.0, 70.0],
                "direction": "lower_is_better",
                "denominator": 0.0,
                "domain": "ci_parallel",
                "side_effect": False,
            },
            60.0,
            {"max_abs_rel_error": 0.2, "max_delta_rel_error": 0.2},
        )
        self.assertEqual(row_zero["status"], "invalid_denominator")
        self.assertIsNone(row_zero["abs_hit"])
        self.assertIsNone(row_zero["delta_hit"])

        frozen = freeze_prediction(_sample_spec("prospective"))
        missing_actuals = _good_actuals()
        missing_actuals["background_test_s"] = None
        result = evaluate_prediction(frozen, {"actuals": missing_actuals})
        self.assertIn("background_test_s", result["missing_metrics"])
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(result["decision_reason"], "missing_or_invalid_observation")

    def test_invalid_freeze_specs_are_rejected(self):
        spec = _sample_spec("prospective")
        del spec["target_version"]
        with self.assertRaisesRegex(ValueError, "missing required freeze fields"):
            freeze_prediction(spec)

        bad_interval = _sample_spec("prospective")
        bad_interval["predictions"]["wall_time_s"]["interval"] = [80.0, 50.0]
        with self.assertRaisesRegex(ValueError, "interval"):
            freeze_prediction(bad_interval)

        outside_interval = _sample_spec("prospective")
        outside_interval["predictions"]["wall_time_s"]["predicted"] = 85.0
        with self.assertRaisesRegex(ValueError, "lie within interval"):
            freeze_prediction(outside_interval)

        bad_mode = _sample_spec("prospective")
        bad_mode["mode"] = "post_hoc"
        with self.assertRaisesRegex(ValueError, "invalid mode"):
            freeze_prediction(bad_mode)


if __name__ == "__main__":
    unittest.main()
