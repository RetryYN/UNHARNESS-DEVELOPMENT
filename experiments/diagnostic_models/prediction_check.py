"""Issue #142: Pre-registered prediction freezing and outcome verification.

Separates prospective pre-registration from retrospective replay, tracks the
three diagnostic domains independently (CI parallelization, review wait,
handoff), and keeps unobservable stop causes as ``unknown``.
Predictions never authorize handoffs or merges.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
from datetime import datetime

VALID_MODES = ("prospective", "retrospective")
VALID_DIRECTIONS = ("lower_is_better", "higher_is_better")
DOMAIN_METRICS = {
    "ci_parallel": ("wall_time_s", "cumulative_resource_s"),
    "review_wait": ("request_wait_s", "startup_s", "background_test_s", "decision_s"),
    "handoff": ("recovery_time_s", "missed_opportunity_count"),
}
VALID_DOMAINS = tuple(DOMAIN_METRICS.keys()) + ("side_effect",)
REQUIRED_FREEZE_FIELDS = (
    "prediction_id",
    "mode",
    "target_version",
    "environment",
    "inputs",
    "baseline",
    "proposal",
    "predictions",
    "acceptance",
    "frozen_at",
)
UNOBSERVED_CAUSE_MARKERS = {"", "none", "null", "unobserved", "missing", "n/a", "unknown"}


def _is_finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _canonical_json(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _compute_digest(payload: dict) -> str:
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _parse_timestamp(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _change_direction(baseline: float, value: float, direction: str) -> str:
    if value == baseline:
        return "unchanged"
    if direction == "lower_is_better":
        return "improved" if value < baseline else "degraded"
    return "improved" if value > baseline else "degraded"


def _validate_spec(spec: dict) -> dict:
    if not isinstance(spec, dict):
        raise ValueError("prediction spec must be a dict")
    missing = [key for key in REQUIRED_FREEZE_FIELDS if key not in spec or spec[key] is None]
    if missing:
        raise ValueError(f"missing required freeze fields: {', '.join(missing)}")

    mode = spec["mode"]
    if mode not in VALID_MODES:
        raise ValueError(f"invalid mode: {mode!r}; expected one of {VALID_MODES}")

    if not isinstance(spec["prediction_id"], str) or not spec["prediction_id"].strip():
        raise ValueError("prediction_id must be a non-empty string")
    if not isinstance(spec["target_version"], str) or not spec["target_version"].strip():
        raise ValueError("target_version must be a non-empty string")
    if not isinstance(spec["frozen_at"], str) or not spec["frozen_at"].strip():
        raise ValueError("frozen_at must be a non-empty string")

    baseline = spec["baseline"]
    predictions = spec["predictions"]
    if not isinstance(baseline, dict) or not baseline:
        raise ValueError("baseline must be a non-empty dict")
    if not isinstance(predictions, dict) or not predictions:
        raise ValueError("predictions must be a non-empty dict")

    for name, entry in predictions.items():
        if name not in baseline:
            raise ValueError(f"metric {name!r} missing from baseline")
        if not _is_finite_number(baseline[name]):
            raise ValueError(f"baseline[{name!r}] must be a finite number")
        if not isinstance(entry, dict):
            raise ValueError(f"predictions[{name!r}] must be a dict")
        predicted = entry.get("predicted")
        if not _is_finite_number(predicted):
            raise ValueError(f"predictions[{name!r}].predicted must be a finite number")
        interval = entry.get("interval")
        if (
            not isinstance(interval, (list, tuple))
            or len(interval) != 2
            or not _is_finite_number(interval[0])
            or not _is_finite_number(interval[1])
            or interval[0] > interval[1]
        ):
            raise ValueError(f"predictions[{name!r}].interval must be [low, high] with low <= high")
        if not (interval[0] <= predicted <= interval[1]):
            raise ValueError(f"predictions[{name!r}].predicted must lie within interval")
        direction = entry.get("direction")
        if direction not in VALID_DIRECTIONS:
            raise ValueError(f"predictions[{name!r}].direction must be one of {VALID_DIRECTIONS}")
        denominator = entry.get("denominator")
        if not _is_finite_number(denominator) or denominator <= 0:
            raise ValueError(f"predictions[{name!r}].denominator must be a positive finite number")
        domain = entry.get("domain")
        if domain not in VALID_DOMAINS:
            raise ValueError(f"predictions[{name!r}].domain must be one of {VALID_DOMAINS}")
        if not isinstance(entry.get("side_effect", False), bool):
            raise ValueError(f"predictions[{name!r}].side_effect must be a bool")

    acceptance = spec["acceptance"]
    if not isinstance(acceptance, dict):
        raise ValueError("acceptance must be a dict")
    for tol_key in ("max_abs_rel_error", "max_delta_rel_error"):
        if tol_key in acceptance and (not _is_finite_number(acceptance[tol_key]) or acceptance[tol_key] < 0):
            raise ValueError(f"acceptance[{tol_key!r}] must be a non-negative finite number")

    normalized = copy.deepcopy(spec)
    # Remove any pre-existing digest before sealing.
    normalized.pop("digest", None)
    return normalized


def freeze_prediction(spec: dict) -> dict:
    """Validate and freeze a prediction spec with a tamper-evident SHA-256 digest."""
    payload = _validate_spec(spec)
    frozen = copy.deepcopy(payload)
    frozen["digest"] = _compute_digest(payload)
    return frozen


def verify_frozen(frozen: dict) -> dict:
    """Verify integrity of a frozen prediction record; reject any post-freeze edit."""
    if not isinstance(frozen, dict) or "digest" not in frozen:
        raise ValueError("frozen prediction must be a dict containing 'digest'")
    recorded_digest = frozen["digest"]
    if not isinstance(recorded_digest, str) or not recorded_digest:
        raise ValueError("frozen prediction digest must be a non-empty string")
    payload = {k: v for k, v in frozen.items() if k != "digest"}
    actual_digest = _compute_digest(payload)
    if actual_digest != recorded_digest:
        raise ValueError("tampered prediction: digest mismatch")
    return payload


def separate_domain_metrics(
    domain: str,
    measurements: dict,
    *,
    stop_cause: str | None = None,
    cause_observed: bool = False,
) -> dict:
    """Record domain-separated metrics without guessing unobservable stop causes.

    If ``cause_observed`` is False, providing a specific cause raises ValueError
    to prevent filling unobservable causes by speculation.
    """
    if domain not in DOMAIN_METRICS:
        raise ValueError(f"unknown domain: {domain!r}; expected one of {tuple(DOMAIN_METRICS)}")
    if not isinstance(measurements, dict):
        raise ValueError("measurements must be a dict")

    if not cause_observed:
        if stop_cause is not None and str(stop_cause).strip().lower() not in UNOBSERVED_CAUSE_MARKERS:
            raise ValueError(
                f"unobservable stop cause for {domain!r} must be 'unknown', not speculated as {stop_cause!r}"
            )
        normalized_cause = "unknown"
    else:
        if stop_cause is None or str(stop_cause).strip().lower() in UNOBSERVED_CAUSE_MARKERS:
            normalized_cause = "unknown"
        else:
            normalized_cause = str(stop_cause).strip()

    expected_keys = DOMAIN_METRICS[domain]
    metrics = {}
    missing = []
    for key in expected_keys:
        value = measurements.get(key)
        if value is None:
            metrics[key] = None
            missing.append(key)
        elif _is_finite_number(value):
            metrics[key] = float(value)
        else:
            raise ValueError(f"measurement {domain}.{key} must be a finite number or None")

    unexpected = sorted(set(measurements.keys()) - set(expected_keys))
    return {
        "domain": domain,
        "metrics": metrics,
        "missing_metrics": missing,
        "unexpected_metrics": unexpected,
        "complete": not missing and not unexpected,
        "stop_cause": normalized_cause,
        "cause_observed": bool(cause_observed and normalized_cause != "unknown"),
    }


def _evaluate_metric(name: str, baseline_value: float, pred_entry: dict, actual: object, acceptance: dict) -> dict:
    predicted = float(pred_entry["predicted"])
    low, high = float(pred_entry["interval"][0]), float(pred_entry["interval"][1])
    direction = pred_entry["direction"]
    denominator = pred_entry["denominator"]
    domain = pred_entry["domain"]
    is_side_effect = bool(pred_entry.get("side_effect", False)) or domain == "side_effect"

    max_abs_rel = float(acceptance.get("max_abs_rel_error", 0.2))
    max_delta_rel = float(acceptance.get("max_delta_rel_error", 0.2))

    base_row = {
        "metric": name,
        "domain": domain,
        "side_effect": is_side_effect,
        "direction": direction,
        "baseline": float(baseline_value),
        "predicted": predicted,
        "interval": [low, high],
        "interval_width": high - low,
        "denominator": denominator,
        "actual": None,
    }

    if not _is_finite_number(denominator) or denominator <= 0:
        return {**base_row, "status": "invalid_denominator", "abs_hit": None, "delta_hit": None, "in_interval": None, "outcome": "unknown"}

    if actual is None:
        return {**base_row, "status": "missing", "abs_hit": None, "delta_hit": None, "in_interval": None, "outcome": "unknown"}

    if not _is_finite_number(actual):
        return {**base_row, "status": "invalid_actual", "abs_hit": None, "delta_hit": None, "in_interval": None, "outcome": "unknown"}

    actual_f = float(actual)
    predicted_delta = predicted - float(baseline_value)
    actual_delta = actual_f - float(baseline_value)

    abs_error = abs(actual_f - predicted)
    abs_rel_error = abs_error / float(denominator)
    delta_error = abs(actual_delta - predicted_delta)
    delta_rel_error = delta_error / float(denominator)

    predicted_outcome = _change_direction(float(baseline_value), predicted, direction)
    actual_outcome = _change_direction(float(baseline_value), actual_f, direction)
    direction_match = predicted_outcome == actual_outcome

    return {
        **base_row,
        "actual": actual_f,
        "status": "evaluated",
        "predicted_delta": predicted_delta,
        "actual_delta": actual_delta,
        "abs_error": abs_error,
        "abs_rel_error": abs_rel_error,
        "delta_error": delta_error,
        "delta_rel_error": delta_rel_error,
        "abs_hit": abs_rel_error <= max_abs_rel,
        "delta_hit": (delta_rel_error <= max_delta_rel) and direction_match,
        "direction_match": direction_match,
        "predicted_outcome": predicted_outcome,
        "outcome": actual_outcome,
        "in_interval": low <= actual_f <= high,
    }


def _rate(values: list[bool]) -> float | None:
    if not values:
        return None
    return sum(1 for v in values if v) / len(values)


def _mean(values: list[float]) -> float | None:
    if not values:
        return None
    return sum(values) / len(values)


def evaluate_prediction(frozen: dict, observation: dict) -> dict:
    """Compare a frozen prediction against observations without authorizing actions."""
    payload = verify_frozen(frozen)
    if not isinstance(observation, dict):
        raise ValueError("observation must be a dict")
    actuals = observation.get("actuals")
    if not isinstance(actuals, dict):
        raise ValueError("observation['actuals'] must be a dict")

    observed_at = observation.get("observed_at")
    if payload["mode"] == "prospective" and observed_at is not None:
        dt_frozen = _parse_timestamp(payload["frozen_at"])
        dt_observed = _parse_timestamp(observed_at)
        if dt_frozen is not None and dt_observed is not None and dt_observed < dt_frozen:
            raise ValueError("prospective prediction must be frozen before observation")

    acceptance = payload["acceptance"]
    metric_results = {}
    side_effects = {}
    domains: dict[str, dict[str, dict]] = {d: {} for d in DOMAIN_METRICS}
    stop_causes_input = observation.get("stop_causes", {})
    if not isinstance(stop_causes_input, dict):
        raise ValueError("observation['stop_causes'] must be a dict")

    for name, pred_entry in payload["predictions"].items():
        row = _evaluate_metric(
            name,
            payload["baseline"][name],
            pred_entry,
            actuals.get(name),
            acceptance,
        )
        metric_results[name] = row
        if row["side_effect"]:
            side_effects[name] = row
        if row["domain"] in domains:
            domains[row["domain"]][name] = row

    domain_reports = {}
    for domain_name in DOMAIN_METRICS:
        cause_info = stop_causes_input.get(domain_name, {})
        if not isinstance(cause_info, dict):
            raise ValueError(f"stop_causes[{domain_name!r}] must be a dict")
        domain_actuals = {k: actuals.get(k) for k in DOMAIN_METRICS[domain_name] if k in actuals}
        domain_reports[domain_name] = separate_domain_metrics(
            domain_name,
            domain_actuals,
            stop_cause=cause_info.get("cause"),
            cause_observed=bool(cause_info.get("observed", False)),
        )

    evaluated = [r for r in metric_results.values() if r["status"] == "evaluated"]
    missing = sorted(name for name, r in metric_results.items() if r["status"] != "evaluated")
    primary_eval = [r for r in evaluated if not r["side_effect"]]
    side_eval = [r for r in evaluated if r["side_effect"]]

    improved = sorted(r["metric"] for r in primary_eval if r["outcome"] == "improved")
    degraded = sorted(r["metric"] for r in primary_eval if r["outcome"] == "degraded")
    unchanged = sorted(r["metric"] for r in primary_eval if r["outcome"] == "unchanged")
    side_improved = sorted(r["metric"] for r in side_eval if r["outcome"] == "improved")
    side_degraded = sorted(r["metric"] for r in side_eval if r["outcome"] == "degraded")
    side_missing = sorted(name for name, r in side_effects.items() if r["status"] != "evaluated")

    abs_hit_rate = _rate([r["abs_hit"] for r in evaluated])
    delta_hit_rate = _rate([r["delta_hit"] for r in evaluated])
    interval_coverage_rate = _rate([r["in_interval"] for r in evaluated])
    mean_interval_width = _mean([r["interval_width"] for r in evaluated])

    require_coverage = bool(acceptance.get("require_interval_coverage", True))
    if missing:
        decision, reason = "hold", "missing_or_invalid_observation"
    elif (improved or side_improved) and (degraded or side_degraded):
        decision, reason = "hold", "mixed_improvement_and_degradation"
    elif degraded or side_degraded:
        decision, reason = "reject", "degradation_observed"
    elif not improved:
        decision, reason = "hold", "no_improvement_observed"
    elif require_coverage and interval_coverage_rate is not None and interval_coverage_rate < 1.0:
        decision, reason = "hold", "interval_coverage_not_met"
    else:
        decision, reason = "adopt_candidate", "criteria_met"

    return {
        "prediction_id": payload["prediction_id"],
        "mode": payload["mode"],
        "target_version": payload["target_version"],
        "digest": frozen["digest"],
        "frozen_at": payload["frozen_at"],
        "observed_at": observed_at,
        "absolute_hit_rate": abs_hit_rate,
        "delta_hit_rate": delta_hit_rate,
        "mean_interval_width": mean_interval_width,
        "interval_coverage_rate": interval_coverage_rate,
        "metrics": metric_results,
        "domains": domain_reports,
        "side_effects": {
            "count": len(side_effects),
            "improved": side_improved,
            "degraded": side_degraded,
            "missing": side_missing,
            "details": side_effects,
        },
        "improved_metrics": improved,
        "degraded_metrics": degraded,
        "unchanged_metrics": unchanged,
        "missing_metrics": missing,
        "decision": decision,
        "decision_reason": reason,
        "authorize_handoff": False,
        "authorize_merge": False,
    }


def _aggregate_group(items: list[dict]) -> dict:
    abs_hits = []
    delta_hits = []
    in_intervals = []
    widths = []
    side_degraded_count = 0
    decisions: dict[str, int] = {}

    for item in items:
        decision = item["decision"]
        decisions[decision] = decisions.get(decision, 0) + 1
        side_degraded_count += len(item["side_effects"]["degraded"])
        for row in item["metrics"].values():
            if row["status"] == "evaluated":
                abs_hits.append(row["abs_hit"])
                delta_hits.append(row["delta_hit"])
                in_intervals.append(row["in_interval"])
                widths.append(row["interval_width"])

    return {
        "count": len(items),
        "absolute_hit_rate": _rate(abs_hits),
        "delta_hit_rate": _rate(delta_hits),
        "mean_interval_width": _mean(widths),
        "interval_coverage_rate": _rate(in_intervals),
        "side_effect_degradation_count": side_degraded_count,
        "decisions": decisions,
    }


def summarize_evaluations(evaluations: list[dict], *, expected_mode: str | None = None) -> dict:
    """Aggregate prospective and retrospective evaluations separately."""
    if expected_mode is not None and expected_mode not in VALID_MODES:
        raise ValueError(f"invalid expected_mode: {expected_mode!r}")

    prospective = []
    retrospective = []
    for item in evaluations:
        mode = item.get("mode")
        if mode not in VALID_MODES:
            raise ValueError(f"invalid evaluation mode: {mode!r}")
        if expected_mode is not None and mode != expected_mode:
            raise ValueError(
                f"{mode} evaluation cannot be mixed into {expected_mode} summary"
            )
        if mode == "prospective":
            prospective.append(item)
        else:
            retrospective.append(item)

    return {
        "prospective": _aggregate_group(prospective),
        "retrospective": _aggregate_group(retrospective),
        "authorize_handoff": False,
        "authorize_merge": False,
    }
