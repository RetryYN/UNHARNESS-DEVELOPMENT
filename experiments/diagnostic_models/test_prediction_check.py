import copy
import json
import math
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
        "startup_s": 8.2,
        "background_test_s": 29.0,
        "decision_s": 14.0,
        "recovery_time_s": 44.0,
        "missed_opportunity_count": 1.0,
        "disk_peak_mb": 482.0,
    }


def _make_observation(
    frozen: dict,
    actuals: dict | None = None,
    *,
    observed_at: str | None = "2027-01-01T01:00:00+00:00",
    evaluated_at: str | None = "2027-01-01T02:00:00+00:00",
    stop_causes: dict | None = None,
    **overrides,
) -> dict:
    obs = {
        "prediction_id": frozen["prediction_id"],
        "target_version": frozen["target_version"],
        "digest": frozen["digest"],
        "environment": copy.deepcopy(frozen["environment"]),
        "inputs": copy.deepcopy(frozen["inputs"]),
        "observed_at": observed_at,
        "evaluated_at": evaluated_at,
        "actuals": _good_actuals() if actuals is None else actuals,
    }
    if stop_causes is not None:
        obs["stop_causes"] = stop_causes
    obs.update(overrides)
    return obs


def _single_metric_spec(
    *,
    name: str = "wall_time_s",
    domain: str = "ci_parallel",
    baseline: float = 100.0,
    predicted: float = 60.0,
    interval: list[float] | None = None,
    direction: str = "lower_is_better",
    denominator: float = 100.0,
    delta_denominator: float | None = None,
    acceptance: dict | None = None,
    extra: dict | None = None,
    mode: str = "prospective",
) -> dict:
    spec = _sample_spec(mode)
    spec["baseline"] = {name: baseline}
    entry = {
        "predicted": predicted,
        "interval": interval if interval is not None else [min(predicted, baseline) - 10.0, max(predicted, baseline) + 10.0],
        "direction": direction,
        "denominator": denominator,
        "domain": domain,
        "side_effect": domain == "side_effect",
    }
    if delta_denominator is not None:
        entry["delta_denominator"] = delta_denominator
    if extra:
        entry.update(extra)
    spec["predictions"] = {name: entry}
    if acceptance is not None:
        spec["acceptance"] = acceptance
    return spec


class PredictionCheckTests(unittest.TestCase):
    def test_freeze_and_evaluate_prospective_never_authorizes_actions(self):
        frozen = freeze_prediction(_sample_spec("prospective"))
        obs = _make_observation(
            frozen,
            stop_causes={
                "ci_parallel": {"cause": "queue_saturation", "observed": True},
                "review_wait": {"cause": None, "observed": False},
                "handoff": {"cause": None, "observed": False},
            },
        )
        result = evaluate_prediction(frozen, obs, expected_digest=frozen["digest"])
        self.assertEqual(result["mode"], "prospective")
        self.assertEqual(result["decision"], "adopt_candidate")
        self.assertEqual(result["decision_reason"], "criteria_met")
        self.assertTrue(result["binding_ok"])
        self.assertEqual(result["binding_errors"], [])
        self.assertEqual(result["timestamp_errors"], [])
        self.assertEqual(result["absolute_hit_rate"], 1.0)
        self.assertEqual(result["delta_hit_rate"], 1.0)
        self.assertEqual(result["interval_coverage_rate"], 1.0)
        self.assertEqual(result["evaluated_metric_count"], 9)
        self.assertEqual(result["missing_metric_count"], 0)
        self.assertIn("s", result["interval_widths_by_unit"])
        self.assertIn("count", result["interval_widths_by_unit"])
        self.assertIn("mb", result["interval_widths_by_unit"])
        self.assertIn("wall_time_s", result["interval_widths_by_metric"])
        self.assertEqual(result["interval_widths_by_metric"]["wall_time_s"]["width"], 20.0)
        self.assertEqual(result["interval_widths_by_metric"]["wall_time_s"]["unit"], "s")
        self.assertNotIn("mean_interval_width", result)
        self.assertEqual(result["side_effects"]["count"], 1)
        self.assertEqual(result["side_effects"]["degraded"], [])
        self.assertFalse(result["authorize_handoff"])
        self.assertFalse(result["authorize_merge"])
        self.assertEqual(result["domains"]["ci_parallel"]["stop_cause"], "queue_saturation")
        self.assertTrue(result["domains"]["ci_parallel"]["cause_observed"])
        self.assertEqual(result["domains"]["review_wait"]["stop_cause"], "unknown")
        self.assertEqual(result["domains"]["handoff"]["stop_cause"], "unknown")

    def test_tampered_prediction_is_rejected_all_fields(self):
        frozen = freeze_prediction(_sample_spec("prospective"))
        mutations = (
            lambda d: d["predictions"]["wall_time_s"].__setitem__("predicted", 55.0),
            lambda d: d["predictions"]["wall_time_s"].__setitem__("interval", [40.0, 80.0]),
            lambda d: d["predictions"]["wall_time_s"].__setitem__("denominator", 50.0),
            lambda d: d["predictions"]["wall_time_s"].__setitem__("direction", "higher_is_better"),
            lambda d: d["baseline"].__setitem__("wall_time_s", 120.0),
            lambda d: d.__setitem__("mode", "retrospective"),
            lambda d: d.__setitem__("target_version", "deadbeef"),
            lambda d: d.__setitem__("frozen_at", "2027-01-01T00:05:00+00:00"),
            lambda d: d["environment"].__setitem__("runners", 8),
            lambda d: d["inputs"].__setitem__("queue_depth", 99),
            lambda d: d["acceptance"].__setitem__("max_abs_rel_error", 0.9),
        )
        for mutate in mutations:
            tampered = copy.deepcopy(frozen)
            mutate(tampered)
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                verify_frozen(tampered)
            with self.assertRaisesRegex(ValueError, "digest mismatch"):
                evaluate_prediction(tampered, _make_observation(frozen))

    def test_resigned_invalid_spec_and_expected_digest_mismatch(self):
        import hashlib

        # Resigned spec with inverted interval must still fail verify_frozen & evaluate_prediction
        bad = _sample_spec("prospective")
        bad["predictions"]["wall_time_s"]["interval"] = [90.0, 10.0]
        canonical = json.dumps(bad, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
        bad["digest"] = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        with self.assertRaisesRegex(ValueError, "interval"):
            verify_frozen(bad)
        with self.assertRaisesRegex(ValueError, "interval"):
            evaluate_prediction(bad, _make_observation(bad))

        # Valid frozen record with wrong expected_digest must fail
        frozen = freeze_prediction(_sample_spec("prospective"))
        with self.assertRaisesRegex(ValueError, "expected digest mismatch"):
            verify_frozen(frozen, expected_digest="0" * 64)
        with self.assertRaisesRegex(ValueError, "expected digest mismatch"):
            evaluate_prediction(frozen, _make_observation(frozen), expected_digest="0" * 64)

    def test_timestamp_validation_and_ordering(self):
        # Naive frozen_at rejected at freeze time (Finding 1, Low 12)
        naive_spec = _sample_spec("prospective")
        naive_spec["frozen_at"] = "2027-01-01T00:00:00"
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            freeze_prediction(naive_spec)

        later_spec = _sample_spec("prospective")
        later_spec["frozen_at"] = "later"
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            freeze_prediction(later_spec)

        frozen = freeze_prediction(_sample_spec("prospective"))

        # Missing / invalid / naive observed_at or evaluated_at -> hold
        for obs_at, eval_at, expected_reason in (
            (None, "2027-01-01T02:00:00+00:00", "invalid_or_naive_observed_at"),
            ("yesterday", "2027-01-01T02:00:00+00:00", "invalid_or_naive_observed_at"),
            (0, "2027-01-01T02:00:00+00:00", "invalid_or_naive_observed_at"),
            ("2027-01-01T01:00:00", "2027-01-01T02:00:00+00:00", "invalid_or_naive_observed_at"),
            ("2027-01-01T01:00:00+00:00", None, "invalid_or_naive_evaluated_at"),
            ("2027-01-01T01:00:00+00:00", "2027-01-01T02:00:00", "invalid_or_naive_evaluated_at"),
            ("2026-12-31T23:59:59+00:00", "2027-01-01T02:00:00+00:00", "observation_before_freeze"),
            ("2099-01-01T00:00:00+00:00", "2027-01-01T02:00:00+00:00", "observation_after_evaluation"),
        ):
            obs = _make_observation(frozen, observed_at=obs_at, evaluated_at=eval_at)
            res = evaluate_prediction(frozen, obs)
            self.assertEqual(res["decision"], "hold", msg=(obs_at, eval_at))
            self.assertEqual(res["decision_reason"], expected_reason, msg=(obs_at, eval_at))

        # Conflicting evaluated_at arg vs observation field -> hold
        obs = _make_observation(frozen, evaluated_at="2027-01-01T02:00:00+00:00")
        res = evaluate_prediction(frozen, obs, evaluated_at="2027-01-01T03:00:00+00:00")
        self.assertEqual(res["decision"], "hold")
        self.assertIn("evaluated_at_mismatch", res["binding_errors"])

        # Retrospective allows observed_at < frozen_at when observed_at <= evaluated_at
        retro = freeze_prediction(_sample_spec("retrospective"))
        res_retro = evaluate_prediction(
            retro,
            _make_observation(
                retro,
                observed_at="2026-12-01T00:00:00+00:00",
                evaluated_at="2027-01-02T00:00:00+00:00",
            ),
        )
        self.assertEqual(res_retro["decision"], "adopt_candidate")

    def test_observation_binding_required(self):
        frozen = freeze_prediction(_sample_spec("prospective"))
        for key, bad_val in (
            ("prediction_id", "other-pred"),
            ("target_version", "other-version"),
            ("digest", "f" * 64),
            ("environment", {"os": "linux", "python": "3.12", "runners": 4}),
            ("inputs", {"workflow": "ci", "queue_depth": 999}),
        ):
            obs_missing = _make_observation(frozen)
            del obs_missing[key]
            res_missing = evaluate_prediction(frozen, obs_missing)
            self.assertEqual(res_missing["decision"], "hold")
            self.assertEqual(res_missing["decision_reason"], "observation_binding_mismatch")
            self.assertFalse(res_missing["binding_ok"])

            obs_bad = _make_observation(frozen, **{key: bad_val})
            res_bad = evaluate_prediction(frozen, obs_bad)
            self.assertEqual(res_bad["decision"], "hold")
            self.assertEqual(res_bad["decision_reason"], "observation_binding_mismatch")
            self.assertFalse(res_bad["binding_ok"])

    def test_acceptance_criteria_enforced_and_strict(self):
        # Empty / unknown / invalid acceptance rejected at freeze time
        for bad_acc in (
            {},
            {"max_abs_rel_err": 0.2},
            {"unknown_key": 1},
            {"require_interval_coverage": None},
            {"require_interval_coverage": "false"},
            {"require_interval_coverage": 0},
            {"min_abs_hit_rate": 1.5},
            {"min_delta_hit_rate": -0.1},
            {"min_interval_coverage": 2.0},
            {"neutral_band": -1.0},
        ):
            spec = _sample_spec("prospective")
            spec["acceptance"] = bad_acc
            with self.assertRaises(ValueError, msg=repr(bad_acc)):
                freeze_prediction(spec)

        # Finding 3 case 1: baseline 100, predicted 60, interval [1, 99], tol 0.01, actual 98
        spec = _single_metric_spec(
            baseline=100.0,
            predicted=60.0,
            interval=[1.0, 99.0],
            denominator=100.0,
            acceptance={
                "max_abs_rel_error": 0.01,
                "max_delta_rel_error": 0.01,
                "require_interval_coverage": True,
            },
        )
        frozen = freeze_prediction(spec)
        res = evaluate_prediction(frozen, _make_observation(frozen, actuals={"wall_time_s": 98.0}))
        self.assertEqual(res["absolute_hit_rate"], 0.0)
        self.assertEqual(res["delta_hit_rate"], 0.0)
        self.assertEqual(res["decision"], "hold")
        self.assertIn("abs_hit_rate_not_met", res["failed_criteria"])
        self.assertIn("delta_hit_rate_not_met", res["failed_criteria"])

        # Finding 3 case 2: require_interval_coverage=False still enforces hit rate criteria
        spec2 = _single_metric_spec(
            baseline=100.0,
            predicted=60.0,
            interval=[50.0, 70.0],
            denominator=100.0,
            acceptance={
                "max_abs_rel_error": 0.2,
                "max_delta_rel_error": 0.2,
                "require_interval_coverage": False,
            },
        )
        frozen2 = freeze_prediction(spec2)
        res2 = evaluate_prediction(frozen2, _make_observation(frozen2, actuals={"wall_time_s": 99.9}))
        self.assertEqual(res2["interval_coverage_rate"], 0.0)
        self.assertEqual(res2["decision"], "hold")
        self.assertIn("abs_hit_rate_not_met", res2["failed_criteria"])

        # Interval coverage holds when require_interval_coverage=True and actual outside interval
        spec3 = _single_metric_spec(
            baseline=100.0,
            predicted=60.0,
            interval=[55.0, 65.0],
            denominator=100.0,
            acceptance={
                "max_abs_rel_error": 0.2,
                "max_delta_rel_error": 0.2,
                "require_interval_coverage": True,
            },
        )
        frozen3 = freeze_prediction(spec3)
        res3 = evaluate_prediction(frozen3, _make_observation(frozen3, actuals={"wall_time_s": 68.0}))
        self.assertEqual(res3["absolute_hit_rate"], 1.0)
        self.assertEqual(res3["delta_hit_rate"], 1.0)
        self.assertEqual(res3["interval_coverage_rate"], 0.0)
        self.assertEqual(res3["decision"], "hold")
        self.assertEqual(res3["decision_reason"], "interval_coverage_not_met")

    def test_neutral_band_prevents_tiny_regression_false_reject(self):
        # Finding 20: baseline 100, predicted 100, interval [95, 105], actual 100.0001
        spec = _single_metric_spec(
            baseline=100.0,
            predicted=100.0,
            interval=[95.0, 105.0],
            denominator=100.0,
            acceptance={
                "max_abs_rel_error": 0.2,
                "max_delta_rel_error": 0.2,
                "neutral_band": 0.01,
            },
        )
        frozen = freeze_prediction(spec)
        res = evaluate_prediction(frozen, _make_observation(frozen, actuals={"wall_time_s": 100.0001}))
        self.assertEqual(res["metrics"]["wall_time_s"]["outcome"], "unchanged")
        self.assertEqual(res["degraded_metrics"], [])
        self.assertEqual(res["decision"], "hold")
        self.assertEqual(res["decision_reason"], "no_improvement_observed")

    def test_unpredicted_metric_degradation_is_detected(self):
        # Finding 4: baseline has cumulative_resource_s & disk_peak_mb, removed from predictions
        spec = _sample_spec("prospective")
        del spec["predictions"]["cumulative_resource_s"]
        del spec["predictions"]["disk_peak_mb"]
        frozen = freeze_prediction(spec)
        actuals = _good_actuals()
        actuals["cumulative_resource_s"] = 9999.0
        actuals["disk_peak_mb"] = 9999.0
        res = evaluate_prediction(frozen, _make_observation(frozen, actuals=actuals))
        self.assertIn("cumulative_resource_s", res["unpredicted_metrics"])
        self.assertIn("disk_peak_mb", res["unpredicted_metrics"])
        self.assertEqual(res["unpredicted_degraded_metrics"], ["cumulative_resource_s", "disk_peak_mb"])
        self.assertEqual(res["decision"], "hold")
        self.assertEqual(res["decision_reason"], "mixed_improvement_and_degradation")

    def test_retrospective_and_prospective_summary_mode_dedup_and_counts(self):
        p_frozen = freeze_prediction(_sample_spec("prospective"))
        p_eval = evaluate_prediction(p_frozen, _make_observation(p_frozen))

        r_frozen = freeze_prediction(_sample_spec("retrospective"))
        r_actuals = _good_actuals()
        r_actuals["wall_time_s"] = 130.0
        r_actuals["background_test_s"] = None
        r_eval = evaluate_prediction(
            r_frozen,
            _make_observation(
                r_frozen,
                actuals=r_actuals,
                observed_at="2026-12-01T00:00:00+00:00",
                evaluated_at="2027-01-02T00:00:00+00:00",
            ),
        )

        summary = summarize_evaluations([p_eval, r_eval], frozen_records=[p_frozen, r_frozen])
        self.assertEqual(summary["prospective"]["count"], 1)
        self.assertEqual(summary["prospective"]["evaluated_metric_count"], 9)
        self.assertEqual(summary["prospective"]["missing_metric_count"], 0)
        self.assertEqual(summary["prospective"]["absolute_hit_rate"], 1.0)
        self.assertEqual(summary["retrospective"]["count"], 1)
        self.assertEqual(summary["retrospective"]["evaluated_metric_count"], 8)
        self.assertEqual(summary["retrospective"]["missing_metric_count"], 1)
        self.assertLess(summary["retrospective"]["absolute_hit_rate"], 1.0)
        self.assertIn("s", summary["prospective"]["interval_widths_by_unit"])
        self.assertFalse(summary["authorize_handoff"])
        self.assertFalse(summary["authorize_merge"])

        # Finding 6: spoofing mode in evaluation dict rejected when frozen_records supplied
        spoofed = copy.deepcopy(r_eval)
        spoofed["mode"] = "prospective"
        with self.assertRaisesRegex(ValueError, "does not match frozen record mode"):
            summarize_evaluations([spoofed], frozen_records=[r_frozen])

        # Finding 6: duplicate prediction_id rejected
        with self.assertRaisesRegex(ValueError, "duplicate prediction_id"):
            summarize_evaluations([p_eval, copy.deepcopy(p_eval)], frozen_records=[p_frozen])

        with self.assertRaisesRegex(ValueError, "cannot be mixed"):
            summarize_evaluations([p_eval, r_eval], frozen_records=[p_frozen, r_frozen], expected_mode="prospective")

    def test_denominator_bounds_and_delta_denominator_separation(self):
        # Finding 7: extreme denominators rejected (both ratio and absolute bounds)
        for bad_denom in (0.0, -10.0, 1e12, 1e-300, 5e-324):
            spec = _single_metric_spec(denominator=bad_denom)
            with self.assertRaises(ValueError, msg=repr(bad_denom)):
                freeze_prediction(spec)

        # Isolate MIN_ABS_DENOMINATOR (valid ratio 1e-3, but denom < 1e-12)
        tiny_abs = _single_metric_spec(
            name="custom_tiny",
            domain="ci_parallel",
            baseline=1e-10,
            predicted=1e-10,
            interval=[0.0, 2e-10],
            denominator=1e-13,
        )
        with self.assertRaisesRegex(ValueError, "too small"):
            freeze_prediction(tiny_abs)

        # Isolate MAX_ABS_DENOMINATOR (valid ratio 100, but denom > 1e9)
        huge_abs = _single_metric_spec(
            name="custom_huge",
            domain="ci_parallel",
            baseline=1e8,
            predicted=1e8,
            interval=[0.0, 2e8],
            denominator=1e10,
        )
        with self.assertRaisesRegex(ValueError, "too large"):
            freeze_prediction(huge_abs)

        # Isolate MIN_DENOMINATOR_RATIO (denom >= 1e-12, but denom / scale = 1e-7 < 1e-6)
        tiny_ratio = _single_metric_spec(
            name="custom_tiny_ratio",
            domain="ci_parallel",
            baseline=1e6,
            predicted=1e6,
            interval=[0.0, 2e6],
            denominator=0.1,
        )
        with self.assertRaisesRegex(ValueError, "ratio to scale is too small"):
            freeze_prediction(tiny_ratio)

        # Direct _evaluate_metric check for invalid denominator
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

        # Finding 8: baseline 100, predicted 99, actual 85, denominator 100
        # abs_error=14 -> abs_rel_error=0.14 (hit), delta_error=14 / |pred_delta=1| = 14.0 (miss!)
        spec_d = _single_metric_spec(
            baseline=100.0,
            predicted=99.0,
            interval=[80.0, 105.0],
            denominator=100.0,
            acceptance={"max_abs_rel_error": 0.2, "max_delta_rel_error": 0.2},
        )
        frozen_d = freeze_prediction(spec_d)
        res_d = evaluate_prediction(frozen_d, _make_observation(frozen_d, actuals={"wall_time_s": 85.0}))
        row = res_d["metrics"]["wall_time_s"]
        self.assertAlmostEqual(row["abs_rel_error"], 0.14)
        self.assertTrue(row["abs_hit"])
        self.assertAlmostEqual(row["delta_rel_error"], 14.0)
        self.assertFalse(row["delta_hit"])
        self.assertEqual(res_d["decision"], "hold")
        self.assertEqual(res_d["decision_reason"], "delta_hit_rate_not_met")

    def test_negative_zero_overflow_nan_inf_bool_and_unified_invalid_actual(self):
        # Finding 9: negative baseline/predicted/interval rejected at freeze for non-negative metric
        for field_mut in (
            lambda s: s["baseline"].__setitem__("wall_time_s", -10.0),
            lambda s: s["predictions"]["wall_time_s"].__setitem__("predicted", -1.0),
            lambda s: s["predictions"]["wall_time_s"].__setitem__("interval", [-5.0, 10.0]),
        ):
            s = _sample_spec("prospective")
            field_mut(s)
            with self.assertRaises(ValueError):
                freeze_prediction(s)

        # Low 13: huge integer (10**400) rejected cleanly without OverflowError
        for huge_mut in (
            lambda s: s["predictions"]["wall_time_s"].__setitem__("predicted", 10**400),
            lambda s: s["predictions"]["wall_time_s"].__setitem__("denominator", 10**400),
            lambda s: s["baseline"].__setitem__("wall_time_s", 10**400),
        ):
            s = _sample_spec("prospective")
            huge_mut(s)
            with self.assertRaises(ValueError):
                freeze_prediction(s)

        # Low 23: infinite interval width rejected (isolated from denominator checks)
        huge_width = _single_metric_spec(
            name="custom_delta",
            domain="ci_parallel",
            baseline=0.0,
            predicted=0.0,
            interval=[-1e308, 1e308],
            denominator=1.0,
            extra={"non_negative": False},
        )
        with self.assertRaisesRegex(ValueError, "interval width must be finite"):
            freeze_prediction(huge_width)

        row_huge_width = _evaluate_metric(
            "custom_delta",
            0.0,
            {
                "predicted": 0.0,
                "interval": [-1e308, 1e308],
                "direction": "lower_is_better",
                "denominator": 1.0,
                "domain": "side_effect",
                "side_effect": False,
                "non_negative": False,
            },
            0.0,
            {},
        )
        self.assertEqual(row_huge_width["status"], "invalid_spec")

        # Low 14: invalid actuals handled uniformly across wall_time_s and disk_peak_mb
        frozen = freeze_prediction(_sample_spec("prospective"))
        for bad_actual in (-5.0, float("nan"), float("inf"), float("-inf"), "58", True, False, 10**400):
            for metric in ("wall_time_s", "disk_peak_mb"):
                actuals = _good_actuals()
                actuals[metric] = bad_actual
                res = evaluate_prediction(frozen, _make_observation(frozen, actuals=actuals))
                self.assertEqual(res["metrics"][metric]["status"], "invalid_actual", msg=(metric, bad_actual))
                self.assertEqual(res["decision"], "hold", msg=(metric, bad_actual))
                self.assertEqual(res["decision_reason"], "missing_or_invalid_observation")

        # Low 21: zero on time metric (allow_zero default False) is implausible_zero -> hold
        zero_time_actuals = _good_actuals()
        zero_time_actuals["wall_time_s"] = 0.0
        res_zero_time = evaluate_prediction(frozen, _make_observation(frozen, actuals=zero_time_actuals))
        self.assertEqual(res_zero_time["metrics"]["wall_time_s"]["status"], "implausible_zero")
        self.assertEqual(res_zero_time["decision"], "hold")

        # Count metric allows legitimate 0 (not implausible_zero)
        zero_count_actuals = _good_actuals()
        zero_count_actuals["missed_opportunity_count"] = 0.0
        res_zero_count = evaluate_prediction(frozen, _make_observation(frozen, actuals=zero_count_actuals))
        self.assertEqual(res_zero_count["metrics"]["missed_opportunity_count"]["status"], "evaluated")
        self.assertEqual(res_zero_count["metrics"]["missed_opportunity_count"]["outcome"], "improved")
        self.assertEqual(res_zero_count["decision"], "hold")
        self.assertIn("abs_hit_rate_not_met", res_zero_count["failed_criteria"])
        self.assertIn("delta_hit_rate_not_met", res_zero_count["failed_criteria"])

    def test_higher_is_better_direction_and_delta_sign(self):
        spec = _single_metric_spec(
            name="throughput_rps",
            domain="ci_parallel",
            baseline=100.0,
            predicted=120.0,
            interval=[110.0, 130.0],
            direction="higher_is_better",
            denominator=100.0,
            extra={"non_negative": True, "allow_zero": False},
        )
        frozen = freeze_prediction(spec)
        res_good = evaluate_prediction(frozen, _make_observation(frozen, actuals={"throughput_rps": 122.0}))
        self.assertEqual(res_good["metrics"]["throughput_rps"]["outcome"], "improved")
        self.assertEqual(res_good["decision"], "adopt_candidate")

        res_bad = evaluate_prediction(frozen, _make_observation(frozen, actuals={"throughput_rps": 90.0}))
        self.assertEqual(res_bad["metrics"]["throughput_rps"]["outcome"], "degraded")
        self.assertEqual(res_bad["decision"], "reject")

    def test_stop_causes_strict_bool_unknown_domains_and_japanese_unknown(self):
        frozen = freeze_prediction(_sample_spec("prospective"))

        # Finding 10: string "false" / "no" rejected
        for bad_obs in ("false", "no", "true", 0, 1, None):
            with self.assertRaisesRegex(ValueError, r"stop_causes\['ci_parallel'\]\.observed must be a bool"):
                evaluate_prediction(
                    frozen,
                    _make_observation(frozen, stop_causes={"ci_parallel": {"cause": "flake", "observed": bad_obs}}),
                )

        # Low 22: typo domain name rejected
        with self.assertRaisesRegex(ValueError, "unknown stop_causes domains"):
            evaluate_prediction(
                frozen,
                _make_observation(frozen, stop_causes={"ci": {"cause": "flake", "observed": True}}),
            )

        # Low 22: Japanese "不明" normalized to unknown & cause_observed False
        res_jp = evaluate_prediction(
            frozen,
            _make_observation(frozen, stop_causes={"ci_parallel": {"cause": "不明", "observed": True}}),
        )
        self.assertEqual(res_jp["domains"]["ci_parallel"]["stop_cause"], "unknown")
        self.assertFalse(res_jp["domains"]["ci_parallel"]["cause_observed"])

        # Unobservable cause cannot be guessed
        with self.assertRaisesRegex(ValueError, "must be 'unknown'"):
            separate_domain_metrics(
                "ci_parallel",
                {"wall_time_s": 50.0, "cumulative_resource_s": 200.0},
                stop_cause="network_flake",
                cause_observed=False,
            )

    def test_empty_fields_non_string_keys_and_domain_mismatch(self):
        # Low 16: empty environment / inputs / proposal rejected
        for field in ("environment", "inputs", "proposal"):
            for empty_val in ("", "   ", {}, [], 0, False, None):
                s = _sample_spec("prospective")
                s[field] = empty_val
                with self.assertRaises(ValueError, msg=(field, empty_val)):
                    freeze_prediction(s)

        # Low 15: int keys in inputs / environment rejected (prevents JSON round-trip digest mismatch)
        s_int_key = _sample_spec("prospective")
        s_int_key["inputs"] = {10: "a", 9: "b"}
        with self.assertRaisesRegex(ValueError, "string keys"):
            freeze_prediction(s_int_key)

        # Low 24: int metric name in predictions/baseline rejected
        s_int_metric = _sample_spec("prospective")
        s_int_metric["baseline"][1] = 10.0
        s_int_metric["predictions"][1] = {
            "predicted": 5.0,
            "interval": [1.0, 10.0],
            "direction": "lower_is_better",
            "denominator": 10.0,
            "domain": "side_effect",
        }
        with self.assertRaisesRegex(ValueError, "string keys"):
            freeze_prediction(s_int_metric)

        # Low 17: domain mismatch with DOMAIN_METRICS rejected
        s_bad_domain = _sample_spec("prospective")
        s_bad_domain["predictions"]["wall_time_s"]["domain"] = "handoff"
        with self.assertRaisesRegex(ValueError, "belongs to domain"):
            freeze_prediction(s_bad_domain)

    def test_json_roundtrip_preserves_valid_digest(self):
        frozen = freeze_prediction(_sample_spec("prospective"))
        reloaded = json.loads(json.dumps(frozen))
        verified = verify_frozen(reloaded, expected_digest=frozen["digest"])
        self.assertEqual(verified["prediction_id"], frozen["prediction_id"])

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

    def test_mixed_improvement_and_side_effect_degradation_hold(self):
        frozen = freeze_prediction(_sample_spec("prospective"))
        actuals = _good_actuals()
        actuals["cumulative_resource_s"] = 250.0
        res1 = evaluate_prediction(frozen, _make_observation(frozen, actuals=actuals))
        self.assertEqual(res1["decision"], "hold")
        self.assertEqual(res1["decision_reason"], "mixed_improvement_and_degradation")

        actuals2 = _good_actuals()
        actuals2["disk_peak_mb"] = 620.0
        res2 = evaluate_prediction(frozen, _make_observation(frozen, actuals=actuals2))
        self.assertEqual(res2["side_effects"]["degraded"], ["disk_peak_mb"])
        self.assertEqual(res2["decision"], "hold")
        self.assertEqual(res2["decision_reason"], "mixed_improvement_and_degradation")

    def test_abs_hit_and_delta_hit_opposite_direction_rejects(self):
        spec = _single_metric_spec(
            baseline=100.0,
            predicted=98.0,
            interval=[90.0, 110.0],
            denominator=100.0,
            delta_denominator=100.0,
        )
        frozen = freeze_prediction(spec)
        res = evaluate_prediction(frozen, _make_observation(frozen, actuals={"wall_time_s": 102.0}))
        self.assertEqual(res["absolute_hit_rate"], 1.0)
        self.assertEqual(res["delta_hit_rate"], 0.0)
        self.assertEqual(res["decision"], "reject")

    def test_zero_predicted_delta_reports_reason_without_faking_rate(self):
        spec = _single_metric_spec(
            baseline=100.0,
            predicted=100.0,
            interval=[95.0, 105.0],
            denominator=100.0,
        )
        frozen = freeze_prediction(spec)
        res = evaluate_prediction(frozen, _make_observation(frozen, actuals={"wall_time_s": 100.0}))
        row = res["metrics"]["wall_time_s"]
        self.assertIsNone(row["delta_rel_error"])
        self.assertIsNone(row["delta_hit"])
        self.assertEqual(row["delta_denominator_reason"], "predicted_delta_near_zero")
        self.assertEqual(res["decision"], "hold")
        self.assertEqual(res["decision_reason"], "no_improvement_observed")


if __name__ == "__main__":
    unittest.main()
