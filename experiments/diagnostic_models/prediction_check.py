"""Issue #142: Pre-registered prediction freezing and outcome verification.

Separates prospective pre-registration from retrospective replay, tracks the
three diagnostic domains independently, and keeps unobservable stop causes as
``unknown``. Predictions never authorize handoffs or merges.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from datetime import datetime, timezone

VALID_MODES = ("prospective", "retrospective")
VALID_DIRECTIONS = ("lower_is_better", "higher_is_better")
DOMAIN_METRICS = {"ci_parallel": ("wall_time_s", "cumulative_resource_s"), "review_wait": ("request_wait_s", "startup_s", "background_test_s", "decision_s"), "handoff": ("recovery_time_s", "missed_opportunity_count")}
METRIC_TO_DOMAIN = {m: d for d, ms in DOMAIN_METRICS.items() for m in ms}
REQUIRED_FREEZE_KEYS = frozenset({"prediction_id", "mode", "target_version", "environment", "inputs", "baseline", "proposal", "predictions", "acceptance", "frozen_at"})
REQUIRED_PRED_KEYS = frozenset({"predicted", "interval", "direction", "unit", "domain", "side_effect", "allow_zero", "non_negative"})
REQUIRED_ACCEPTANCE_KEYS = frozenset({"max_abs_rel_error", "max_delta_rel_error", "min_abs_hit_rate", "min_delta_hit_rate", "min_interval_coverage", "neutral_band"})
REQUIRED_OBS_KEYS = frozenset({"prediction_id", "target_version", "digest", "environment", "inputs", "measurement_started_at", "observed_at", "actuals", "stop_causes"})
UNOBSERVED_CAUSES = frozenset({"", "none", "null", "unobserved", "missing", "n/a", "tbd", "?", "-", "unknown", "不明", "未観測", "未確認", "不詳", "特定不能", "観測不能", "わからない", "分からない"})
DENOM_EPS = 1e-9
TOL_EPS = 1e-12


def _req(cond: object, msg: str) -> None:
    if not cond:
        raise ValueError(msg)


def _num(value: object) -> float | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
    return out if math.isfinite(out) else None


def _clean_str(value: object, name: str) -> str:
    _req(isinstance(value, str) and value and value == value.strip(), f"{name} must be a non-empty stripped string")
    return value  # type: ignore[return-value]


def _check_json_obj(obj: object, path: str) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            _clean_str(k, f"{path} key")
            _check_json_obj(v, f"{path}[{k!r}]")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _check_json_obj(v, f"{path}[{i}]")
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        _req(_num(obj) is not None, f"{path} must be a finite number")
    else:
        _req(obj is None or isinstance(obj, (str, bool)), f"{path} unsupported type {type(obj).__name__}")


def _non_empty(value: object) -> bool:
    if value is None or value is False:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (dict, list)):
        return any(_non_empty(v) for v in (value.values() if isinstance(value, dict) else value))
    if isinstance(value, (int, float)):
        return _num(value) is not None
    return True


def _parse_utc(value: object, name: str) -> datetime:
    raw = _clean_str(value, name)
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise ValueError(f"{name} is not valid ISO8601: {value!r}") from exc
    _req(dt.tzinfo is not None and dt.utcoffset() is not None, f"{name} must include timezone offset")
    return dt.astimezone(timezone.utc)


def _digest(spec: dict) -> str:
    payload = json.dumps(spec, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _metric_val(value: object, *, allow_zero: bool, non_negative: bool) -> float | None:
    num = _num(value)
    if num is None or (non_negative and num < 0) or (not allow_zero and num == 0):
        return None
    return num


def _classify_cause(raw: object, domain: str) -> tuple[str, bool]:
    _req(isinstance(raw, str), f"stop_causes[{domain!r}] must be a string")
    norm = raw.strip().rstrip("。.!?？").lower()  # type: ignore[union-attr]
    return ("unknown", False) if norm in UNOBSERVED_CAUSES else (raw.strip(), True)  # type: ignore[union-attr]


def _validate_spec(spec: object) -> dict:
    _req(isinstance(spec, dict), "spec must be a dict")
    _check_json_obj(spec, "spec")
    _req(set(spec) == REQUIRED_FREEZE_KEYS, f"spec keys must be exactly {sorted(REQUIRED_FREEZE_KEYS)}")  # type: ignore[arg-type]
    _clean_str(spec["prediction_id"], "prediction_id")  # type: ignore[index]
    _clean_str(spec["target_version"], "target_version")  # type: ignore[index]
    _req(spec["mode"] in VALID_MODES, f"mode must be one of {VALID_MODES}")  # type: ignore[index]
    _parse_utc(spec["frozen_at"], "frozen_at")  # type: ignore[index]
    for key in ("environment", "inputs", "proposal"):
        val = spec[key]  # type: ignore[index]
        _req(isinstance(val, dict) and val and _non_empty(val), f"{key} must be a non-empty substantive dict")

    baseline, predictions = spec["baseline"], spec["predictions"]  # type: ignore[index]
    _req(isinstance(baseline, dict) and baseline and isinstance(predictions, dict) and predictions, "baseline/predictions must be non-empty dicts")
    _req(set(baseline) == set(predictions), f"baseline and predictions metric sets must match")

    for metric, p in predictions.items():
        _req(isinstance(p, dict) and set(p) == REQUIRED_PRED_KEYS, f"predictions[{metric!r}] keys must match {sorted(REQUIRED_PRED_KEYS)}")
        _req(p["direction"] in VALID_DIRECTIONS, f"predictions[{metric!r}].direction invalid")
        domain = p["domain"]
        _req(domain in DOMAIN_METRICS, f"predictions[{metric!r}].domain invalid")
        _req(metric not in METRIC_TO_DOMAIN or domain == METRIC_TO_DOMAIN[metric], f"predictions[{metric!r}].domain mismatch")
        unit = _clean_str(p["unit"], f"predictions[{metric!r}].unit")
        _req(not metric.endswith("_s") or unit == "s", f"predictions[{metric!r}].unit must be 's'")
        _req(not metric.endswith("_count") or unit == "count", f"predictions[{metric!r}].unit must be 'count'")
        for flag in ("side_effect", "allow_zero", "non_negative"):
            _req(isinstance(p[flag], bool), f"predictions[{metric!r}].{flag} must be bool")
        _req(not (metric in METRIC_TO_DOMAIN or metric.endswith(("_s", "_count"))) or p["non_negative"], f"predictions[{metric!r}].non_negative must be True")
        az, nn = p["allow_zero"], p["non_negative"]
        base = _metric_val(baseline[metric], allow_zero=az, non_negative=nn)
        pred = _metric_val(p["predicted"], allow_zero=az, non_negative=nn)
        _req(base is not None and pred is not None, f"baseline/predicted for {metric!r} invalid")
        iv = p["interval"]
        _req(isinstance(iv, list) and len(iv) == 2, f"predictions[{metric!r}].interval must have 2 elements")
        low = _metric_val(iv[0], allow_zero=az, non_negative=nn)
        high = _metric_val(iv[1], allow_zero=az, non_negative=nn)
        _req(low is not None and high is not None and low <= pred <= high and math.isfinite(high - low), f"predictions[{metric!r}].interval invalid")
        _req(abs(pred) >= DENOM_EPS and abs(pred - base) >= DENOM_EPS, f"predictions[{metric!r}] denominator too small")

    acc = spec["acceptance"]  # type: ignore[index]
    _req(isinstance(acc, dict) and set(acc) == REQUIRED_ACCEPTANCE_KEYS, f"acceptance keys must match {sorted(REQUIRED_ACCEPTANCE_KEYS)}")
    for k in ("max_abs_rel_error", "max_delta_rel_error", "neutral_band"):
        v = _num(acc[k])
        _req(v is not None and v >= 0, f"acceptance[{k!r}] must be non-negative finite number")
    for k in ("min_abs_hit_rate", "min_delta_hit_rate", "min_interval_coverage"):
        v = _num(acc[k])
        _req(v is not None and 0.0 <= v <= 1.0, f"acceptance[{k!r}] must be in [0.0, 1.0]")
    return copy.deepcopy(spec)  # type: ignore[return-value]


def freeze_prediction(spec: dict) -> dict:
    """Validate and freeze a prediction spec with its SHA-256 digest."""
    clean = _validate_spec(spec)
    return {"spec": clean, "digest": _digest(clean)}


def verify_frozen(frozen: dict, *, expected_digest: str | None = None) -> dict:
    """Re-validate a frozen record and verify its SHA-256 digest."""
    _req(isinstance(frozen, dict) and set(frozen) == {"spec", "digest"}, "frozen must have exact keys {'spec', 'digest'}")
    digest = _clean_str(frozen["digest"], "digest")
    clean = _validate_spec(frozen["spec"])
    actual = _digest(clean)
    _req(actual == digest, "frozen digest mismatch")
    if expected_digest is not None:
        _req(digest == _clean_str(expected_digest, "expected_digest"), "expected_digest mismatch")
    return {"spec": clean, "digest": actual}


def _rate(flags: list[bool | None]) -> tuple[float | None, int]:
    vals = [f for f in flags if f is not None]
    return (sum(vals) / len(vals), len(vals)) if vals else (None, 0)


def _base_result(spec: dict, digest: str, ext_verified: bool, binding_errors: list[str], ts_errors: list[str]) -> dict:
    return {
        "prediction_id": spec["prediction_id"], "mode": spec["mode"], "target_version": spec["target_version"],
        "digest": digest, "external_digest_verified": ext_verified,
        "decision": "hold", "reason": "binding_or_timestamp_invalid", "failed_criteria": [],
        "binding_errors": binding_errors, "timestamp_errors": ts_errors,
        "missing_metrics": sorted(spec["predictions"]), "unexpected_metrics": [],
        "metrics": {}, "interval_widths_by_metric": {}, "interval_widths_by_unit": {}, "domains": {},
        "evaluated_metric_count": 0, "missing_metric_count": len(spec["predictions"]),
        "abs_evaluated_count": 0, "delta_evaluated_count": 0,
        "absolute_hit_rate": None, "delta_hit_rate": None, "interval_coverage_rate": None,
        "authorize_handoff": False, "authorize_merge": False,
    }


def evaluate_prediction(
    frozen: dict, observation: dict, *, expected_digest: str | None = None, evaluated_at: str | None = None,
) -> dict:
    """Verify binding, timestamps, and actuals against a frozen prediction."""
    verified = verify_frozen(frozen, expected_digest=expected_digest)
    spec, digest, ext_verified = verified["spec"], verified["digest"], expected_digest is not None
    _req(isinstance(observation, dict), "observation must be a dict")
    _check_json_obj(observation, "observation")

    binding_errors: list[str] = []
    if miss_k := sorted(REQUIRED_OBS_KEYS - set(observation)):
        binding_errors.append(f"missing_observation_keys:{miss_k}")
    if extra_k := sorted(set(observation) - REQUIRED_OBS_KEYS):
        binding_errors.append(f"unexpected_observation_keys:{extra_k}")
    for key in ("prediction_id", "target_version", "environment", "inputs"):
        if key in observation and observation[key] != spec[key]:
            binding_errors.append(f"{key}_mismatch")
    if "digest" in observation and observation["digest"] != digest:
        binding_errors.append("digest_mismatch")

    frozen_dt = _parse_utc(spec["frozen_at"], "frozen_at")
    ts_errors: list[str] = []
    parsed: dict[str, datetime] = {}
    for key, raw in (
        ("measurement_started_at", observation.get("measurement_started_at")),
        ("observed_at", observation.get("observed_at")),
        ("evaluated_at", evaluated_at if evaluated_at is not None else observation.get("observed_at")),
    ):
        try:
            parsed[key] = _parse_utc(raw, key)
        except ValueError:
            ts_errors.append(f"invalid_{key}")
    if len(parsed) == 3:
        s_dt, o_dt, e_dt = parsed["measurement_started_at"], parsed["observed_at"], parsed["evaluated_at"]
        if spec["mode"] == "prospective" and not (frozen_dt <= s_dt):
            ts_errors.append("measurement_started_before_freeze")
        if not (s_dt <= o_dt <= e_dt):
            ts_errors.append("timestamp_order_invalid")
    if binding_errors or ts_errors:
        return _base_result(spec, digest, ext_verified, binding_errors, ts_errors)
    actuals, stop_causes = observation["actuals"], observation["stop_causes"]
    _req(isinstance(actuals, dict) and isinstance(stop_causes, dict), "actuals and stop_causes must be dicts")
    _req(not (set(stop_causes) - set(DOMAIN_METRICS)), f"unknown stop_causes domains")
    domains = {dom: dict(zip(("stop_cause", "cause_observed"), _classify_cause(stop_causes[dom], dom))) if dom in stop_causes else {"stop_cause": "unknown", "cause_observed": False} for dom in DOMAIN_METRICS}

    preds, acc = spec["predictions"], spec["acceptance"]
    missing_metrics = sorted(set(preds) - set(actuals))
    unexpected_metrics = sorted(set(actuals) - set(preds))
    metrics: dict[str, dict] = {}
    widths_m: dict[str, float] = {}
    widths_u: dict[str, float] = {}
    for m, p in preds.items():
        base, pred, low, high = float(spec["baseline"][m]), float(p["predicted"]), float(p["interval"][0]), float(p["interval"][1])
        width = high - low
        widths_m[m] = width
        widths_u[p["unit"]] = widths_u.get(p["unit"], 0.0) + width
        act = _metric_val(actuals[m], allow_zero=p["allow_zero"], non_negative=p["non_negative"]) if m in actuals else None
        if act is None:
            metrics[m] = {"status": "missing_or_invalid", "outcome": "unknown", "abs_rel_error": None, "delta_rel_error": None, "abs_hit": None, "delta_hit": None, "in_interval": None}
            continue
        try:
            abs_err = abs(act - pred) / abs(pred)
            delta_err = abs((act - base) - (pred - base)) / abs(pred - base)
        except OverflowError:
            abs_err = delta_err = math.inf
        abs_err = abs_err if math.isfinite(abs_err) else None
        delta_err = delta_err if math.isfinite(delta_err) else None
        diff = act - base
        outcome = "neutral" if abs(diff) <= acc["neutral_band"] else (
            "improved" if (p["direction"] == "lower_is_better" and diff < 0) or (p["direction"] == "higher_is_better" and diff > 0) else "degraded"
        )
        metrics[m] = {
            "status": "evaluated", "outcome": outcome, "abs_rel_error": abs_err, "delta_rel_error": delta_err,
            "abs_hit": abs_err is not None and abs_err <= acc["max_abs_rel_error"] + TOL_EPS,
            "delta_hit": delta_err is not None and delta_err <= acc["max_delta_rel_error"] + TOL_EPS,
            "in_interval": low <= act <= high,
        }

    abs_rate, abs_n = _rate([r["abs_hit"] for r in metrics.values()])
    delta_rate, delta_n = _rate([r["delta_hit"] for r in metrics.values()])
    cov_rate, _ = _rate([r["in_interval"] for r in metrics.values()])
    eval_n = sum(1 for r in metrics.values() if r["status"] == "evaluated")
    miss_n = len(preds) - eval_n
    failed = [
        name for cond, name in (
            (missing_metrics, "missing_metrics"), (unexpected_metrics, "unexpected_metrics"),
            (miss_n > 0, "invalid_or_missing_actuals"),
            (abs_rate is None or abs_rate < acc["min_abs_hit_rate"], "abs_hit_rate_not_met"),
            (delta_rate is None or delta_rate < acc["min_delta_hit_rate"], "delta_hit_rate_not_met"),
            (cov_rate is None or cov_rate < acc["min_interval_coverage"], "interval_coverage_not_met"),
        ) if cond
    ]
    outcomes = {r["outcome"] for r in metrics.values()}
    has_imp, has_deg = "improved" in outcomes, "degraded" in outcomes
    if missing_metrics or unexpected_metrics or miss_n > 0:
        decision, reason = "hold", failed[0]
    elif has_imp and has_deg:
        decision, reason = "hold", "mixed_improvement_and_degradation"
    elif has_deg:
        decision, reason = "reject", "degradation_observed"
    else:
        decision, reason = ("hold", failed[0]) if failed else ("adopt_candidate", "criteria_met")

    res = _base_result(spec, digest, ext_verified, binding_errors, ts_errors)
    res.update(decision=decision, reason=reason, failed_criteria=failed, missing_metrics=missing_metrics, unexpected_metrics=unexpected_metrics, metrics=metrics, interval_widths_by_metric=widths_m, interval_widths_by_unit=widths_u, domains=domains, evaluated_metric_count=eval_n, missing_metric_count=miss_n, abs_evaluated_count=abs_n, delta_evaluated_count=delta_n, absolute_hit_rate=abs_rate, delta_hit_rate=delta_rate, interval_coverage_rate=cov_rate)
    return res


def summarize_evaluations(
    pairs: list, *, expected_mode: str | None = None, expected_digests: dict[str, str] | None = None,
) -> dict:
    """Re-evaluate (frozen, observation) pairs on the fly and aggregate valid ones."""
    _req(isinstance(pairs, (list, tuple)), "pairs must be a list or tuple")
    _req(expected_mode is None or expected_mode in VALID_MODES, f"expected_mode must be one of {VALID_MODES}")
    _req(expected_digests is None or isinstance(expected_digests, dict), "expected_digests must be a dict")
    seen: set[str] = set()
    excluded: list[dict] = []
    buckets: dict[str, list[dict]] = {m: [] for m in VALID_MODES}
    for item in pairs:
        if isinstance(item, dict) and set(item) == {"frozen", "observation"}:
            frozen, obs = item["frozen"], item["observation"]
        elif isinstance(item, (tuple, list)) and len(item) == 2:
            frozen, obs = item
        else:
            raise ValueError("each item must be (frozen, observation) or {'frozen': ..., 'observation': ...}")
        try:
            verified = verify_frozen(frozen)
        except ValueError as exc:
            excluded.append({"prediction_id": "unknown", "reasons": [str(exc)]}); continue
        pid, mode = verified["spec"]["prediction_id"], verified["spec"]["mode"]
        if pid in seen:
            excluded.append({"prediction_id": pid, "reasons": ["duplicate_prediction_id"]}); continue
        seen.add(pid)
        if expected_mode is not None and mode != expected_mode:
            excluded.append({"prediction_id": pid, "reasons": ["mode_mismatch"]}); continue
        if expected_digests is not None and pid not in expected_digests:
            excluded.append({"prediction_id": pid, "reasons": ["missing_expected_digest"]}); continue
        try:
            res = evaluate_prediction(frozen, obs, expected_digest=expected_digests[pid] if expected_digests else None)
        except ValueError as exc:
            excluded.append({"prediction_id": pid, "reasons": [str(exc)]}); continue
        if res["binding_errors"] or res["timestamp_errors"]:
            excluded.append({"prediction_id": pid, "reasons": res["binding_errors"] + res["timestamp_errors"]}); continue
        buckets[mode].append(res)

    by_mode = {}
    for mode, items in buckets.items():
        abs_rate, abs_n = _rate([r["abs_hit"] for it in items for r in it["metrics"].values()])
        delta_rate, delta_n = _rate([r["delta_hit"] for it in items for r in it["metrics"].values()])
        cov_rate, _ = _rate([r["in_interval"] for it in items for r in it["metrics"].values()])
        decisions: dict[str, int] = {}
        for it in items:
            decisions[it["decision"]] = decisions.get(it["decision"], 0) + 1
        by_mode[mode] = {"count": len(items), "decisions": decisions, "abs_hit_rate": abs_rate, "delta_hit_rate": delta_rate, "interval_coverage_rate": cov_rate, "abs_evaluated_count": abs_n, "delta_evaluated_count": delta_n, "evaluated_metric_count": sum(it["evaluated_metric_count"] for it in items), "missing_metric_count": sum(it["missing_metric_count"] for it in items)}
    return {"by_mode": by_mode, "excluded_count": len(excluded), "excluded": excluded, "authorize_handoff": False, "authorize_merge": False}
