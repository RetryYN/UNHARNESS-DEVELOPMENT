"""Split diagnostic-model evidence into F-032..035 / AT-41..44 checks.

Legacy provenance (F-017 / AT-22) is preserved as history and never treated as
passing evidence for current acceptance criteria. Relabelling a legacy record
without rerunning under current conditions always stays on hold.

Each evaluated record distinguishes two statuses:
- synthetic_scope_status: whether the synthetic 6-second queue model outputs
  and cryptographic execution binding passed independent value-level checks.
- acceptance_status (and status): overall AT-41..44 acceptance status, which
  stays 'hold' whenever any AT action remains unexecuted.
"""
import copy
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
FEATURES_DIR = REPO_ROOT / "docs" / "design" / "features"

CODE_FILES = (
    "experiments/diagnostic_models/flow_diagnosis.py",
    "experiments/diagnostic_models/diagnosis.py",
    "modules/design_cycle/flow.py",
    "experiments/diagnostic_models/evidence.py",
)

LEGACY_PROVENANCE = {
    "legacy_f": "F-017",
    "legacy_at": "AT-22",
    "note": "Original synthetic queue experiment provenance; not passing evidence for F-032..035.",
}

LEGACY_IDS = {"F-017", "AT-22", "UH-17"}

UNEXECUTED_AT_ACTIONS = {
    "F-032": [
        "AT-41: concurrent event ordering disclosure vs non-disclosure",
        "AT-41: capacity boundary before/at/after and missing supply conditions",
        "AT-41: pre-query vs post-query timestamped arrival records",
    ],
    "F-033": [
        "AT-42: upstream outage masking downstream and isolated recovery comparison",
        "AT-42: late-arriving legacy version record handling",
        "AT-42: similar public specification comparison",
    ],
    "F-034": [
        "AT-43: single-change-only candidate set comparison",
        "AT-43: missing section record comparison",
        "AT-43: start-time-only shift with fixed order and processing time",
    ],
    "F-035": [
        "AT-44: parent/child termination records with single-condition mutant",
        "AT-44: late arrival, path failure, and recovery replay",
        "AT-44: before/after fix comparison under identical inputs",
    ],
}

_REQUIRED_COMMON_INPUT_KEYS = (
    "demand_mb_per_second",
    "buffer_mb_per_queue",
    "timeline_columns",
    "data_kind",
)
_REQUIRED_EXTRA_INPUT_KEYS = {
    "F-032": (),
    "F-033": ("cases",),
    "F-034": ("plans",),
    "F-035": ("oracle",),
}

_EXPECTED_HEALTHY_TIMELINE = [
    [2, 2, 0, 0],
    [4, 4, 0, 0],
    [6, 6, 0, 0],
    [8, 8, 0, 0],
    [8, 8, 0, 0],
    [8, 8, 0, 0],
]
_EXPECTED_LOSS_TIMELINE = [
    [2, 1, 0, 1],
    [4, 2, 0, 2],
    [6, 3, 1, 2],
    [8, 4, 2, 2],
    [8, 5, 2, 1],
    [8, 6, 2, 0],
]
_EXPECTED_PREDICTIONS = {
    "healthy": {
        "timeline_mb": _EXPECTED_HEALTHY_TIMELINE,
        "sender_drop_mb": 0,
        "receiver_drop_mb": 0,
        "link_trial_drop_mb": 0,
    },
    "link": {
        "timeline_mb": _EXPECTED_LOSS_TIMELINE,
        "sender_drop_mb": 2,
        "receiver_drop_mb": 0,
        "link_trial_drop_mb": 0,
    },
    "receiver": {
        "timeline_mb": _EXPECTED_LOSS_TIMELINE,
        "sender_drop_mb": 0,
        "receiver_drop_mb": 2,
        "link_trial_drop_mb": 2,
    },
    "both": {
        "timeline_mb": _EXPECTED_LOSS_TIMELINE,
        "sender_drop_mb": 2,
        "receiver_drop_mb": 0,
        "link_trial_drop_mb": 2,
    },
}

_EXPECTED_DIAGNOSES = {
    "control": {
        "status": "candidate",
        "candidates": ["healthy"],
        "next": None,
    },
    "aggregate": {
        "status": "hold:ambiguous",
        "candidates": ["link", "receiver", "both"],
        "next": "sender_drop_mb",
    },
    "sender_loss": {
        "status": "hold:ambiguous",
        "candidates": ["link", "both"],
        "next": "link_trial_drop_mb",
    },
    "receiver_loss": {
        "status": "candidate",
        "candidates": ["receiver"],
        "next": None,
    },
}

_EXPECTED_COVERAGE = {
    "status": "represented",
    "distinguished": ["receiver_drop_mb", "sender_drop_mb"],
    "collapsed": [],
    "unobserved": [],
}

_REQUIRED_PLAN_NAMES = ("none", "link", "receiver", "both", "rollback")
_REQUIRED_PLAN_NUMBERS = (
    "delivered_mb",
    "dropped_mb",
    "pending_mb",
    "peak_mb",
    "sender_peak_mb",
    "receiver_peak_mb",
    "sender_drop_mb",
    "receiver_drop_mb",
)
_REQUIRED_CONDITIONS = ("healthy", "link", "receiver", "both")

_EXPECTED_DERIVED_IDS = {
    "normal": (
        "normal-control-healthy",
        "normal-receiver-loss-isolated",
    ),
    "counter": (
        "counter-aggregate-ambiguous",
        "counter-shifted-loss-not-improved",
        "counter-unmodeled-double-drop",
        "counter-reordered-timeline-rejected",
    ),
}

_BASE_EXPECTED_SPECS = {
    "F-032": {
        "uh": "UH-32",
        "f": "F-032",
        "at": "AT-41",
        "evidence_kind": "prediction",
        "title": "条件付き予測と容量試算",
    },
    "F-033": {
        "uh": "UH-33",
        "f": "F-033",
        "at": "AT-42",
        "evidence_kind": "diagnosis",
        "title": "障害照会と原因診断",
    },
    "F-034": {
        "uh": "UH-34",
        "f": "F-034",
        "at": "AT-43",
        "evidence_kind": "comparison",
        "title": "改善案と副作用の比較",
    },
    "F-035": {
        "uh": "UH-35",
        "f": "F-035",
        "at": "AT-44",
        "evidence_kind": "derived_test",
        "title": "試験導出と検出力の検証",
    },
}


def _load_expected_specs():
    specs = copy.deepcopy(_BASE_EXPECTED_SPECS)
    for fid, spec in specs.items():
        path = FEATURES_DIR / f"{fid}.json"
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8"))
            cases = data.get("cases") or []
            case = cases[0] if cases and isinstance(cases[0], dict) else {}
            spec["action"] = case.get("action")
            spec["expect"] = case.get("expect")
        else:
            spec["action"] = None
            spec["expect"] = None
    return specs


EXPECTED_SPECS = _load_expected_specs()


def _import_flow_modules():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    from diagnosis import diagnose
    from flow_diagnosis import report

    return diagnose, report


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _canonical_json(value):
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def _sha256_json(value):
    try:
        return _sha256_bytes(_canonical_json(value).encode("utf-8"))
    except (TypeError, ValueError):
        return None


def _compute_code_hashes(repo_root=None):
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    hashes = {}
    for rel in CODE_FILES:
        path = root / rel
        if not path.is_file():
            fallback = REPO_ROOT / rel
            if root != REPO_ROOT and fallback.is_file():
                path = fallback
            else:
                return None
        hashes[rel] = _sha256_bytes(path.read_bytes())
    return hashes


def _compute_spec_hash(fid, repo_root=None):
    if not isinstance(fid, str) or fid not in EXPECTED_SPECS:
        return None
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    path = root / "docs" / "design" / "features" / f"{fid}.json"
    if not path.is_file():
        return None
    return _sha256_bytes(path.read_bytes())


def _get_git_head(repo_root=None):
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    if not (root / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    head = proc.stdout.strip()
    if len(head) == 40 and all(ch in "0123456789abcdef" for ch in head):
        return head
    return None


def _code_bundle_version(code_hashes):
    digest = _sha256_json(code_hashes)
    if not digest:
        return None
    return f"code-{digest[:12]}"


def _resolve_version(repo_root=None, code_hashes=None, requested_version=None):
    if requested_version is not None:
        return requested_version, "explicit"
    git_head = _get_git_head(repo_root)
    if git_head is not None:
        return git_head, "git_head"
    if code_hashes is None:
        code_hashes = _compute_code_hashes(repo_root)
    return _code_bundle_version(code_hashes), "code_sha256"


def _allowed_versions(repo_root=None, code_hashes=None):
    allowed = set()
    git_head = _get_git_head(repo_root)
    if git_head is not None:
        allowed.add(git_head)
    if code_hashes is None:
        code_hashes = _compute_code_hashes(repo_root)
    bundle = _code_bundle_version(code_hashes)
    if bundle is not None:
        allowed.add(bundle)
    return allowed


def _build_execution_binding(
    *,
    target,
    evidence_kind,
    version,
    provenance,
    input_data,
    observation,
    code_hashes,
    spec_sha256,
):
    input_sha256 = _sha256_json(input_data)
    observation_sha256 = _sha256_json(observation)
    payload = {
        "target": target,
        "evidence_kind": evidence_kind,
        "version": version,
        "provenance": provenance,
        "code_sha256": code_hashes,
        "spec_sha256": spec_sha256,
        "input_sha256": input_sha256,
        "observation_sha256": observation_sha256,
    }
    return {
        "code_sha256": dict(code_hashes) if isinstance(code_hashes, dict) else code_hashes,
        "spec_sha256": spec_sha256,
        "input_sha256": input_sha256,
        "observation_sha256": observation_sha256,
        "binding_digest": _sha256_json(payload),
    }


def _nonempty_dict(value):
    return isinstance(value, dict) and bool(value)


def _nonempty_str(value):
    return isinstance(value, str) and bool(value.strip())


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _num_eq(actual, expected):
    return _is_number(actual) and _is_number(expected) and abs(float(actual) - float(expected)) == 0.0


def _append_unique(items, value):
    if value not in items:
        items.append(value)


def load_feature_specs(repo_root=None):
    """Load F-032..035 definitions directly from docs/design/features/."""
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    features_dir = root / "docs" / "design" / "features"
    specs = {}
    for fid, expected in EXPECTED_SPECS.items():
        path = features_dir / f"{fid}.json"
        if not path.is_file():
            specs[fid] = None
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        cases = data.get("cases") or []
        case = cases[0] if cases and isinstance(cases[0], dict) else {}
        specs[fid] = {
            "uh": data.get("source"),
            "f": data.get("id"),
            "at": case.get("id"),
            "evidence_kind": expected["evidence_kind"],
            "title": data.get("title"),
            "action": case.get("action"),
            "expect": case.get("expect"),
            "source_file": str(path.relative_to(root)).replace("\\", "/"),
            "spec_sha256": _sha256_bytes(path.read_bytes()),
        }
    return specs


def verify_spec_alignment(specs=None, repo_root=None):
    """Compare loaded feature definitions against EXPECTED_SPECS."""
    loaded = specs if specs is not None else load_feature_specs(repo_root)
    mismatches = []
    for fid, expected in EXPECTED_SPECS.items():
        actual = loaded.get(fid)
        if not isinstance(actual, dict):
            mismatches.append(f"missing spec {fid}")
            continue
        for key in ("uh", "f", "at", "title", "action", "expect"):
            if actual.get(key) != expected[key]:
                mismatches.append(
                    f"{fid}.{key}: expected {expected[key]!r}, got {actual.get(key)!r}"
                )
    return {
        "aligned": not mismatches,
        "mismatches": mismatches,
        "specs": loaded,
    }


def _normalize_target(target):
    if not isinstance(target, dict):
        return {}, False
    normalized = {
        "uh": target.get("uh"),
        "f": target.get("f"),
        "at": target.get("at"),
    }
    valid = all(isinstance(v, str) and bool(v.strip()) for v in normalized.values())
    return normalized, valid


def _check_input_requirements(fid, input_data, reasons):
    if not _nonempty_dict(input_data):
        _append_unique(reasons, "missing_input")
        return
    required = _REQUIRED_COMMON_INPUT_KEYS + _REQUIRED_EXTRA_INPUT_KEYS.get(fid, ())
    for key in required:
        val = input_data.get(key)
        if val is None or val == "" or val == [] or val == {}:
            _append_unique(reasons, "incomplete_input")
            return


def _check_f032_observation(obs, reasons):
    if not _nonempty_str(obs.get("data_kind")):
        _append_unique(reasons, "missing_data_kind")
    if obs.get("baseline_fixed_before_observation") is not True:
        _append_unique(reasons, "baseline_not_fixed_before_observation")

    predictions = obs.get("predictions")
    if not _nonempty_dict(predictions):
        _append_unique(reasons, "missing_predictions")
        return

    if not set(_EXPECTED_PREDICTIONS.keys()).issubset(predictions.keys()):
        _append_unique(reasons, "incomplete_predictions")
        return

    for cond, expected in _EXPECTED_PREDICTIONS.items():
        entry = predictions.get(cond)
        if not isinstance(entry, dict):
            _append_unique(reasons, "prediction_value_mismatch")
            return
        timeline = entry.get("timeline_mb")
        expected_tl = expected["timeline_mb"]
        if not isinstance(timeline, list) or len(timeline) != len(expected_tl):
            _append_unique(reasons, "invalid_prediction_timeline")
            return
        for row, exp_row in zip(timeline, expected_tl):
            if not isinstance(row, list) or len(row) != 4 or not all(_is_number(x) and x >= 0 for x in row):
                _append_unique(reasons, "invalid_prediction_timeline")
                return
            total, delivered, dropped, pending = row
            if not _num_eq(total, delivered + dropped + pending):
                _append_unique(reasons, "invalid_prediction_timeline")
                return
            if not all(_num_eq(a, b) for a, b in zip(row, exp_row)):
                _append_unique(reasons, "prediction_value_mismatch")
                return
        for field in ("sender_drop_mb", "receiver_drop_mb", "link_trial_drop_mb"):
            if not _num_eq(entry.get(field), expected[field]):
                _append_unique(reasons, "prediction_value_mismatch")
                return


def _check_f033_observation(obs, reasons):
    diagnoses = obs.get("diagnoses")
    if not _nonempty_dict(diagnoses):
        _append_unique(reasons, "missing_diagnoses")
    elif not set(_EXPECTED_DIAGNOSES.keys()).issubset(diagnoses.keys()):
        _append_unique(reasons, "incomplete_diagnoses")
    else:
        for case, exp in _EXPECTED_DIAGNOSES.items():
            entry = diagnoses.get(case)
            if not isinstance(entry, dict):
                _append_unique(reasons, "diagnosis_value_mismatch")
                break
            if (
                entry.get("status") != exp["status"]
                or entry.get("candidates") != exp["candidates"]
                or entry.get("next") != exp["next"]
            ):
                _append_unique(reasons, "diagnosis_value_mismatch")
                break

    coverage = obs.get("section_coverage")
    if not _nonempty_dict(coverage):
        _append_unique(reasons, "missing_section_coverage")
    elif any(coverage.get(k) != v for k, v in _EXPECTED_COVERAGE.items()):
        _append_unique(reasons, "section_coverage_mismatch")

    if obs.get("ambiguity_preserved") is not True:
        _append_unique(reasons, "ambiguity_not_preserved")


def _check_f034_observation(obs, reasons):
    if obs.get("shifted_loss_not_counted_as_gain") is not True:
        _append_unique(reasons, "shifted_loss_counted_as_gain")

    changes = obs.get("changes")
    if not _nonempty_dict(changes):
        _append_unique(reasons, "missing_changes")
        return

    if not set(_REQUIRED_CONDITIONS).issubset(changes.keys()):
        _append_unique(reasons, "incomplete_comparison_plans")
        return

    for cond in _REQUIRED_CONDITIONS:
        plans = changes.get(cond)
        if not isinstance(plans, dict) or not set(_REQUIRED_PLAN_NAMES).issubset(plans.keys()):
            _append_unique(reasons, "incomplete_comparison_plans")
            return
        for plan_name in _REQUIRED_PLAN_NAMES:
            plan = plans.get(plan_name)
            if not isinstance(plan, dict) or not plan:
                _append_unique(reasons, "incomplete_comparison_plans")
                return
            for field in _REQUIRED_PLAN_NUMBERS:
                val = plan.get(field)
                if not _is_number(val) or val < 0:
                    _append_unique(reasons, "invalid_comparison_values")
                    return
            if not _num_eq(plan["delivered_mb"] + plan["dropped_mb"] + plan["pending_mb"], 8):
                _append_unique(reasons, "comparison_conservation_violation")
                return
            if not _num_eq(plan["sender_drop_mb"] + plan["receiver_drop_mb"], plan["dropped_mb"]):
                _append_unique(reasons, "comparison_conservation_violation")
                return
            if plan["peak_mb"] > 2 or plan["sender_peak_mb"] > 2 or plan["receiver_peak_mb"] > 2:
                _append_unique(reasons, "comparison_peak_out_of_range")
                return
        if plans["rollback"] != plans["none"]:
            _append_unique(reasons, "rollback_mismatch")
            return

    both = changes["both"]
    if not (
        _num_eq(both["none"]["dropped_mb"], 2)
        and _num_eq(both["none"]["sender_drop_mb"], 2)
        and _num_eq(both["none"]["receiver_drop_mb"], 0)
        and _num_eq(both["none"]["delivered_mb"], 6)
        and _num_eq(both["none"]["pending_mb"], 0)
    ):
        _append_unique(reasons, "comparison_value_mismatch")
        return
    if not (
        _num_eq(both["link"]["sender_drop_mb"], 0)
        and _num_eq(both["link"]["receiver_drop_mb"], 2)
        and _num_eq(both["link"]["dropped_mb"], 2)
        and _num_eq(both["link"]["sender_peak_mb"], 0)
        and _num_eq(both["link"]["receiver_peak_mb"], 2)
        and _num_eq(both["link"]["delivered_mb"], 6)
        and _num_eq(both["link"]["pending_mb"], 0)
    ):
        _append_unique(reasons, "shifted_loss_counted_as_gain")
        return
    if not (
        _num_eq(both["receiver"]["sender_drop_mb"], 2)
        and _num_eq(both["receiver"]["receiver_drop_mb"], 0)
        and _num_eq(both["receiver"]["dropped_mb"], 2)
    ):
        _append_unique(reasons, "comparison_value_mismatch")
        return
    if not (
        _num_eq(both["both"]["dropped_mb"], 0)
        and _num_eq(both["both"]["sender_drop_mb"], 0)
        and _num_eq(both["both"]["receiver_drop_mb"], 0)
        and _num_eq(both["both"]["delivered_mb"], 8)
        and _num_eq(both["both"]["pending_mb"], 0)
        and _num_eq(both["both"]["peak_mb"], 0)
    ):
        _append_unique(reasons, "comparison_value_mismatch")
        return
    if not (
        _num_eq(changes["healthy"]["none"]["dropped_mb"], 0)
        and _num_eq(changes["healthy"]["none"]["delivered_mb"], 8)
        and _num_eq(changes["link"]["none"]["sender_drop_mb"], 2)
        and _num_eq(changes["link"]["none"]["receiver_drop_mb"], 0)
        and _num_eq(changes["link"]["link"]["dropped_mb"], 0)
        and _num_eq(changes["receiver"]["none"]["sender_drop_mb"], 0)
        and _num_eq(changes["receiver"]["none"]["receiver_drop_mb"], 2)
        and _num_eq(changes["receiver"]["receiver"]["dropped_mb"], 0)
    ):
        _append_unique(reasons, "comparison_value_mismatch")
        return


def _verify_derived_case_oracle(case):
    """Independent hand-derived oracle check for each F-035 derived test case."""
    cid = case.get("id")
    inp = case.get("input")
    exp = case.get("expected")
    act = case.get("actual")
    if not isinstance(inp, dict) or not isinstance(exp, dict) or not isinstance(act, dict):
        return False
    if cid == "normal-control-healthy":
        return (
            inp.get("timeline_mb") == _EXPECTED_HEALTHY_TIMELINE
            and _num_eq(inp.get("sender_drop_mb"), 0)
            and _num_eq(inp.get("receiver_drop_mb"), 0)
            and act.get("candidates") == ["healthy"]
            and act == exp
        )
    if cid == "normal-receiver-loss-isolated":
        return (
            inp.get("timeline_mb") == _EXPECTED_LOSS_TIMELINE
            and _num_eq(inp.get("sender_drop_mb"), 0)
            and _num_eq(inp.get("receiver_drop_mb"), 2)
            and act.get("candidates") == ["receiver"]
            and act == exp
        )
    if cid == "counter-aggregate-ambiguous":
        return (
            inp.get("timeline_mb") == _EXPECTED_LOSS_TIMELINE
            and inp.get("sender_drop_mb") is None
            and inp.get("receiver_drop_mb") is None
            and act.get("status") == "hold:ambiguous"
            and act == exp
        )
    if cid == "counter-shifted-loss-not-improved":
        return (
            _num_eq(inp.get("sender_drop_mb"), 0)
            and _num_eq(inp.get("receiver_drop_mb"), 2)
            and _num_eq(inp.get("dropped_mb"), 2)
            and act.get("improved") is False
            and act == exp
        )
    if cid == "counter-unmodeled-double-drop":
        return (
            _num_eq(inp.get("sender_drop_mb"), 2)
            and _num_eq(inp.get("receiver_drop_mb"), 2)
            and act.get("status") == "hold:unmodeled"
            and act == exp
        )
    if cid == "counter-reordered-timeline-rejected":
        swapped = [_EXPECTED_LOSS_TIMELINE[1], _EXPECTED_LOSS_TIMELINE[0], *_EXPECTED_LOSS_TIMELINE[2:]]
        return (
            inp.get("timeline_mb") == swapped
            and act.get("candidates") == []
            and act == exp
        )
    return False


def _check_derived_case_list(cases, expected_ids, missing_reason, fail_reason, reasons):
    if not isinstance(cases, list) or not cases:
        _append_unique(reasons, missing_reason)
        return
    seen_ids = set()
    for case in cases:
        if not isinstance(case, dict):
            _append_unique(reasons, fail_reason)
            return
        for key in ("id", "input", "expected", "actual", "passed"):
            if key not in case:
                _append_unique(reasons, fail_reason)
                return
        if not _nonempty_str(case["id"]) or not _nonempty_dict(case["input"]):
            _append_unique(reasons, fail_reason)
            return
        if case["passed"] is not True or case["actual"] != case["expected"]:
            _append_unique(reasons, fail_reason)
            return
        if not _verify_derived_case_oracle(case):
            _append_unique(reasons, fail_reason)
            return
        seen_ids.add(case["id"])
    if not set(expected_ids).issubset(seen_ids):
        _append_unique(reasons, missing_reason)


def _check_f035_observation(obs, reasons):
    normals = obs.get("normal_cases")
    counters = obs.get("counterexamples")
    _check_derived_case_list(
        normals,
        _EXPECTED_DERIVED_IDS["normal"],
        "missing_normal_cases",
        "failed_normal_case",
        reasons,
    )
    _check_derived_case_list(
        counters,
        _EXPECTED_DERIVED_IDS["counter"],
        "missing_counterexamples",
        "failed_counterexample",
        reasons,
    )
    if obs.get("all_passed") is not True:
        _append_unique(reasons, "all_passed_not_true")
    if obs.get("independent_oracle") is not True:
        _append_unique(reasons, "oracle_not_independent")
    if obs.get("model_agreement_only") is not False:
        _append_unique(reasons, "model_agreement_only")


def _check_kind_requirements(fid, obs, reasons):
    if not _nonempty_dict(obs):
        return
    if fid == "F-032":
        _check_f032_observation(obs, reasons)
    elif fid == "F-033":
        _check_f033_observation(obs, reasons)
    elif fid == "F-034":
        _check_f034_observation(obs, reasons)
    elif fid == "F-035":
        _check_f035_observation(obs, reasons)


def _check_execution_binding(
    *,
    binding,
    target,
    evidence_kind,
    version,
    provenance,
    input_data,
    observation,
    fid,
    repo_root,
    reasons,
):
    if not isinstance(binding, dict):
        _append_unique(reasons, "missing_execution_binding")
        return
    required = {
        "code_sha256",
        "spec_sha256",
        "input_sha256",
        "observation_sha256",
        "binding_digest",
    }
    if not required.issubset(binding.keys()):
        _append_unique(reasons, "missing_execution_binding")
        return

    actual_code = _compute_code_hashes(repo_root)
    if actual_code is None or binding.get("code_sha256") != actual_code:
        _append_unique(reasons, "code_binding_mismatch")

    actual_spec = _compute_spec_hash(fid, repo_root)
    if actual_spec is None or binding.get("spec_sha256") != actual_spec:
        _append_unique(reasons, "spec_binding_mismatch")

    actual_input = _sha256_json(input_data)
    if actual_input is None or binding.get("input_sha256") != actual_input:
        _append_unique(reasons, "input_binding_mismatch")

    actual_obs = _sha256_json(observation)
    if actual_obs is None or binding.get("observation_sha256") != actual_obs:
        _append_unique(reasons, "observation_binding_mismatch")

    expected_digest = _sha256_json(
        {
            "target": target,
            "evidence_kind": evidence_kind,
            "version": version,
            "provenance": provenance,
            "code_sha256": actual_code,
            "spec_sha256": actual_spec,
            "input_sha256": actual_input,
            "observation_sha256": actual_obs,
        }
    )
    if expected_digest is None or binding.get("binding_digest") != expected_digest:
        _append_unique(reasons, "binding_digest_mismatch")


def evaluate_evidence(record, *, spec_map=None, repo_root=None):
    """Evaluate a single evidence record strictly. Any gap produces status='hold'."""
    specs = spec_map if spec_map is not None else EXPECTED_SPECS
    synthetic_reasons = []

    if not isinstance(record, dict):
        return {
            "target": {},
            "status": "hold",
            "synthetic_scope_status": "hold",
            "acceptance_status": "hold",
            "reasons": ["invalid_record"],
            "unexecuted_at_actions": [],
            "version": None,
            "version_source": None,
            "input": None,
            "observation": None,
            "unverified": ["entire record invalid"],
            "provenance": {},
            "evidence_kind": None,
            "executed": False,
            "rerun": False,
            "execution_binding": None,
        }

    target, target_valid = _normalize_target(record.get("target"))
    version = record.get("version")
    version_source = record.get("version_source")
    input_data = record.get("input")
    observation = record.get("observation")
    raw_unverified = record.get("unverified")
    raw_provenance = record.get("provenance")
    evidence_kind = record.get("evidence_kind")
    executed = record.get("executed") is True
    rerun = record.get("rerun") is True
    execution_binding = record.get("execution_binding")

    unverified = list(raw_unverified) if isinstance(raw_unverified, list) else []
    provenance = dict(raw_provenance) if isinstance(raw_provenance, dict) else {}

    fid = target.get("f") if isinstance(target.get("f"), str) else None
    if not target_valid:
        _append_unique(synthetic_reasons, "invalid_target")
    elif any(v in LEGACY_IDS for v in target.values()):
        _append_unique(synthetic_reasons, "legacy_id_only")
    elif fid not in specs:
        _append_unique(synthetic_reasons, "spec_mismatch")
    else:
        spec = specs[fid]
        if target.get("uh") != spec.get("uh") or target.get("at") != spec.get("at"):
            _append_unique(synthetic_reasons, "spec_mismatch")

    if provenance.get("relabelled") is not False and (
        "relabelled" in provenance or "legacy_converted" in provenance
    ):
        _append_unique(synthetic_reasons, "relabelled_legacy_evidence")
    elif provenance.get("legacy_converted") is not False and (
        "relabelled" in provenance or "legacy_converted" in provenance
    ):
        _append_unique(synthetic_reasons, "relabelled_legacy_evidence")

    if not isinstance(raw_unverified, list) or not raw_unverified or not all(
        _nonempty_str(item) for item in raw_unverified
    ):
        _append_unique(synthetic_reasons, "missing_unverified")

    if (
        not isinstance(raw_provenance, dict)
        or not _nonempty_str(raw_provenance.get("legacy_f"))
        or not _nonempty_str(raw_provenance.get("legacy_at"))
    ):
        _append_unique(synthetic_reasons, "missing_provenance")

    if not executed:
        _append_unique(synthetic_reasons, "not_executed")
    if not rerun:
        _append_unique(synthetic_reasons, "not_rerun_under_current_criteria")
    if not _nonempty_str(version):
        _append_unique(synthetic_reasons, "missing_version")
    else:
        allowed_versions = _allowed_versions(repo_root)
        if not allowed_versions or version not in allowed_versions:
            _append_unique(synthetic_reasons, "version_mismatch")

    if not _nonempty_dict(input_data):
        _append_unique(synthetic_reasons, "missing_input")
    elif fid in specs:
        _check_input_requirements(fid, input_data, synthetic_reasons)

    if not _nonempty_dict(observation):
        _append_unique(synthetic_reasons, "missing_observation")

    if fid in specs and "spec_mismatch" not in synthetic_reasons and "legacy_id_only" not in synthetic_reasons and "invalid_target" not in synthetic_reasons:
        expected_kind = specs[fid]["evidence_kind"]
        if evidence_kind != expected_kind:
            if evidence_kind == "prediction":
                _append_unique(synthetic_reasons, "prediction_only")
            else:
                _append_unique(synthetic_reasons, "wrong_evidence_kind")
        else:
            _check_kind_requirements(fid, observation, synthetic_reasons)

    _check_execution_binding(
        binding=execution_binding,
        target=target,
        evidence_kind=evidence_kind,
        version=version,
        provenance=provenance,
        input_data=input_data,
        observation=observation,
        fid=fid,
        repo_root=repo_root,
        reasons=synthetic_reasons,
    )

    unexecuted_actions = list(UNEXECUTED_AT_ACTIONS.get(fid, ()))
    all_reasons = list(synthetic_reasons)
    if unexecuted_actions:
        _append_unique(all_reasons, "unexecuted_at_actions")

    synthetic_status = "pass" if not synthetic_reasons else "hold"
    acceptance_status = "pass" if not all_reasons else "hold"

    return {
        "target": target,
        "status": acceptance_status,
        "synthetic_scope_status": synthetic_status,
        "acceptance_status": acceptance_status,
        "reasons": all_reasons,
        "unexecuted_at_actions": unexecuted_actions,
        "version": version,
        "version_source": version_source,
        "input": input_data,
        "observation": observation,
        "unverified": unverified,
        "provenance": provenance,
        "evidence_kind": evidence_kind,
        "executed": executed,
        "rerun": rerun,
        "execution_binding": execution_binding,
    }


def relabel_legacy_record(legacy_record, new_target):
    """Preserve legacy provenance while marking a relabelled record as non-rerun."""
    old_target, _ = _normalize_target(
        legacy_record.get("target") if isinstance(legacy_record, dict) else None
    )
    target, _ = _normalize_target(new_target)
    raw_prov = legacy_record.get("provenance") if isinstance(legacy_record, dict) else None
    provenance = dict(raw_prov) if isinstance(raw_prov, dict) else {}
    provenance.update(
        {
            "legacy_f": old_target.get("f") or provenance.get("legacy_f") or "F-017",
            "legacy_at": old_target.get("at") or provenance.get("legacy_at") or "AT-22",
            "relabelled": True,
            "legacy_converted": True,
        }
    )
    raw_unverified = legacy_record.get("unverified") if isinstance(legacy_record, dict) else None
    unverified = list(raw_unverified) if isinstance(raw_unverified, list) else []
    unverified.append("relabelled from legacy evidence without rerun")
    return {
        "target": target,
        "version": legacy_record.get("version") if isinstance(legacy_record, dict) else None,
        "input": legacy_record.get("input") if isinstance(legacy_record, dict) else None,
        "observation": legacy_record.get("observation") if isinstance(legacy_record, dict) else None,
        "unverified": unverified,
        "provenance": provenance,
        "evidence_kind": legacy_record.get("evidence_kind") if isinstance(legacy_record, dict) else None,
        "executed": False,
        "rerun": False,
    }


def _independent_derived_cases(run_data, diagnose):
    """Verify hand-derived normal cases and counterexamples against current outputs."""
    predictions = run_data["predictions"]
    changes = run_data["changes"]

    swapped_timeline = [
        _EXPECTED_LOSS_TIMELINE[1],
        _EXPECTED_LOSS_TIMELINE[0],
        *_EXPECTED_LOSS_TIMELINE[2:],
    ]

    ctrl_input = {
        "timeline_mb": _EXPECTED_HEALTHY_TIMELINE,
        "sender_drop_mb": 0,
        "receiver_drop_mb": 0,
    }
    ctrl_actual = {"candidates": diagnose(predictions, ctrl_input)["candidates"]}
    ctrl_expected = {"candidates": ["healthy"]}

    recv_input = {
        "timeline_mb": _EXPECTED_LOSS_TIMELINE,
        "sender_drop_mb": 0,
        "receiver_drop_mb": 2,
    }
    recv_actual = {"candidates": diagnose(predictions, recv_input)["candidates"]}
    recv_expected = {"candidates": ["receiver"]}

    normal_cases = [
        {
            "id": "normal-control-healthy",
            "input": ctrl_input,
            "expected": ctrl_expected,
            "actual": ctrl_actual,
            "passed": ctrl_actual == ctrl_expected,
        },
        {
            "id": "normal-receiver-loss-isolated",
            "input": recv_input,
            "expected": recv_expected,
            "actual": recv_actual,
            "passed": recv_actual == recv_expected,
        },
    ]

    agg_input = {
        "timeline_mb": _EXPECTED_LOSS_TIMELINE,
        "sender_drop_mb": None,
        "receiver_drop_mb": None,
    }
    agg_actual = {"status": diagnose(predictions, agg_input)["status"]}
    agg_expected = {"status": "hold:ambiguous"}

    moved = changes["both"]["link"]
    shift_input = {
        "sender_drop_mb": moved["sender_drop_mb"],
        "receiver_drop_mb": moved["receiver_drop_mb"],
        "dropped_mb": moved["dropped_mb"],
    }
    shift_actual = {
        "improved": not (
            moved["sender_drop_mb"] == 0
            and moved["receiver_drop_mb"] == 2
            and moved["dropped_mb"] == 2
        )
    }
    shift_expected = {"improved": False}

    double_input = {"sender_drop_mb": 2, "receiver_drop_mb": 2}
    double_actual = {"status": diagnose(predictions, double_input)["status"]}
    double_expected = {"status": "hold:unmodeled"}

    swap_input = {"timeline_mb": swapped_timeline}
    swap_actual = {"candidates": diagnose(predictions, swap_input)["candidates"]}
    swap_expected = {"candidates": []}

    counterexamples = [
        {
            "id": "counter-aggregate-ambiguous",
            "input": agg_input,
            "expected": agg_expected,
            "actual": agg_actual,
            "passed": agg_actual == agg_expected,
        },
        {
            "id": "counter-shifted-loss-not-improved",
            "input": shift_input,
            "expected": shift_expected,
            "actual": shift_actual,
            "passed": shift_actual == shift_expected,
        },
        {
            "id": "counter-unmodeled-double-drop",
            "input": double_input,
            "expected": double_expected,
            "actual": double_actual,
            "passed": double_actual == double_expected,
        },
        {
            "id": "counter-reordered-timeline-rejected",
            "input": swap_input,
            "expected": swap_expected,
            "actual": swap_actual,
            "passed": swap_actual == swap_expected,
        },
    ]
    return normal_cases, counterexamples


def _make_record(
    *,
    spec,
    fid,
    version,
    version_source,
    input_data,
    observation,
    unverified,
    provenance,
    evidence_kind,
    code_hashes,
    repo_root,
):
    target = {
        "uh": spec.get("uh") if isinstance(spec, dict) else None,
        "f": spec.get("f") if isinstance(spec, dict) else fid,
        "at": spec.get("at") if isinstance(spec, dict) else None,
    }
    spec_sha256 = spec.get("spec_sha256") if isinstance(spec, dict) else _compute_spec_hash(fid, repo_root)
    binding = _build_execution_binding(
        target=target,
        evidence_kind=evidence_kind,
        version=version,
        provenance=provenance,
        input_data=input_data,
        observation=observation,
        code_hashes=code_hashes,
        spec_sha256=spec_sha256,
    )
    return {
        "target": target,
        "version": version,
        "version_source": version_source,
        "input": input_data,
        "observation": observation,
        "unverified": unverified,
        "provenance": provenance,
        "evidence_kind": evidence_kind,
        "executed": True,
        "rerun": True,
        "execution_binding": binding,
    }


def build_current_evidence(version=None, *, repo_root=None):
    """Rerun the synthetic queue model and split evidence by F-032..035."""
    diagnose, report = _import_flow_modules()
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    alignment = verify_spec_alignment(repo_root=root)
    specs = alignment["specs"]
    code_hashes = _compute_code_hashes(root)
    resolved_version, version_source = _resolve_version(
        repo_root=root,
        code_hashes=code_hashes,
        requested_version=version,
    )
    run_data = report()

    base_input = {
        "demand_mb_per_second": run_data["demand_mb_per_second"],
        "buffer_mb_per_queue": run_data["buffer_mb_per_queue"],
        "timeline_columns": run_data["timeline_columns"],
        "data_kind": "synthetic",
    }
    common_provenance = dict(LEGACY_PROVENANCE, relabelled=False, legacy_converted=False)

    f032 = _make_record(
        spec=specs.get("F-032"),
        fid="F-032",
        version=resolved_version,
        version_source=version_source,
        input_data=dict(base_input),
        observation={
            "predictions": run_data["predictions"],
            "baseline_fixed_before_observation": True,
            "data_kind": "synthetic",
        },
        unverified=[
            "real device capacity and latency",
            "concurrent event ordering ambiguity (AT-41)",
            "live demand distribution outside synthetic 6s trace",
        ],
        provenance=dict(common_provenance),
        evidence_kind="prediction",
        code_hashes=code_hashes,
        repo_root=root,
    )

    stages = run_data["diagnoses"]
    f033 = _make_record(
        spec=specs.get("F-033"),
        fid="F-033",
        version=resolved_version,
        version_source=version_source,
        input_data={**base_input, "cases": sorted(stages.keys())},
        observation={
            "diagnoses": stages,
            "section_coverage": run_data["section_coverage"],
            "ambiguity_preserved": (
                stages["aggregate"]["status"] == "hold:ambiguous"
                and len(stages["aggregate"]["candidates"]) == 3
                and stages["sender_loss"]["status"] == "hold:ambiguous"
                and stages["sender_loss"]["next"] == "link_trial_drop_mb"
            ),
        },
        unverified=[
            "real incident logs and external OSS trace correlation",
            "upstream outage masking downstream causes (AT-42)",
        ],
        provenance=dict(common_provenance),
        evidence_kind="diagnosis",
        code_hashes=code_hashes,
        repo_root=root,
    )

    moved = run_data["changes"]["both"]["link"]
    f034 = _make_record(
        spec=specs.get("F-034"),
        fid="F-034",
        version=resolved_version,
        version_source=version_source,
        input_data={**base_input, "plans": list(_REQUIRED_PLAN_NAMES)},
        observation={
            "changes": run_data["changes"],
            "shifted_loss_not_counted_as_gain": (
                moved["sender_drop_mb"] == 0
                and moved["receiver_drop_mb"] == 2
                and moved["dropped_mb"] == 2
                and run_data["changes"]["both"]["rollback"] == run_data["changes"]["both"]["none"]
            ),
        },
        unverified=[
            "isolated live recovery time vs empty-queue rollback replay",
            "concurrent merge/review wait separation (AT-43)",
        ],
        provenance=dict(common_provenance),
        evidence_kind="comparison",
        code_hashes=code_hashes,
        repo_root=root,
    )

    normal_cases, counterexamples = _independent_derived_cases(run_data, diagnose)
    f035 = _make_record(
        spec=specs.get("F-035"),
        fid="F-035",
        version=resolved_version,
        version_source=version_source,
        input_data={**base_input, "oracle": "hand_derived_independent_of_simulate"},
        observation={
            "normal_cases": normal_cases,
            "counterexamples": counterexamples,
            "all_passed": all(c["passed"] for c in normal_cases + counterexamples),
            "independent_oracle": True,
            "model_agreement_only": False,
        },
        unverified=[
            "independent blind observer execution on target runtime",
            "parent/child termination race counterexamples (AT-44 -> AT-33)",
        ],
        provenance=dict(common_provenance),
        evidence_kind="derived_test",
        code_hashes=code_hashes,
        repo_root=root,
    )

    records = {"F-032": f032, "F-033": f033, "F-034": f034, "F-035": f035}
    evaluated = {
        fid: evaluate_evidence(rec, spec_map=EXPECTED_SPECS, repo_root=root)
        for fid, rec in records.items()
    }
    if not alignment["aligned"]:
        for ev in evaluated.values():
            _append_unique(ev["reasons"], "spec_alignment_mismatch")
            ev["synthetic_scope_status"] = "hold"
            ev["acceptance_status"] = "hold"
            ev["status"] = "hold"

    return {
        "version": resolved_version,
        "version_source": version_source,
        "legacy_provenance": dict(LEGACY_PROVENANCE),
        "spec_alignment": alignment,
        "evidence": evaluated,
        "summary": {
            fid: {
                "status": ev["status"],
                "synthetic_scope_status": ev["synthetic_scope_status"],
                "acceptance_status": ev["acceptance_status"],
                "reasons": ev["reasons"],
            }
            for fid, ev in evaluated.items()
        },
    }


def split_report(version=None):
    """Return the split F-032..035 evidence report as a JSON-serializable dict."""
    return build_current_evidence(version=version)


if __name__ == "__main__":
    print(json.dumps(split_report(), indent=2, ensure_ascii=True, allow_nan=False))
