"""Issue #143: Stage 18 prediction reconciliation, counterexample feedback, and holdout calibration evaluation.

Connects Stage 18 (handoff / post-operation review) back to requirements,
design, and regression tests without mutating past frozen predictions:
1. Reconcile frozen predictions against observations, strictly separating
   ``miss``, ``missing``, ``env_diff``, and ``unexpected_side_effect``.
   Store records in an append-only, tamper-evident hash-chained ledger.
2. Link counterexamples and errors to requirements (``UH``/``F``), design,
   and repro tests; route unknown expectations back to requirements and
   carry over unexecuted repro tests across iterations.
3. Evaluate fixed vs calibrated models on a strictly disjoint holdout period
   (rejecting any sample ID overlap / data leakage) across four metrics:
   ``accuracy``, ``false_approval_rate``, ``opportunity_loss_rate``, and
   ``measurement_cost``. Recommend ``rollback`` on degradation and provide
   verified restoration of the prior fixed model snapshot.

This module uses only the Python standard library and never authorizes
handoffs or merges.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from datetime import datetime, timezone

from prediction_check import evaluate_prediction, verify_frozen

ISSUE_CATEGORIES = ("miss", "missing", "env_diff", "unexpected_side_effect")
VALID_ROUTES = ("requirements", "design_and_regression", "environment_check", "observation", "none")
REQ_ID_PATTERN = re.compile(r"^(UH|F)-\d+$")


def _canonical_json(payload: object) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _sha256(payload: object) -> str:
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _is_finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _diff_environments(expected_env: object, actual_env: object) -> dict:
    """Return structured differences between predicted and observed environments."""
    if not isinstance(expected_env, dict) or not isinstance(actual_env, dict):
        if expected_env != actual_env:
            return {"_environment": {"expected": copy.deepcopy(expected_env), "actual": copy.deepcopy(actual_env)}}
        return {}
    diffs: dict[str, dict] = {}
    for key in sorted(set(expected_env.keys()) | set(actual_env.keys())):
        if key not in expected_env:
            diffs[key] = {"expected": None, "actual": copy.deepcopy(actual_env[key]), "kind": "added"}
        elif key not in actual_env:
            diffs[key] = {"expected": copy.deepcopy(expected_env[key]), "actual": None, "kind": "removed"}
        elif expected_env[key] != actual_env[key]:
            diffs[key] = {
                "expected": copy.deepcopy(expected_env[key]),
                "actual": copy.deepcopy(actual_env[key]),
                "kind": "changed",
            }
    return diffs


class FeedbackLedger:
    """Append-only, hash-chained ledger that forbids overwriting past predictions."""

    def __init__(self) -> None:
        self._entries: list[dict] = []
        self._prediction_digests: dict[str, str] = {}

    def __len__(self) -> int:
        return len(self._entries)

    def append_prediction(self, frozen_prediction: dict, *, recorded_at: str | None = None) -> dict:
        """Freeze a copy of a prediction into the ledger; reject overwrites or edits."""
        verify_frozen(frozen_prediction)
        prediction_id = frozen_prediction["prediction_id"]
        digest = frozen_prediction["digest"]
        if prediction_id in self._prediction_digests:
            raise ValueError(
                f"past prediction {prediction_id!r} already exists in ledger and cannot be overwritten"
            )
        record = {
            "kind": "prediction",
            "prediction_id": prediction_id,
            "prediction_digest": digest,
            "payload": copy.deepcopy(frozen_prediction),
        }
        entry = self._append_entry(record, recorded_at=recorded_at)
        self._prediction_digests[prediction_id] = digest
        return copy.deepcopy(entry)

    def append_reconciliation(self, reconciliation: dict, *, recorded_at: str | None = None) -> dict:
        """Append a Stage 18 reconciliation result without modifying prior predictions."""
        prediction_id = reconciliation.get("prediction_id")
        prediction_digest = reconciliation.get("prediction_digest")
        if not prediction_id or not prediction_digest:
            raise ValueError("reconciliation must include prediction_id and prediction_digest")
        if prediction_id in self._prediction_digests and self._prediction_digests[prediction_id] != prediction_digest:
            raise ValueError(
                f"cannot append reconciliation for {prediction_id!r}: prediction digest mismatch"
            )
        record = {
            "kind": "reconciliation",
            "prediction_id": prediction_id,
            "prediction_digest": prediction_digest,
            "payload": copy.deepcopy(reconciliation),
        }
        entry = self._append_entry(record, recorded_at=recorded_at)
        return copy.deepcopy(entry)

    def _append_entry(self, record: dict, *, recorded_at: str | None = None) -> dict:
        prev_digest = self._entries[-1]["digest"] if self._entries else "0" * 64
        body = {
            "seq": len(self._entries) + 1,
            "recorded_at": recorded_at or _utc_now_iso(),
            "prev_digest": prev_digest,
            "record": record,
        }
        entry = {**body, "digest": _sha256(body)}
        self._entries.append(entry)
        return entry

    def get_prediction(self, prediction_id: str) -> dict:
        """Return an immutable copy of a previously recorded prediction."""
        for entry in self._entries:
            rec = entry["record"]
            if rec["kind"] == "prediction" and rec["prediction_id"] == prediction_id:
                return copy.deepcopy(rec["payload"])
        raise KeyError(f"prediction {prediction_id!r} not found in ledger")

    def entries(self) -> list[dict]:
        """Return deep copies of all ledger entries."""
        return copy.deepcopy(self._entries)

    def verify_chain(self) -> bool:
        """Verify the hash chain and immutability of every stored entry."""
        prev_digest = "0" * 64
        for idx, entry in enumerate(self._entries, start=1):
            if entry.get("seq") != idx:
                raise ValueError(f"ledger sequence mismatch at index {idx}")
            if entry.get("prev_digest") != prev_digest:
                raise ValueError(f"ledger prev_digest mismatch at seq {idx}")
            recorded_digest = entry.get("digest")
            body = {k: v for k, v in entry.items() if k != "digest"}
            if _sha256(body) != recorded_digest:
                raise ValueError(f"ledger entry tampered at seq {idx}")
            prev_digest = recorded_digest
        return True


def reconcile_stage18(
    frozen_prediction: dict,
    observation: dict,
    *,
    ledger: FeedbackLedger | None = None,
    recorded_at: str | None = None,
) -> dict:
    """Reconcile a frozen prediction against Stage 18 observations.

    Distinguishes four issue categories without overwriting the original prediction:
    - ``miss``: evaluated primary metric outside predicted interval or hit tolerance.
    - ``missing``: predicted metric absent, None, or invalid in observation.
    - ``env_diff``: target_version or environment differs from frozen prediction.
    - ``unexpected_side_effect``: observed side-effect degradation or unpredicted
      side-effect events reported in observation.
    """
    payload = verify_frozen(frozen_prediction)
    eval_result = evaluate_prediction(frozen_prediction, observation)

    observed_version = observation.get("target_version", payload["target_version"])
    observed_env = observation.get("environment", payload["environment"])
    version_mismatch = observed_version != payload["target_version"]
    env_diffs = _diff_environments(payload["environment"], observed_env)
    has_env_diff = bool(version_mismatch or env_diffs)

    raw_unexpected = observation.get("unexpected_side_effects", [])
    if not isinstance(raw_unexpected, list):
        raise ValueError("observation['unexpected_side_effects'] must be a list")
    unexpected_events = copy.deepcopy(raw_unexpected)

    per_metric: dict[str, dict] = {}
    categories_set: set[str] = set()
    if has_env_diff:
        categories_set.add("env_diff")

    for name, row in eval_result["metrics"].items():
        labels: list[str] = []
        if row["status"] in ("missing", "invalid_actual", "invalid_denominator"):
            labels.append("missing")
        elif row["side_effect"]:
            if row["outcome"] == "degraded":
                labels.append("unexpected_side_effect")
            elif not row["in_interval"] or not row["abs_hit"] or not row["delta_hit"]:
                labels.append("miss")
        else:
            if not row["in_interval"] or not row["abs_hit"] or not row["delta_hit"]:
                labels.append("miss")

        if has_env_diff:
            labels.append("env_diff")

        if not labels:
            labels = ["matched"]
        else:
            for label in labels:
                if label in ISSUE_CATEGORIES:
                    categories_set.add(label)

        per_metric[name] = {
            "metric": name,
            "domain": row["domain"],
            "side_effect": row["side_effect"],
            "status": row["status"],
            "predicted": row["predicted"],
            "actual": row["actual"],
            "interval": copy.deepcopy(row["interval"]),
            "in_interval": row["in_interval"],
            "abs_hit": row["abs_hit"],
            "delta_hit": row["delta_hit"],
            "outcome": row["outcome"],
            "classifications": labels,
        }

    # Check for extra observed metrics that were not declared in the prediction.
    actuals = observation.get("actuals", {})
    extra_metrics = sorted(set(actuals.keys()) - set(payload["predictions"].keys()))
    if unexpected_events or extra_metrics or eval_result["side_effects"]["degraded"]:
        categories_set.add("unexpected_side_effect")

    categories = [cat for cat in ISSUE_CATEGORIES if cat in categories_set]
    reconciliation = {
        "prediction_id": payload["prediction_id"],
        "prediction_digest": frozen_prediction["digest"],
        "predicted_version": payload["target_version"],
        "observed_version": observed_version,
        "version_mismatch": version_mismatch,
        "predicted_environment": copy.deepcopy(payload["environment"]),
        "observed_environment": copy.deepcopy(observed_env),
        "env_diffs": env_diffs,
        "categories": categories,
        "metric_classifications": per_metric,
        "unexpected_side_effects": {
            "events": unexpected_events,
            "degraded_metrics": list(eval_result["side_effects"]["degraded"]),
            "extra_unpredicted_metrics": extra_metrics,
        },
        "has_issue": bool(categories),
        "original_prediction_immutable": True,
        "authorize_handoff": False,
        "authorize_merge": False,
    }

    if ledger is not None:
        if payload["prediction_id"] not in ledger._prediction_digests:
            ledger.append_prediction(frozen_prediction, recorded_at=recorded_at)
        ledger.append_reconciliation(reconciliation, recorded_at=recorded_at)

    return reconciliation


def _normalize_requirement_ids(raw: object) -> list[str]:
    if raw is None:
        return []
    items = [raw] if isinstance(raw, str) else list(raw) if isinstance(raw, (list, tuple)) else None
    if items is None:
        raise ValueError("requirement_id(s) must be a string or list of strings")
    result: list[str] = []
    for item in items:
        if not isinstance(item, str) or not REQ_ID_PATTERN.match(item.strip()):
            raise ValueError(f"invalid requirement id {item!r}; expected UH-<n> or F-<n>")
        result.append(item.strip())
    return result


def route_counterexample(
    reconciliation: dict,
    *,
    link: dict,
    previous_pending: list[dict] | None = None,
) -> dict:
    """Link a Stage 18 error/counterexample to requirements, design, and repro tests.

    Rules:
    - If ``expectation_known`` is False or ``expected`` is None, route back to
      ``"requirements"`` so the acceptance expectation is decided before coding.
    - Unexecuted repro tests from ``previous_pending`` are always carried over
      in ``pending_repro_tests`` and never silently dropped.
    """
    if not isinstance(reconciliation, dict) or "categories" not in reconciliation:
        raise ValueError("reconciliation must be a valid dict from reconcile_stage18")
    if not isinstance(link, dict):
        raise ValueError("link must be a dict")

    req_ids = _normalize_requirement_ids(link.get("requirement_ids") or link.get("requirement_id"))
    design_ref = link.get("design_ref")
    repro_test = link.get("repro_test")
    repro_id = link.get("repro_id") or repro_test
    repro_executed = bool(link.get("repro_executed", False))
    expectation_known = bool(link.get("expectation_known", link.get("expected") is not None))
    expected_value = link.get("expected")
    categories = list(reconciliation["categories"])

    # Determine feedback route.
    if not expectation_known or expected_value is None:
        route = "requirements"
        route_reason = "expectation_unknown"
    elif not categories:
        route = "none"
        route_reason = "no_issue_detected"
    elif set(categories) == {"env_diff"}:
        route = "environment_check"
        route_reason = "environment_diff_only"
    elif set(categories) == {"missing"}:
        route = "observation"
        route_reason = "missing_observation_only"
    else:
        route = "design_and_regression"
        route_reason = "counterexample_or_side_effect_detected"

    # Carry over all unexecuted repro tests from previous iterations.
    resolved_ids = set(link.get("resolved_repro_ids", []))
    pending: list[dict] = []
    seen_pending_ids: set[str] = set()
    for prev in previous_pending or []:
        prev_copy = copy.deepcopy(prev)
        pid = prev_copy.get("repro_id")
        if pid and pid in resolved_ids:
            continue
        if prev_copy.get("status") != "executed":
            prev_copy["carry_over_count"] = int(prev_copy.get("carry_over_count", 0)) + 1
            pending.append(prev_copy)
            if pid:
                seen_pending_ids.add(pid)

    # Register the current repro test if it is not yet executed.
    if repro_id and not repro_executed and repro_id not in seen_pending_ids:
        pending.append(
            {
                "repro_id": repro_id,
                "repro_test": repro_test,
                "prediction_id": reconciliation.get("prediction_id"),
                "requirement_ids": req_ids,
                "design_ref": design_ref,
                "categories": categories,
                "status": "pending",
                "carry_over_count": 0,
            }
        )
        seen_pending_ids.add(repro_id)

    return {
        "prediction_id": reconciliation.get("prediction_id"),
        "prediction_digest": reconciliation.get("prediction_digest"),
        "categories": categories,
        "route": route,
        "route_reason": route_reason,
        "requirement_ids": req_ids,
        "design_ref": design_ref,
        "repro_test": repro_test,
        "repro_id": repro_id,
        "repro_executed": repro_executed,
        "expectation_known": expectation_known,
        "expected": copy.deepcopy(expected_value),
        "pending_repro_tests": pending,
        "authorize_handoff": False,
        "authorize_merge": False,
    }


def _validate_samples(samples: list[dict], *, split_name: str, require_calibrated: bool) -> list[dict]:
    if not isinstance(samples, list) or not samples:
        raise ValueError(f"{split_name} must be a non-empty list of sample dicts")
    seen_ids: set[str] = set()
    validated: list[dict] = []
    for idx, sample in enumerate(samples):
        if not isinstance(sample, dict):
            raise ValueError(f"{split_name}[{idx}] must be a dict")
        sample_id = sample.get("sample_id")
        if not isinstance(sample_id, str) or not sample_id.strip():
            raise ValueError(f"{split_name}[{idx}].sample_id must be a non-empty string")
        if sample_id in seen_ids:
            raise ValueError(f"duplicate sample_id {sample_id!r} inside {split_name}")
        seen_ids.add(sample_id)

        if not isinstance(sample.get("actual_label"), bool):
            raise ValueError(f"{split_name}[{sample_id!r}].actual_label must be a bool")
        if require_calibrated:
            if not isinstance(sample.get("fixed_pred"), bool):
                raise ValueError(f"{split_name}[{sample_id!r}].fixed_pred must be a bool")
            if not isinstance(sample.get("calibrated_pred"), bool):
                raise ValueError(f"{split_name}[{sample_id!r}].calibrated_pred must be a bool")
            for cost_key in ("fixed_cost", "calibrated_cost"):
                cost = sample.get(cost_key)
                if not _is_finite_number(cost) or cost < 0:
                    raise ValueError(
                        f"{split_name}[{sample_id!r}].{cost_key} must be a non-negative finite number"
                    )
        validated.append(copy.deepcopy(sample))
    return validated


def _compute_four_metrics(samples: list[dict], *, pred_key: str, cost_key: str) -> dict:
    tp = fp = tn = fn = 0
    total_cost = 0.0
    for sample in samples:
        actual = sample["actual_label"]
        pred = sample[pred_key]
        total_cost += float(sample[cost_key])
        if actual and pred:
            tp += 1
        elif (not actual) and pred:
            fp += 1
        elif (not actual) and (not pred):
            tn += 1
        else:
            fn += 1

    total = tp + fp + tn + fn
    negatives = fp + tn
    positives = fn + tp
    return {
        "n": total,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "accuracy": (tp + tn) / total if total else None,
        "false_approval_rate": fp / negatives if negatives else None,
        "opportunity_loss_rate": fn / positives if positives else None,
        "measurement_cost": total_cost,
        "mean_measurement_cost": total_cost / total if total else None,
    }


def evaluate_calibration_holdout(
    calibration_samples: list[dict],
    holdout_samples: list[dict],
    *,
    fixed_version: str = "fixed-v1",
    calibrated_version: str = "calibrated-v2",
    thresholds: dict | None = None,
) -> dict:
    """Compare fixed vs calibrated models on a strictly disjoint holdout period.

    Rejects any sample ID overlap between calibration and holdout sets to
    prevent data leakage. Reports four metrics for each model:
    ``accuracy``, ``false_approval_rate``, ``opportunity_loss_rate``, and
    ``measurement_cost``. Recommends ``rollback`` if any metric degrades
    beyond its tolerance threshold.
    """
    cal_valid = _validate_samples(calibration_samples, split_name="calibration_samples", require_calibrated=False)
    hold_valid = _validate_samples(holdout_samples, split_name="holdout_samples", require_calibrated=True)

    cal_ids = {s["sample_id"] for s in cal_valid}
    hold_ids = {s["sample_id"] for s in hold_valid}
    overlap = sorted(cal_ids & hold_ids)
    if overlap:
        raise ValueError(
            f"data leakage detected: holdout samples overlap with calibration samples: {', '.join(overlap)}"
        )

    fixed_metrics = _compute_four_metrics(hold_valid, pred_key="fixed_pred", cost_key="fixed_cost")
    calibrated_metrics = _compute_four_metrics(hold_valid, pred_key="calibrated_pred", cost_key="calibrated_cost")

    opts = thresholds or {}
    max_acc_drop = float(opts.get("max_accuracy_drop", 0.0))
    max_far_inc = float(opts.get("max_false_approval_increase", 0.0))
    max_olr_inc = float(opts.get("max_opportunity_loss_increase", 0.0))
    max_cost_inc = float(opts.get("max_cost_increase", 0.0))

    degraded: list[str] = []
    improved: list[str] = []

    def _compare(name: str, fixed_val: float | None, cal_val: float | None, *, higher_is_better: bool, tol: float) -> None:
        if fixed_val is None or cal_val is None:
            return
        if higher_is_better:
            if cal_val < fixed_val - tol:
                degraded.append(name)
            elif cal_val > fixed_val:
                improved.append(name)
        else:
            if cal_val > fixed_val + tol:
                degraded.append(name)
            elif cal_val < fixed_val:
                improved.append(name)

    _compare("accuracy", fixed_metrics["accuracy"], calibrated_metrics["accuracy"], higher_is_better=True, tol=max_acc_drop)
    _compare(
        "false_approval_rate",
        fixed_metrics["false_approval_rate"],
        calibrated_metrics["false_approval_rate"],
        higher_is_better=False,
        tol=max_far_inc,
    )
    _compare(
        "opportunity_loss_rate",
        fixed_metrics["opportunity_loss_rate"],
        calibrated_metrics["opportunity_loss_rate"],
        higher_is_better=False,
        tol=max_olr_inc,
    )
    _compare(
        "measurement_cost",
        fixed_metrics["measurement_cost"],
        calibrated_metrics["measurement_cost"],
        higher_is_better=False,
        tol=max_cost_inc,
    )

    if degraded:
        decision = "rollback"
        recommended_version = fixed_version
        reason = f"degraded_metrics: {', '.join(degraded)}"
    elif improved:
        decision = "adopt_calibrated"
        recommended_version = calibrated_version
        reason = f"improved_metrics: {', '.join(improved)}"
    else:
        decision = "keep_fixed"
        recommended_version = fixed_version
        reason = "no_change"

    return {
        "fixed_version": fixed_version,
        "calibrated_version": calibrated_version,
        "calibration_count": len(cal_valid),
        "holdout_count": len(hold_valid),
        "overlap_count": 0,
        "fixed_metrics": fixed_metrics,
        "calibrated_metrics": calibrated_metrics,
        "degraded_metrics": degraded,
        "improved_metrics": improved,
        "decision": decision,
        "recommended_model_version": recommended_version,
        "decision_reason": reason,
        "authorize_handoff": False,
        "authorize_merge": False,
    }


def snapshot_model(version: str, params: dict, *, metadata: dict | None = None) -> dict:
    """Create a tamper-evident immutable snapshot of a model version for safe rollback."""
    if not isinstance(version, str) or not version.strip():
        raise ValueError("version must be a non-empty string")
    if not isinstance(params, dict):
        raise ValueError("params must be a dict")
    body = {
        "version": version.strip(),
        "params": copy.deepcopy(params),
        "metadata": copy.deepcopy(metadata or {}),
    }
    return {**body, "digest": _sha256(body)}


def rollback_model(active_state: dict, previous_snapshot: dict, *, reason: str) -> dict:
    """Safely restore a verified previous fixed-model snapshot after degradation."""
    if not isinstance(previous_snapshot, dict) or "digest" not in previous_snapshot:
        raise ValueError("previous_snapshot must be a dict containing 'digest'")
    body = {k: v for k, v in previous_snapshot.items() if k != "digest"}
    if _sha256(body) != previous_snapshot["digest"]:
        raise ValueError("tampered snapshot: digest mismatch")

    restored_params = copy.deepcopy(body["params"])
    restored = {
        "version": body["version"],
        "params": restored_params,
        "metadata": copy.deepcopy(body["metadata"]),
        "digest": previous_snapshot["digest"],
        "rolled_back_from": active_state.get("version") if isinstance(active_state, dict) else None,
        "rolled_back_to": body["version"],
        "rollback_reason": reason,
        "restored_exact_match": (restored_params == body["params"]),
    }
    return restored
