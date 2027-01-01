"""Tests for prediction_check.py: strict freezing, binding, timing, and summary."""
from __future__ import annotations

import copy
import json
import re
import unittest
from pathlib import Path

from experiments.diagnostic_models import prediction_check as pc


def _make_spec(
    *,
    prediction_id: str = "pred-001",
    mode: str = "prospective",
    frozen_at: str = "2027-01-01T00:00:00Z",
    baseline: dict | None = None,
    predictions: dict | None = None,
    acceptance: dict | None = None,
) -> dict:
    return {
        "prediction_id": prediction_id,
        "mode": mode,
        "target_version": "v1.0.0",
        "environment": {"os": "windows"},
        "inputs": {"workload": "ci-sample"},
        "baseline": baseline if baseline is not None else {"wall_time_s": 100.0},
        "proposal": {"change": "parallelize tests"},
        "predictions": predictions if predictions is not None else {
            "wall_time_s": {
                "predicted": 60.0,
                "interval": [50.0, 70.0],
                "direction": "lower_is_better",
                "unit": "s",
                "domain": "ci_parallel",
                "side_effect": False,
                "allow_zero": False,
                "non_negative": True,
            }
        },
        "acceptance": acceptance if acceptance is not None else {
            "max_abs_rel_error": 0.2,
            "max_delta_rel_error": 0.2,
            "min_abs_hit_rate": 1.0,
            "min_delta_hit_rate": 1.0,
            "min_interval_coverage": 1.0,
            "neutral_band": 0.0,
        },
        "frozen_at": frozen_at,
    }


def _make_obs(
    frozen: dict,
    *,
    actuals: dict | None = None,
    measurement_started_at: str = "2027-01-01T00:05:00Z",
    observed_at: str = "2027-01-01T00:10:00Z",
    stop_causes: dict | None = None,
) -> dict:
    spec = frozen["spec"]
    return {
        "prediction_id": spec["prediction_id"],
        "target_version": spec["target_version"],
        "digest": frozen["digest"],
        "environment": copy.deepcopy(spec["environment"]),
        "inputs": copy.deepcopy(spec["inputs"]),
        "measurement_started_at": measurement_started_at,
        "observed_at": observed_at,
        "actuals": actuals if actuals is not None else {"wall_time_s": 58.0},
        "stop_causes": stop_causes if stop_causes is not None else {},
    }


class PredictionCheckTest(unittest.TestCase):
    def test_freeze_and_verify_roundtrip(self) -> None:
        frozen = pc.freeze_prediction(_make_spec())
        reloaded = json.loads(json.dumps(frozen))
        verified = pc.verify_frozen(reloaded, expected_digest=frozen["digest"])
        self.assertEqual(verified["digest"], frozen["digest"])

        # Reject tampered spec or mismatched expected_digest.
        tampered = copy.deepcopy(frozen)
        tampered["spec"]["mode"] = "retrospective"
        with self.assertRaises(ValueError):
            pc.verify_frozen(tampered)
        with self.assertRaises(ValueError):
            pc.verify_frozen(frozen, expected_digest="0" * 64)
        with self.assertRaises(ValueError):
            pc.verify_frozen({"spec": frozen["spec"], "digest": frozen["digest"], "extra": 1})

    def test_freeze_rejects_missing_extra_and_already_frozen_keys(self) -> None:
        # Missing top-level key.
        spec = _make_spec()
        del spec["proposal"]
        with self.assertRaises(ValueError):
            pc.freeze_prediction(spec)

        # Already frozen input (contains digest) is rejected.
        spec = _make_spec()
        spec["digest"] = "abc"
        with self.assertRaises(ValueError):
            pc.freeze_prediction(spec)

        # Non-string, empty, or padded keys and unsupported types are rejected.
        for bad_inputs in ({1: "x"}, {"": "x"}, {" a ": "x"}, {"k": {"x"}}):
            spec = _make_spec()
            spec["inputs"] = bad_inputs
            with self.assertRaises(ValueError):
                pc.freeze_prediction(spec)

        # Substantially empty payloads and padded identifiers are rejected.
        for field, val in (
            ("prediction_id", " pred-001 "),
            ("target_version", " "),
            ("mode", "unknown"),
            ("environment", {"os": None}),
            ("inputs", {"k": "   "}),
            ("proposal", {}),
            ("frozen_at", "2027-01-01T00:00:00"),
            ("frozen_at", "not-a-timestamp"),
        ):
            spec = _make_spec()
            spec[field] = val
            with self.assertRaises(ValueError, msg=f"{field}={val!r}"):
                pc.freeze_prediction(spec)

    def test_freeze_rejects_metric_mismatch_and_invalid_prediction_fields(self) -> None:
        # baseline and predictions must have the exact same metric keys.
        spec = _make_spec(baseline={"wall_time_s": 100.0, "cumulative_resource_s": 200.0})
        with self.assertRaises(ValueError):
            pc.freeze_prediction(spec)

        # Misspelled/extra prediction key.
        spec = _make_spec()
        spec["predictions"]["wall_time_s"]["side_efect"] = True
        with self.assertRaises(ValueError):
            pc.freeze_prediction(spec)

        # Missing prediction key.
        spec = _make_spec()
        del spec["predictions"]["wall_time_s"]["allow_zero"]
        with self.assertRaises(ValueError):
            pc.freeze_prediction(spec)

        # Invalid direction, domain, domain mismatch, unit mismatch, non-bool flag.
        cases = [
            ("direction", "sideways"),
            ("domain", "side_effect"),
            ("domain", "handoff"),
            ("unit", "mb"),
            ("side_effect", 1),
            ("allow_zero", "false"),
            ("non_negative", False),
        ]
        for key, bad_val in cases:
            spec = _make_spec()
            spec["predictions"]["wall_time_s"][key] = bad_val
            with self.assertRaises(ValueError, msg=f"{key}={bad_val!r}"):
                pc.freeze_prediction(spec)

        # _count metric requires unit == "count" and non_negative == True.
        spec = _make_spec(
            baseline={"missed_opportunity_count": 5},
            predictions={
                "missed_opportunity_count": {
                    "predicted": 2,
                    "interval": [1, 3],
                    "direction": "lower_is_better",
                    "unit": "items",
                    "domain": "handoff",
                    "side_effect": False,
                    "allow_zero": True,
                    "non_negative": True,
                }
            },
        )
        with self.assertRaises(ValueError):
            pc.freeze_prediction(spec)

        # Predicted outside interval or invalid interval length.
        for bad_interval in ([61.0, 70.0], [50.0, 59.0], [50.0]):
            spec = _make_spec()
            spec["predictions"]["wall_time_s"]["interval"] = bad_interval
            with self.assertRaises(ValueError, msg=f"interval={bad_interval!r}"):
                pc.freeze_prediction(spec)

        # Small denominators (|pred| < 1e-9 or |pred - base| < 1e-9) are rejected.
        spec = _make_spec(baseline={"wall_time_s": 100.0})
        spec["predictions"]["wall_time_s"]["predicted"] = 100.0
        spec["predictions"]["wall_time_s"]["interval"] = [90.0, 110.0]
        with self.assertRaises(ValueError):
            pc.freeze_prediction(spec)

        spec = _make_spec(baseline={"wall_time_s": 10.0})
        spec["predictions"]["wall_time_s"]["predicted"] = 0.0
        spec["predictions"]["wall_time_s"]["interval"] = [0.0, 5.0]
        spec["predictions"]["wall_time_s"]["allow_zero"] = True
        with self.assertRaises(ValueError):
            pc.freeze_prediction(spec)

        # Custom metric with invalid domain is rejected directly by domain check.
        spec = _make_spec(
            baseline={"custom_score": 1.0},
            predictions={
                "custom_score": {
                    "predicted": 2.0, "interval": [1.0, 3.0], "direction": "higher_is_better",
                    "unit": "pts", "domain": "side_effect", "side_effect": True,
                    "allow_zero": False, "non_negative": True,
                }
            },
        )
        with self.assertRaises(ValueError):
            pc.freeze_prediction(spec)

        # Infinite interval width is rejected for custom non-negative=False metric.
        spec = _make_spec(
            baseline={"custom_score": 1.0},
            predictions={
                "custom_score": {
                    "predicted": 2.0,
                    "interval": [-1e308, 1e308],
                    "direction": "higher_is_better",
                    "unit": "pts",
                    "domain": "ci_parallel",
                    "side_effect": False,
                    "allow_zero": True,
                    "non_negative": False,
                }
            },
        )
        with self.assertRaises(ValueError):
            pc.freeze_prediction(spec)

        # Acceptance keys and ranges must be exact.
        bad_acc = copy.deepcopy(_make_spec()["acceptance"])
        bad_acc["extra"] = 1
        with self.assertRaises(ValueError):
            pc.freeze_prediction(_make_spec(acceptance=bad_acc))
        bad_acc = copy.deepcopy(_make_spec()["acceptance"])
        bad_acc["max_abs_rel_error"] = -0.1
        with self.assertRaises(ValueError):
            pc.freeze_prediction(_make_spec(acceptance=bad_acc))
        bad_acc = copy.deepcopy(_make_spec()["acceptance"])
        bad_acc["min_interval_coverage"] = 1.5
        with self.assertRaises(ValueError):
            pc.freeze_prediction(_make_spec(acceptance=bad_acc))

    def test_evaluate_binding_and_timestamp_errors_hold_with_none_rates(self) -> None:
        frozen = pc.freeze_prediction(_make_spec())

        # Each binding mismatch must hold and return None hit/coverage rates.
        for field, bad_val in (
            ("prediction_id", "other"),
            ("target_version", "v9.9.9"),
            ("digest", "f" * 64),
            ("environment", {"os": "linux"}),
            ("inputs", {"workload": "other"}),
        ):
            obs = _make_obs(frozen)
            obs[field] = bad_val
            res = pc.evaluate_prediction(frozen, obs)
            self.assertEqual(res["decision"], "hold", field)
            self.assertTrue(res["binding_errors"], field)
            self.assertIsNone(res["absolute_hit_rate"])
            self.assertIsNone(res["delta_hit_rate"])
            self.assertIsNone(res["interval_coverage_rate"])
            self.assertEqual(res["evaluated_metric_count"], 0)
            self.assertFalse(res["authorize_handoff"])
            self.assertFalse(res["authorize_merge"])

        # Missing and extra observation keys trigger binding_errors.
        obs_missing = _make_obs(frozen)
        del obs_missing["stop_causes"]
        self.assertTrue(pc.evaluate_prediction(frozen, obs_missing)["binding_errors"])
        obs_extra = _make_obs(frozen)
        obs_extra["note"] = "unexpected"
        self.assertTrue(pc.evaluate_prediction(frozen, obs_extra)["binding_errors"])

        # Prospective measurement started before freeze must hold with None rates.
        obs_early = _make_obs(
            frozen,
            measurement_started_at="2026-12-31T23:59:59Z",
            observed_at="2027-01-01T00:10:00Z",
        )
        res = pc.evaluate_prediction(frozen, obs_early)
        self.assertEqual(res["decision"], "hold")
        self.assertIn("measurement_started_before_freeze", res["timestamp_errors"])
        self.assertIsNone(res["absolute_hit_rate"])

        # Invalid timestamp order or missing timezone.
        obs_bad_order = _make_obs(
            frozen,
            measurement_started_at="2027-01-01T00:20:00Z",
            observed_at="2027-01-01T00:10:00Z",
        )
        self.assertIn("timestamp_order_invalid", pc.evaluate_prediction(frozen, obs_bad_order)["timestamp_errors"])
        obs_no_tz = _make_obs(frozen, observed_at="2027-01-01T00:10:00")
        self.assertIn("invalid_observed_at", pc.evaluate_prediction(frozen, obs_no_tz)["timestamp_errors"])

        # Same instant written as Z and +00:00 must succeed.
        obs_utc = _make_obs(
            frozen,
            measurement_started_at="2027-01-01T00:00:00+00:00",
            observed_at="2027-01-01T00:00:00Z",
        )
        res_utc = pc.evaluate_prediction(
            frozen, obs_utc, evaluated_at="2027-01-01T00:00:00+00:00",
        )
        self.assertEqual(res_utc["decision"], "adopt_candidate")
        self.assertFalse(res_utc["external_digest_verified"])

        # Retrospective allows measurement before freeze.
        retro = pc.freeze_prediction(_make_spec(mode="retrospective"))
        obs_retro = _make_obs(
            retro,
            measurement_started_at="2026-12-01T00:00:00Z",
            observed_at="2026-12-01T00:05:00Z",
        )
        self.assertEqual(pc.evaluate_prediction(retro, obs_retro)["decision"], "adopt_candidate")

    def test_evaluate_tolerance_boundary_interval_and_thresholds(self) -> None:
        # Exact boundary: baseline=10, predicted=8, actual=8.4 -> delta rel error == 0.2.
        spec = _make_spec(
            baseline={"wall_time_s": 10.0},
            predictions={
                "wall_time_s": {
                    "predicted": 8.0,
                    "interval": [7.0, 9.0],
                    "direction": "lower_is_better",
                    "unit": "s",
                    "domain": "ci_parallel",
                    "side_effect": False,
                    "allow_zero": False,
                    "non_negative": True,
                }
            },
        )
        frozen = pc.freeze_prediction(spec)
        res = pc.evaluate_prediction(frozen, _make_obs(frozen, actuals={"wall_time_s": 8.4}))
        self.assertTrue(res["metrics"]["wall_time_s"]["delta_hit"])
        self.assertTrue(res["metrics"]["wall_time_s"]["abs_hit"])
        self.assertEqual(res["decision"], "adopt_candidate")

        # Exact interval endpoints count as covered; just outside does not.
        frozen = pc.freeze_prediction(_make_spec())
        for val, expected in ((50.0, True), (70.0, True), (49.9, False), (70.1, False)):
            res = pc.evaluate_prediction(frozen, _make_obs(frozen, actuals={"wall_time_s": val}))
            self.assertEqual(res["metrics"]["wall_time_s"]["in_interval"], expected, val)

        # min_abs_hit_rate, min_delta_hit_rate, min_interval_coverage thresholds are enforced.
        base_2 = {"wall_time_s": 100.0, "request_wait_s": 100.0}
        preds_2 = {
            "wall_time_s": {
                "predicted": 60.0, "interval": [50.0, 70.0], "direction": "lower_is_better",
                "unit": "s", "domain": "ci_parallel", "side_effect": False, "allow_zero": False, "non_negative": True,
            },
            "request_wait_s": {
                "predicted": 60.0, "interval": [50.0, 70.0], "direction": "lower_is_better",
                "unit": "s", "domain": "review_wait", "side_effect": False, "allow_zero": False, "non_negative": True,
            },
        }
        # wall_time_s hits everything (58), request_wait_s misses interval & abs & delta (75).
        for min_key, expected_reason in (
            ("min_abs_hit_rate", "abs_hit_rate_not_met"),
            ("min_delta_hit_rate", "delta_hit_rate_not_met"),
            ("min_interval_coverage", "interval_coverage_not_met"),
        ):
            acc = {
                "max_abs_rel_error": 0.2, "max_delta_rel_error": 0.2,
                "min_abs_hit_rate": 0.5, "min_delta_hit_rate": 0.5, "min_interval_coverage": 0.5,
                "neutral_band": 0.0,
            }
            acc[min_key] = 0.6
            f2 = pc.freeze_prediction(_make_spec(baseline=base_2, predictions=preds_2, acceptance=acc))
            r2 = pc.evaluate_prediction(f2, _make_obs(f2, actuals={"wall_time_s": 58.0, "request_wait_s": 75.0}))
            self.assertEqual(r2["decision"], "hold")
            self.assertEqual(r2["reason"], expected_reason)
            self.assertEqual(r2["interval_widths_by_metric"], {"wall_time_s": 20.0, "request_wait_s": 20.0})
            self.assertEqual(r2["interval_widths_by_unit"], {"s": 40.0})

    def test_evaluate_missing_unexpected_invalid_degradation_and_causes(self) -> None:
        frozen = pc.freeze_prediction(_make_spec())

        # Missing and unexpected metrics always hold.
        res_miss = pc.evaluate_prediction(frozen, _make_obs(frozen, actuals={}))
        self.assertEqual(res_miss["decision"], "hold")
        self.assertEqual(res_miss["missing_metrics"], ["wall_time_s"])
        res_extra = pc.evaluate_prediction(
            frozen, _make_obs(frozen, actuals={"wall_time_s": 58.0, "extra_metric": 1.0}),
        )
        self.assertEqual(res_extra["decision"], "hold")
        self.assertEqual(res_extra["unexpected_metrics"], ["extra_metric"])

        # Invalid actuals (None, bool, negative, huge int, extreme overflow) never count as hits.
        for bad_val in (None, True, -1.0, 0.0, 10**400, "58"):
            obs = _make_obs(frozen, actuals={"wall_time_s": bad_val})
            if bad_val == 10**400:
                with self.assertRaises(ValueError):
                    pc.evaluate_prediction(frozen, obs)
                continue
            r = pc.evaluate_prediction(frozen, obs)
            self.assertEqual(r["decision"], "hold", bad_val)
            self.assertEqual(r["missing_metric_count"], 1, bad_val)
            self.assertIsNone(r["absolute_hit_rate"])

        # Huge finite actual with small denominator yields None relative error instead of inf.
        f_small = pc.freeze_prediction(_make_spec(
            baseline={"wall_time_s": 1e-3},
            predictions={
                "wall_time_s": {
                    "predicted": 1e-4, "interval": [5e-5, 2e-4], "direction": "lower_is_better",
                    "unit": "s", "domain": "ci_parallel", "side_effect": False, "allow_zero": False, "non_negative": True,
                }
            },
        ))
        res_huge = pc.evaluate_prediction(f_small, _make_obs(f_small, actuals={"wall_time_s": 1e308}))
        self.assertIsNone(res_huge["metrics"]["wall_time_s"]["abs_rel_error"])
        self.assertIsNone(res_huge["metrics"]["wall_time_s"]["delta_rel_error"])
        self.assertFalse(res_huge["metrics"]["wall_time_s"]["abs_hit"])
        self.assertEqual(res_huge["decision"], "reject")

        # Degradation alone rejects; improvement + degradation holds.
        res_deg = pc.evaluate_prediction(frozen, _make_obs(frozen, actuals={"wall_time_s": 120.0}))
        self.assertEqual(res_deg["decision"], "reject")
        self.assertEqual(res_deg["reason"], "degradation_observed")

        base_mix = {"wall_time_s": 100.0, "throughput_pts": 10.0}
        preds_mix = {
            "wall_time_s": {
                "predicted": 60.0, "interval": [50.0, 70.0], "direction": "lower_is_better",
                "unit": "s", "domain": "ci_parallel", "side_effect": False, "allow_zero": False, "non_negative": True,
            },
            "throughput_pts": {
                "predicted": 20.0, "interval": [15.0, 25.0], "direction": "higher_is_better",
                "unit": "pts", "domain": "ci_parallel", "side_effect": False, "allow_zero": False, "non_negative": True,
            },
        }
        f_mix = pc.freeze_prediction(_make_spec(baseline=base_mix, predictions=preds_mix))
        r_mix = pc.evaluate_prediction(f_mix, _make_obs(f_mix, actuals={"wall_time_s": 58.0, "throughput_pts": 5.0}))
        self.assertEqual(r_mix["decision"], "hold")
        self.assertEqual(r_mix["reason"], "mixed_improvement_and_degradation")
        self.assertEqual(r_mix["interval_widths_by_unit"], {"s": 20.0, "pts": 10.0})

        # Unobserved stop cause markers normalize to unknown / False; unknown domain & non-str raise.
        for marker in ("不明", "不明。", "TBD", "?", "特定不能", "観測不能", "unknown"):
            r_c = pc.evaluate_prediction(frozen, _make_obs(frozen, stop_causes={"ci_parallel": marker}))
            self.assertEqual(r_c["domains"]["ci_parallel"], {"stop_cause": "unknown", "cause_observed": False})
        r_obs = pc.evaluate_prediction(frozen, _make_obs(frozen, stop_causes={"handoff": "queue saturation"}))
        self.assertEqual(r_obs["domains"]["handoff"], {"stop_cause": "queue saturation", "cause_observed": True})
        with self.assertRaises(ValueError):
            pc.evaluate_prediction(frozen, _make_obs(frozen, stop_causes={"unknown_domain": "x"}))
        with self.assertRaises(ValueError):
            pc.evaluate_prediction(frozen, _make_obs(frozen, stop_causes={"ci_parallel": 0}))

    def test_summarize_reevaluates_and_excludes_invalid_pairs(self) -> None:
        # a: valid miss (actual=90); b: started before freeze (actual=60); c: binding mismatch (actual=60).
        fa = pc.freeze_prediction(_make_spec(prediction_id="a"))
        oa = _make_obs(fa, actuals={"wall_time_s": 90.0})
        fb = pc.freeze_prediction(_make_spec(prediction_id="b"))
        ob = _make_obs(fb, actuals={"wall_time_s": 60.0}, measurement_started_at="2026-12-31T00:00:00Z")
        fc = pc.freeze_prediction(_make_spec(prediction_id="c"))
        oc = _make_obs(fc, actuals={"wall_time_s": 60.0})
        oc["target_version"] = "other"
        fr = pc.freeze_prediction(_make_spec(prediction_id="r", mode="retrospective"))
        or_ = _make_obs(fr, actuals={"wall_time_s": 58.0})

        # d: valid prospective pair missing from expected_digests.
        fd = pc.freeze_prediction(_make_spec(prediction_id="d"))
        od = _make_obs(fd, actuals={"wall_time_s": 58.0})
        # e: valid prospective pair where abs_hit=True (err=0.167<=0.2) and delta_hit=False (err=0.25>0.2).
        fe = pc.freeze_prediction(_make_spec(prediction_id="e"))
        oe = _make_obs(fe, actuals={"wall_time_s": 70.0})

        summary = pc.summarize_evaluations(
            [
                (fa, oa),
                {"frozen": fb, "observation": ob},
                (fc, oc),
                (fa, oa),  # duplicate prediction_id
                (fr, or_),
                (fd, od),
                (fe, oe),
            ],
            expected_mode="prospective",
            expected_digests={"a": fa["digest"], "b": fb["digest"], "c": fc["digest"], "e": fe["digest"]},
        )
        pro = summary["by_mode"]["prospective"]
        self.assertEqual(pro["count"], 2)
        self.assertEqual(summary["by_mode"]["retrospective"]["count"], 0)
        self.assertEqual(pro["abs_hit_rate"], 0.5)
        self.assertEqual(pro["delta_hit_rate"], 0.0)
        re_eval = pc.evaluate_prediction(fe, oe, expected_digest=fe["digest"])
        self.assertEqual(re_eval["absolute_hit_rate"], 1.0)
        self.assertEqual(re_eval["delta_hit_rate"], 0.0)
        self.assertEqual(pro["interval_coverage_rate"], 0.5)
        self.assertEqual(pro["evaluated_metric_count"], 2)
        self.assertEqual(pro["missing_metric_count"], 0)
        self.assertEqual(pro["abs_evaluated_count"], 2)
        self.assertEqual(pro["delta_evaluated_count"], 2)
        self.assertEqual(summary["excluded_count"], 5)
        reasons = {e["prediction_id"]: e["reasons"] for e in summary["excluded"]}
        self.assertIn("missing_expected_digest", reasons["d"])
        self.assertIn("mode_mismatch", reasons["r"])
        self.assertFalse(summary["authorize_handoff"])
        self.assertFalse(summary["authorize_merge"])

        # Invalid summary inputs raise ValueError.
        with self.assertRaises(ValueError):
            pc.summarize_evaluations("not-a-list")  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            pc.summarize_evaluations([], expected_mode="invalid")
        with self.assertRaises(ValueError):
            pc.summarize_evaluations([{"decision": "adopt_candidate"}])

    def test_readme_example_runs(self) -> None:
        readme = Path(__file__).with_name("README.md").read_text(encoding="utf-8")
        match = re.search(r"```python\n(.*?)\n```", readme, re.DOTALL)
        self.assertIsNotNone(match, "README.md must contain a runnable ```python example")
        ns: dict = {}
        exec(match.group(1), ns, ns)
        self.assertEqual(ns["result"]["decision"], "adopt_candidate")
        self.assertEqual(ns["summary"]["by_mode"]["prospective"]["count"], 1)


if __name__ == "__main__":
    unittest.main()
