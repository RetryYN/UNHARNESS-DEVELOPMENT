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
METRIC_TO_DOMAIN = {
    metric: domain
    for domain, metrics in DOMAIN_METRICS.items()
    for metric in metrics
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
REQUIRED_OBSERVATION_BINDING_FIELDS = (
    "prediction_id",
    "target_version",
    "digest",
    "environment",
    "inputs",
)
ALLOWED_ACCEPTANCE_KEYS = frozenset({
    "max_abs_rel_error",
    "max_delta_rel_error",
    "min_abs_hit_rate",
    "min_delta_hit_rate",
    "min_interval_coverage",
    "require_interval_coverage",
    "neutral_band",
})
UNOBSERVED_CAUSE_MARKERS = frozenset({
    "",
    "none",
    "null",
    "unobserved",
    "missing",
    "n/a",
    "unknown",
    "不明",
    "未観測",
    "未確認",
    "不詳",
    "わからない",
    "分からない",
})
MIN_ABS_DENOMINATOR = 1e-12
MAX_ABS_DENOMINATOR = 1e9
MIN_DENOMINATOR_RATIO = 1e-6
MAX_DENOMINATOR_RATIO = 1e6
DELTA_ZERO_EPS = 1e-12


def _to_finite_float(value: object) -> float | None:
    """Convert int/float (excluding bool) to finite float, catching OverflowError."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    try:
        num = float(value)
    except (OverflowError, ValueError, TypeError):
        return None
    if not math.isfinite(num):
        return None
    return num


def _is_finite_number(value: object) -> bool:
    return _to_finite_float(value) is not None


def _is_strict_bool(value: object) -> bool:
    return isinstance(value, bool)


def _is_substantially_empty(value: object) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return value is False
    if isinstance(value, str):
        return not value.strip()
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        return len(value) == 0
    if isinstance(value, (int, float)):
        num = _to_finite_float(value)
        return num is None or num == 0.0
    return False


def _require_string_keys(obj: object, path: str) -> None:
    if isinstance(obj, dict):
        for key, value in obj.items():
            if not isinstance(key, str) or not key:
                raise ValueError(f"{path} must use non-empty string keys, got {key!r}")
            _require_string_keys(value, f"{path}[{key!r}]")
    elif isinstance(obj, (list, tuple)):
        for idx, item in enumerate(obj):
            _require_string_keys(item, f"{path}[{idx}]")


def _canonical_json(payload: object) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _compute_digest(payload: dict) -> str:
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _parse_tz_timestamp(raw: object) -> datetime | None:
    """Parse a timezone-aware ISO8601 timestamp string, returning None otherwise."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        return None
    return dt


def _metric_unit(name: str, pred_entry: dict | None = None) -> str:
    if isinstance(pred_entry, dict):
        unit = pred_entry.get("unit")
        if isinstance(unit, str) and unit.strip():
            return unit.strip()
    if name.endswith("_s"):
        return "s"
    if name.endswith("_count"):
        return "count"
    if name.endswith("_mb"):
        return "mb"
    return "unitless"


def _is_non_negative_metric(name: str, pred_entry: dict | None = None) -> bool:
    if isinstance(pred_entry, dict) and "non_negative" in pred_entry:
        return bool(pred_entry["non_negative"])
    return name in METRIC_TO_DOMAIN or name.endswith(("_s", "_count", "_mb"))


def _is_zero_allowed(name: str, pred_entry: dict | None = None) -> bool:
    if isinstance(pred_entry, dict) and "allow_zero" in pred_entry:
        return bool(pred_entry["allow_zero"])
    if name.endswith("_s"):
        return False
    return True


def _validate_denominator_reason(denom_raw: object, scale: float, *, label: str = "denominator") -> str | None:
    denom = _to_finite_float(denom_raw)
    if denom is None or denom <= 0.0:
        return f"{label} must be a positive finite number"
    if denom < MIN_ABS_DENOMINATOR:
        return f"{label} is too small ({denom!r} < {MIN_ABS_DENOMINATOR})"
    if denom > MAX_ABS_DENOMINATOR:
        return f"{label} is too large ({denom!r} > {MAX_ABS_DENOMINATOR})"
    if scale > 0.0:
        ratio = denom / scale
        if ratio < MIN_DENOMINATOR_RATIO:
            return f"{label} ratio to scale is too small ({ratio:.3e} < {MIN_DENOMINATOR_RATIO})"
        if ratio > MAX_DENOMINATOR_RATIO:
            return f"{label} ratio to scale is too large ({ratio:.3e} > {MAX_DENOMINATOR_RATIO})"
    return None


def _neutral_band_for(name: str, acceptance: dict) -> float:
    band = acceptance.get("neutral_band", 0.0)
    if isinstance(band, dict):
        return _to_finite_float(band.get(name, 0.0)) or 0.0
    return _to_finite_float(band) or 0.0


def _change_direction(baseline: float, value: float, direction: str, neutral_band: float = 0.0) -> str:
    if abs(value - baseline) <= neutral_band:
        return "unchanged"
    if direction == "lower_is_better":
        return "improved" if value < baseline else "degraded"
    return "improved" if value > baseline else "degraded"


def _validate_spec(spec: dict) -> dict:
    if not isinstance(spec, dict):
        raise ValueError("prediction spec must be a dict")
    _require_string_keys(spec, "spec")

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
    if _parse_tz_timestamp(spec["frozen_at"]) is None:
        raise ValueError("frozen_at must be a timezone-aware ISO8601 string")

    for field in ("environment", "inputs", "proposal"):
        if _is_substantially_empty(spec[field]):
            raise ValueError(f"{field} must not be empty")

    baseline = spec["baseline"]
    predictions = spec["predictions"]
    if not isinstance(baseline, dict) or not baseline:
        raise ValueError("baseline must be a non-empty dict")
    if not isinstance(predictions, dict) or not predictions:
        raise ValueError("predictions must be a non-empty dict")

    for b_name, b_val in baseline.items():
        b_num = _to_finite_float(b_val)
        if b_num is None:
            raise ValueError(f"baseline[{b_name!r}] must be a finite number")
        pred_entry = predictions.get(b_name) if isinstance(predictions.get(b_name), dict) else None
        if _is_non_negative_metric(b_name, pred_entry) and b_num < 0.0:
            raise ValueError(f"baseline[{b_name!r}] must be non-negative")
        if pred_entry is not None and "allow_zero" in pred_entry and not _is_strict_bool(pred_entry["allow_zero"]):
            raise ValueError(f"predictions[{b_name!r}].allow_zero must be a bool")
        if pred_entry is not None and "non_negative" in pred_entry and not _is_strict_bool(pred_entry["non_negative"]):
            raise ValueError(f"predictions[{b_name!r}].non_negative must be a bool")
        if not _is_zero_allowed(b_name, pred_entry) and b_num == 0.0:
            raise ValueError(f"baseline[{b_name!r}] cannot be zero when allow_zero is False")

    for name, entry in predictions.items():
        if name not in baseline:
            raise ValueError(f"metric {name!r} missing from baseline")
        if not isinstance(entry, dict):
            raise ValueError(f"predictions[{name!r}] must be a dict")
        if "non_negative" in entry and not _is_strict_bool(entry["non_negative"]):
            raise ValueError(f"predictions[{name!r}].non_negative must be a bool")
        if "allow_zero" in entry and not _is_strict_bool(entry["allow_zero"]):
            raise ValueError(f"predictions[{name!r}].allow_zero must be a bool")

        non_neg = _is_non_negative_metric(name, entry)
        allow_zero = _is_zero_allowed(name, entry)
        b_num = _to_finite_float(baseline[name])
        assert b_num is not None

        predicted = _to_finite_float(entry.get("predicted"))
        if predicted is None:
            raise ValueError(f"predictions[{name!r}].predicted must be a finite number")
        if non_neg and predicted < 0.0:
            raise ValueError(f"predictions[{name!r}].predicted must be non-negative")
        if not allow_zero and predicted == 0.0:
            raise ValueError(f"predictions[{name!r}].predicted cannot be zero when allow_zero is False")

        interval = entry.get("interval")
        if not isinstance(interval, (list, tuple)) or len(interval) != 2:
            raise ValueError(f"predictions[{name!r}].interval must be [low, high] with low <= high")
        low = _to_finite_float(interval[0])
        high = _to_finite_float(interval[1])
        if low is None or high is None or low > high:
            raise ValueError(f"predictions[{name!r}].interval must be [low, high] with low <= high")
        if non_neg and low < 0.0:
            raise ValueError(f"predictions[{name!r}].interval lower bound must be non-negative")
        if not math.isfinite(high - low):
            raise ValueError(f"predictions[{name!r}].interval width must be finite")
        if not (low <= predicted <= high):
            raise ValueError(f"predictions[{name!r}].predicted must lie within interval")

        direction = entry.get("direction")
        if direction not in VALID_DIRECTIONS:
            raise ValueError(f"predictions[{name!r}].direction must be one of {VALID_DIRECTIONS}")

        scale = max(abs(b_num), abs(predicted))
        denom_err = _validate_denominator_reason(entry.get("denominator"), scale, label=f"predictions[{name!r}].denominator")
        if denom_err is not None:
            raise ValueError(denom_err)

        if "delta_denominator" in entry:
            pred_delta_abs = abs(predicted - b_num)
            d_err = _validate_denominator_reason(
                entry["delta_denominator"],
                pred_delta_abs if pred_delta_abs > 0.0 else scale,
                label=f"predictions[{name!r}].delta_denominator",
            )
            if d_err is not None:
                raise ValueError(d_err)

        domain = entry.get("domain")
        if domain not in VALID_DOMAINS:
            raise ValueError(f"predictions[{name!r}].domain must be one of {VALID_DOMAINS}")
        if name in METRIC_TO_DOMAIN and domain != METRIC_TO_DOMAIN[name]:
            raise ValueError(
                f"metric {name!r} belongs to domain {METRIC_TO_DOMAIN[name]!r}, not {domain!r}"
            )
        if "side_effect" in entry and not _is_strict_bool(entry["side_effect"]):
            raise ValueError(f"predictions[{name!r}].side_effect must be a bool")

    acceptance = spec["acceptance"]
    if not isinstance(acceptance, dict) or not acceptance:
        raise ValueError("acceptance must be a non-empty dict")
    unknown_acc = sorted(set(acceptance.keys()) - ALLOWED_ACCEPTANCE_KEYS)
    if unknown_acc:
        raise ValueError(f"unknown acceptance keys: {', '.join(unknown_acc)}")

    for tol_key in ("max_abs_rel_error", "max_delta_rel_error"):
        if tol_key in acceptance:
            val = _to_finite_float(acceptance[tol_key])
            if val is None or val < 0.0:
                raise ValueError(f"acceptance[{tol_key!r}] must be a non-negative finite number")
    for rate_key in ("min_abs_hit_rate", "min_delta_hit_rate", "min_interval_coverage"):
        if rate_key in acceptance:
            val = _to_finite_float(acceptance[rate_key])
            if val is None or not (0.0 <= val <= 1.0):
                raise ValueError(f"acceptance[{rate_key!r}] must be a finite number in [0, 1]")
    if "require_interval_coverage" in acceptance and not _is_strict_bool(acceptance["require_interval_coverage"]):
        raise ValueError("acceptance['require_interval_coverage'] must be a bool")
    if "neutral_band" in acceptance:
        nb = acceptance["neutral_band"]
        if isinstance(nb, dict):
            for k, v in nb.items():
                if k not in baseline and k not in predictions:
                    raise ValueError(f"acceptance.neutral_band references unknown metric {k!r}")
                v_num = _to_finite_float(v)
                if v_num is None or v_num < 0.0:
                    raise ValueError(f"acceptance.neutral_band[{k!r}] must be a non-negative finite number")
        else:
            nb_num = _to_finite_float(nb)
            if nb_num is None or nb_num < 0.0:
                raise ValueError("acceptance['neutral_band'] must be a non-negative finite number")

    normalized = copy.deepcopy(spec)
    normalized.pop("digest", None)
    return normalized


def freeze_prediction(spec: dict) -> dict:
    """Validate and freeze a prediction spec with a tamper-evident SHA-256 digest."""
    payload = _validate_spec(spec)
    frozen = copy.deepcopy(payload)
    frozen["digest"] = _compute_digest(payload)
    return frozen


def verify_frozen(frozen: dict, *, expected_digest: str | None = None) -> dict:
    """Verify digest integrity, optional expected_digest, and full spec validity."""
    if not isinstance(frozen, dict) or "digest" not in frozen:
        raise ValueError("frozen prediction must be a dict containing 'digest'")
    recorded_digest = frozen["digest"]
    if not isinstance(recorded_digest, str) or not recorded_digest:
        raise ValueError("frozen prediction digest must be a non-empty string")
    if expected_digest is not None:
        if not isinstance(expected_digest, str) or not expected_digest:
            raise ValueError("expected_digest must be a non-empty string")
        if recorded_digest != expected_digest:
            raise ValueError("expected digest mismatch")
    payload = {k: v for k, v in frozen.items() if k != "digest"}
    actual_digest = _compute_digest(payload)
    if actual_digest != recorded_digest:
        raise ValueError("tampered prediction: digest mismatch")
    _validate_spec(payload)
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
    if not _is_strict_bool(cause_observed):
        raise ValueError("cause_observed must be a bool")

    cause_text = "" if stop_cause is None else str(stop_cause).strip()
    cause_is_unknown = cause_text.lower() in UNOBSERVED_CAUSE_MARKERS

    if not cause_observed:
        if not cause_is_unknown:
            raise ValueError(
                f"unobservable stop cause for {domain!r} must be 'unknown', not speculated as {stop_cause!r}"
            )
        normalized_cause = "unknown"
    else:
        normalized_cause = "unknown" if cause_is_unknown else cause_text

    expected_keys = DOMAIN_METRICS[domain]
    metrics = {}
    missing = []
    invalid = []
    for key in expected_keys:
        value = measurements.get(key)
        if value is None:
            metrics[key] = None
            missing.append(key)
            continue
        num = _to_finite_float(value)
        if num is None:
            metrics[key] = None
            invalid.append(key)
        elif _is_non_negative_metric(key) and num < 0.0:
            metrics[key] = None
            invalid.append(key)
        elif not _is_zero_allowed(key) and num == 0.0:
            metrics[key] = None
            invalid.append(key)
        else:
            metrics[key] = num

    unexpected = sorted(set(measurements.keys()) - set(expected_keys))
    return {
        "domain": domain,
        "metrics": metrics,
        "missing_metrics": missing,
        "invalid_metrics": invalid,
        "unexpected_metrics": unexpected,
        "complete": not missing and not invalid and not unexpected,
        "stop_cause": normalized_cause,
        "cause_observed": bool(cause_observed and normalized_cause != "unknown"),
    }


def _evaluate_metric(name: str, baseline_value: float, pred_entry: dict, actual: object, acceptance: dict) -> dict:
    b_num = _to_finite_float(baseline_value)
    predicted = _to_finite_float(pred_entry.get("predicted"))
    interval = pred_entry.get("interval")
    low = _to_finite_float(interval[0]) if isinstance(interval, (list, tuple)) and len(interval) == 2 else None
    high = _to_finite_float(interval[1]) if isinstance(interval, (list, tuple)) and len(interval) == 2 else None
    direction = pred_entry.get("direction")
    denominator_raw = pred_entry.get("denominator")
    domain = pred_entry.get("domain")
    is_side_effect = bool(pred_entry.get("side_effect", False)) or domain == "side_effect"
    unit = _metric_unit(name, pred_entry)
    non_neg = _is_non_negative_metric(name, pred_entry)
    allow_zero = _is_zero_allowed(name, pred_entry)

    interval_width = (high - low) if (low is not None and high is not None) else None
    if interval_width is not None and not math.isfinite(interval_width):
        interval_width = None

    max_abs_rel = _to_finite_float(acceptance.get("max_abs_rel_error", 0.2))
    max_delta_rel = _to_finite_float(acceptance.get("max_delta_rel_error", 0.2))
    if max_abs_rel is None:
        max_abs_rel = 0.2
    if max_delta_rel is None:
        max_delta_rel = 0.2
    neutral_band = _neutral_band_for(name, acceptance)

    base_row = {
        "metric": name,
        "domain": domain,
        "unit": unit,
        "side_effect": is_side_effect,
        "direction": direction,
        "baseline": b_num,
        "predicted": predicted,
        "interval": [low, high] if (low is not None and high is not None) else None,
        "interval_width": interval_width,
        "denominator": denominator_raw,
        "delta_denominator": pred_entry.get("delta_denominator"),
        "actual": None,
    }

    if b_num is None or predicted is None or low is None or high is None or interval_width is None:
        return {
            **base_row,
            "status": "invalid_spec",
            "abs_hit": None,
            "delta_hit": None,
            "in_interval": None,
            "outcome": "unknown",
        }

    scale = max(abs(b_num), abs(predicted))
    denom_err = _validate_denominator_reason(denominator_raw, scale)
    if denom_err is not None:
        return {
            **base_row,
            "status": "invalid_denominator",
            "denominator_reason": denom_err,
            "abs_hit": None,
            "delta_hit": None,
            "in_interval": None,
            "outcome": "unknown",
        }

    if actual is None:
        return {
            **base_row,
            "status": "missing",
            "abs_hit": None,
            "delta_hit": None,
            "in_interval": None,
            "outcome": "unknown",
        }

    actual_f = _to_finite_float(actual)
    if actual_f is None:
        return {
            **base_row,
            "status": "invalid_actual",
            "invalid_reason": "non_finite_or_non_numeric",
            "abs_hit": None,
            "delta_hit": None,
            "in_interval": None,
            "outcome": "unknown",
        }

    if non_neg and actual_f < 0.0:
        return {
            **base_row,
            "status": "invalid_actual",
            "invalid_reason": "negative_value",
            "abs_hit": None,
            "delta_hit": None,
            "in_interval": None,
            "outcome": "unknown",
        }

    if not allow_zero and actual_f == 0.0:
        return {
            **base_row,
            "status": "implausible_zero",
            "invalid_reason": "implausible_zero",
            "abs_hit": None,
            "delta_hit": None,
            "in_interval": None,
            "outcome": "unknown",
        }

    denom_f = _to_finite_float(denominator_raw)
    assert denom_f is not None

    predicted_delta = predicted - b_num
    actual_delta = actual_f - b_num

    abs_error = abs(actual_f - predicted)
    abs_rel_error = abs_error / denom_f
    delta_error = abs(actual_delta - predicted_delta)

    explicit_delta_denom = pred_entry.get("delta_denominator")
    delta_denom_reason: str | None = None
    if explicit_delta_denom is not None:
        d_scale = abs(predicted_delta) if abs(predicted_delta) > 0.0 else scale
        d_err = _validate_denominator_reason(explicit_delta_denom, d_scale, label="delta_denominator")
        if d_err is not None:
            delta_denom_f = None
            delta_denom_reason = d_err
        else:
            delta_denom_f = _to_finite_float(explicit_delta_denom)
    else:
        if abs(predicted_delta) < DELTA_ZERO_EPS:
            delta_denom_f = None
            delta_denom_reason = "predicted_delta_near_zero"
        else:
            delta_denom_f = abs(predicted_delta)

    predicted_outcome = _change_direction(b_num, predicted, direction, neutral_band)
    actual_outcome = _change_direction(b_num, actual_f, direction, neutral_band)
    direction_match = predicted_outcome == actual_outcome

    if delta_denom_f is not None:
        delta_rel_error: float | None = delta_error / delta_denom_f
        delta_hit: bool | None = (delta_rel_error <= max_delta_rel) and direction_match
    else:
        delta_rel_error = None
        delta_hit = None

    return {
        **base_row,
        "actual": actual_f,
        "status": "evaluated",
        "predicted_delta": predicted_delta,
        "actual_delta": actual_delta,
        "abs_error": abs_error,
        "abs_rel_error": abs_rel_error,
        "delta_error": delta_error,
        "delta_denominator": delta_denom_f,
        "delta_denominator_reason": delta_denom_reason,
        "delta_rel_error": delta_rel_error,
        "abs_hit": abs_rel_error <= max_abs_rel,
        "delta_hit": delta_hit,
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


def _interval_widths_summary(rows: list[dict]) -> tuple[dict[str, dict], dict[str, float]]:
    by_metric: dict[str, dict] = {}
    by_unit_values: dict[str, list[float]] = {}
    for row in rows:
        width = row.get("interval_width")
        unit = row.get("unit", "unitless")
        if width is not None and math.isfinite(width):
            by_metric[row["metric"]] = {"width": width, "unit": unit}
            by_unit_values.setdefault(unit, []).append(width)
    by_unit = {unit: _mean(vals) for unit, vals in sorted(by_unit_values.items()) if vals}
    return by_metric, by_unit


def _check_observation_binding(payload: dict, recorded_digest: str, observation: dict) -> list[str]:
    errors: list[str] = []
    try:
        _require_string_keys(observation, "observation")
    except ValueError as exc:
        return [str(exc)]

    for field in REQUIRED_OBSERVATION_BINDING_FIELDS:
        if field not in observation or observation[field] is None:
            errors.append(f"missing observation binding field: {field}")
            continue
        expected = recorded_digest if field == "digest" else payload[field]
        actual = observation[field]
        try:
            same = _canonical_json(actual) == _canonical_json(expected)
        except (TypeError, ValueError):
            same = False
        if not same:
            errors.append(f"observation binding mismatch for {field}")
    return errors


def _check_timestamps(
    mode: str,
    frozen_at: object,
    observed_at: object,
    evaluated_at: object,
) -> list[str]:
    errors: list[str] = []
    dt_frozen = _parse_tz_timestamp(frozen_at)
    dt_observed = _parse_tz_timestamp(observed_at)
    dt_evaluated = _parse_tz_timestamp(evaluated_at)

    if dt_frozen is None:
        errors.append("invalid_or_naive_frozen_at")
    if dt_observed is None:
        errors.append("invalid_or_naive_observed_at")
    if dt_evaluated is None:
        errors.append("invalid_or_naive_evaluated_at")
    if errors:
        return errors

    assert dt_frozen is not None and dt_observed is not None and dt_evaluated is not None
    if dt_observed > dt_evaluated:
        errors.append("observation_after_evaluation")
    if mode == "prospective":
        if dt_observed < dt_frozen:
            errors.append("observation_before_freeze")
        if dt_evaluated < dt_frozen:
            errors.append("evaluation_before_freeze")
    return errors


def _evaluate_unpredicted_metrics(payload: dict, actuals: dict, acceptance: dict) -> tuple[dict[str, dict], list[str], list[str]]:
    unpredicted: dict[str, dict] = {}
    degraded: list[str] = []
    invalid: list[str] = []
    baseline = payload["baseline"]
    predicted_keys = set(payload["predictions"].keys())

    for name in sorted(actuals.keys()):
        if name in predicted_keys:
            continue
        raw_val = actuals[name]
        unit = _metric_unit(name)
        non_neg = _is_non_negative_metric(name)
        allow_zero = _is_zero_allowed(name)

        if raw_val is None:
            unpredicted[name] = {
                "metric": name,
                "unit": unit,
                "baseline": baseline.get(name),
                "actual": None,
                "status": "missing",
                "outcome": "unknown",
            }
            invalid.append(name)
            continue

        val_f = _to_finite_float(raw_val)
        if val_f is None or (non_neg and val_f < 0.0) or (not allow_zero and val_f == 0.0):
            unpredicted[name] = {
                "metric": name,
                "unit": unit,
                "baseline": baseline.get(name),
                "actual": None,
                "status": "implausible_zero" if (val_f == 0.0 and not allow_zero) else "invalid_actual",
                "outcome": "unknown",
            }
            invalid.append(name)
            continue

        if name in baseline:
            b_val = _to_finite_float(baseline[name])
            assert b_val is not None
            neutral_band = _neutral_band_for(name, acceptance)
            outcome = _change_direction(b_val, val_f, "lower_is_better", neutral_band)
            unpredicted[name] = {
                "metric": name,
                "unit": unit,
                "baseline": b_val,
                "actual": val_f,
                "status": "evaluated",
                "outcome": outcome,
            }
            if outcome == "degraded":
                degraded.append(name)
        else:
            unpredicted[name] = {
                "metric": name,
                "unit": unit,
                "baseline": None,
                "actual": val_f,
                "status": "unbaselined",
                "outcome": "unknown",
            }

    return unpredicted, degraded, invalid


def evaluate_prediction(
    frozen: dict,
    observation: dict,
    *,
    expected_digest: str | None = None,
    evaluated_at: str | None = None,
) -> dict:
    """Compare a frozen prediction against observations without authorizing actions."""
    payload = verify_frozen(frozen, expected_digest=expected_digest)
    if not isinstance(observation, dict):
        raise ValueError("observation must be a dict")
    actuals = observation.get("actuals")
    if not isinstance(actuals, dict):
        raise ValueError("observation['actuals'] must be a dict")

    obs_evaluated_at = observation.get("evaluated_at")
    effective_evaluated_at = evaluated_at if evaluated_at is not None else obs_evaluated_at
    observed_at = observation.get("observed_at")

    binding_errors = _check_observation_binding(payload, frozen["digest"], observation)
    if evaluated_at is not None and obs_evaluated_at is not None and evaluated_at != obs_evaluated_at:
        binding_errors.append("evaluated_at_mismatch")

    timestamp_errors = _check_timestamps(
        payload["mode"],
        payload["frozen_at"],
        observed_at,
        effective_evaluated_at,
    )

    stop_causes_input = observation.get("stop_causes", {})
    if not isinstance(stop_causes_input, dict):
        raise ValueError("observation['stop_causes'] must be a dict")
    unknown_cause_domains = sorted(set(stop_causes_input.keys()) - set(DOMAIN_METRICS.keys()))
    if unknown_cause_domains:
        raise ValueError(f"unknown stop_causes domains: {', '.join(unknown_cause_domains)}")

    acceptance = payload["acceptance"]
    metric_results = {}
    side_effects = {}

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

    unpredicted_metrics, unpredicted_degraded, unpredicted_invalid = _evaluate_unpredicted_metrics(
        payload, actuals, acceptance
    )

    domain_reports = {}
    for domain_name in DOMAIN_METRICS:
        cause_info = stop_causes_input.get(domain_name, {})
        if not isinstance(cause_info, dict):
            raise ValueError(f"stop_causes[{domain_name!r}] must be a dict")
        observed_flag = cause_info.get("observed", False)
        if not _is_strict_bool(observed_flag):
            raise ValueError(f"stop_causes[{domain_name!r}].observed must be a bool")
        domain_actuals = {k: actuals.get(k) for k in DOMAIN_METRICS[domain_name] if k in actuals}
        domain_reports[domain_name] = separate_domain_metrics(
            domain_name,
            domain_actuals,
            stop_cause=cause_info.get("cause"),
            cause_observed=observed_flag,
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

    abs_hit_rate = _rate([r["abs_hit"] for r in evaluated if r["abs_hit"] is not None])
    delta_hit_values = [r["delta_hit"] for r in evaluated if r["delta_hit"] is not None]
    delta_hit_rate = _rate(delta_hit_values)
    interval_coverage_rate = _rate([r["in_interval"] for r in evaluated if r["in_interval"] is not None])
    widths_by_metric, widths_by_unit = _interval_widths_summary(evaluated)

    min_abs_hit_rate = _to_finite_float(acceptance.get("min_abs_hit_rate", 1.0))
    min_delta_hit_rate = _to_finite_float(acceptance.get("min_delta_hit_rate", 1.0))
    min_interval_coverage = _to_finite_float(acceptance.get("min_interval_coverage", 1.0))
    require_coverage = acceptance.get("require_interval_coverage", True)
    assert min_abs_hit_rate is not None and min_delta_hit_rate is not None and min_interval_coverage is not None

    failed_criteria: list[str] = []
    if abs_hit_rate is not None and abs_hit_rate < min_abs_hit_rate:
        failed_criteria.append("abs_hit_rate_not_met")
    if delta_hit_rate is not None and delta_hit_rate < min_delta_hit_rate:
        failed_criteria.append("delta_hit_rate_not_met")
    if require_coverage and interval_coverage_rate is not None and interval_coverage_rate < min_interval_coverage:
        failed_criteria.append("interval_coverage_not_met")

    all_degraded = sorted(set(degraded) | set(side_degraded) | set(unpredicted_degraded))
    any_improved = bool(improved or side_improved)

    if binding_errors:
        decision, reason = "hold", "observation_binding_mismatch"
    elif timestamp_errors:
        decision, reason = "hold", timestamp_errors[0]
    elif missing or unpredicted_invalid:
        decision, reason = "hold", "missing_or_invalid_observation"
    elif any_improved and all_degraded:
        decision, reason = "hold", "mixed_improvement_and_degradation"
    elif all_degraded:
        decision, reason = "reject", "degradation_observed"
    elif not improved:
        decision, reason = "hold", "no_improvement_observed"
    elif failed_criteria:
        decision, reason = "hold", failed_criteria[0]
    else:
        decision, reason = "adopt_candidate", "criteria_met"

    return {
        "prediction_id": payload["prediction_id"],
        "mode": payload["mode"],
        "target_version": payload["target_version"],
        "digest": frozen["digest"],
        "frozen_at": payload["frozen_at"],
        "observed_at": observed_at,
        "evaluated_at": effective_evaluated_at,
        "binding_ok": not binding_errors,
        "binding_errors": binding_errors,
        "timestamp_errors": timestamp_errors,
        "absolute_hit_rate": abs_hit_rate,
        "delta_hit_rate": delta_hit_rate,
        "interval_coverage_rate": interval_coverage_rate,
        "interval_widths_by_metric": widths_by_metric,
        "interval_widths_by_unit": widths_by_unit,
        "failed_criteria": failed_criteria,
        "metrics": metric_results,
        "evaluated_metric_count": len(evaluated),
        "missing_metric_count": len(missing),
        "unpredicted_metrics": unpredicted_metrics,
        "unpredicted_degraded_metrics": unpredicted_degraded,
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
    abs_hits: list[bool] = []
    delta_hits: list[bool] = []
    in_intervals: list[bool] = []
    widths_by_metric_vals: dict[str, list[float]] = {}
    widths_by_unit_vals: dict[str, list[float]] = {}
    side_degraded_count = 0
    evaluated_metric_count = 0
    missing_metric_count = 0
    decisions: dict[str, int] = {}

    for item in items:
        decision = item["decision"]
        decisions[decision] = decisions.get(decision, 0) + 1
        side_degraded_count += len(item["side_effects"]["degraded"])
        for row in item["metrics"].values():
            if row["status"] == "evaluated":
                evaluated_metric_count += 1
                if row["abs_hit"] is not None:
                    abs_hits.append(row["abs_hit"])
                if row["delta_hit"] is not None:
                    delta_hits.append(row["delta_hit"])
                if row["in_interval"] is not None:
                    in_intervals.append(row["in_interval"])
                width = row.get("interval_width")
                unit = row.get("unit", "unitless")
                if width is not None and math.isfinite(width):
                    widths_by_metric_vals.setdefault(row["metric"], []).append(width)
                    widths_by_unit_vals.setdefault(unit, []).append(width)
            else:
                missing_metric_count += 1

    return {
        "count": len(items),
        "evaluated_metric_count": evaluated_metric_count,
        "missing_metric_count": missing_metric_count,
        "absolute_hit_rate": _rate(abs_hits),
        "delta_hit_rate": _rate(delta_hits),
        "interval_coverage_rate": _rate(in_intervals),
        "interval_widths_by_metric": {k: _mean(v) for k, v in sorted(widths_by_metric_vals.items()) if v},
        "interval_widths_by_unit": {k: _mean(v) for k, v in sorted(widths_by_unit_vals.items()) if v},
        "side_effect_degradation_count": side_degraded_count,
        "decisions": decisions,
    }


def _index_frozen_records(frozen_records: dict | list | tuple) -> dict[str, dict]:
    records_list: list[dict]
    if isinstance(frozen_records, dict):
        records_list = list(frozen_records.values())
    elif isinstance(frozen_records, (list, tuple)):
        records_list = list(frozen_records)
    else:
        raise ValueError("frozen_records must be a dict, list, or tuple of frozen prediction records")

    indexed: dict[str, dict] = {}
    for record in records_list:
        payload = verify_frozen(record)
        pid = payload["prediction_id"]
        if pid in indexed:
            raise ValueError(f"duplicate prediction_id in frozen_records: {pid!r}")
        indexed[pid] = record
    return indexed


def summarize_evaluations(
    evaluations: list[dict],
    *,
    frozen_records: dict | list | tuple | None = None,
    expected_mode: str | None = None,
) -> dict:
    """Aggregate prospective and retrospective evaluations separately."""
    if expected_mode is not None and expected_mode not in VALID_MODES:
        raise ValueError(f"invalid expected_mode: {expected_mode!r}")

    indexed_frozen = _index_frozen_records(frozen_records) if frozen_records is not None else None
    seen_ids: set[str] = set()
    prospective: list[dict] = []
    retrospective: list[dict] = []

    for item in evaluations:
        if not isinstance(item, dict):
            raise ValueError("each evaluation must be a dict")
        pid = item.get("prediction_id")
        if not isinstance(pid, str) or not pid.strip():
            raise ValueError("evaluation missing valid prediction_id")
        if pid in seen_ids:
            raise ValueError(f"duplicate prediction_id in summary: {pid!r}")
        seen_ids.add(pid)

        if indexed_frozen is not None:
            if pid not in indexed_frozen:
                raise ValueError(f"missing frozen record for prediction_id {pid!r}")
            frozen = indexed_frozen[pid]
            if item.get("digest") != frozen["digest"]:
                raise ValueError(f"evaluation digest mismatch for prediction_id {pid!r}")
            authoritative_mode = frozen["mode"]
            if item.get("mode") != authoritative_mode:
                raise ValueError(
                    f"evaluation mode {item.get('mode')!r} does not match frozen record mode {authoritative_mode!r}"
                )
            mode = authoritative_mode
        else:
            mode = item.get("mode")
            if mode not in VALID_MODES:
                raise ValueError(f"invalid evaluation mode: {mode!r}")

        if expected_mode is not None and mode != expected_mode:
            raise ValueError(f"{mode} evaluation cannot be mixed into {expected_mode} summary")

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
