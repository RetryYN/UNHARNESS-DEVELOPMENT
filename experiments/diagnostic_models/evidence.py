"""Split diagnostic-model evidence into F-032..035 / AT-41..44 checks.

Legacy provenance (F-017 / AT-22) is preserved as history and never treated as
passing evidence for current acceptance criteria. Relabelling a legacy record
without rerunning under current conditions always stays on hold.
"""
import json
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parents[2]
FEATURES_DIR = REPO_ROOT / "docs" / "design" / "features"

LEGACY_PROVENANCE = {
    "legacy_f": "F-017",
    "legacy_at": "AT-22",
    "note": "Original synthetic queue experiment provenance; not passing evidence for F-032..035.",
}

EXPECTED_SPECS = {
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

LEGACY_IDS = {"F-017", "AT-22", "UH-17"}


def _import_flow_modules():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    from diagnosis import diagnose
    from flow_diagnosis import report

    return diagnose, report


def load_feature_specs(repo_root=None):
    """Load F-032..035 definitions directly from docs/design/features/."""
    root = Path(repo_root) if repo_root is not None else REPO_ROOT
    features_dir = root / "docs" / "design" / "features"
    specs = {}
    for fid, expected in EXPECTED_SPECS.items():
        path = features_dir / f"{fid}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        cases = data.get("cases") or []
        case_id = cases[0]["id"] if cases else None
        specs[fid] = {
            "uh": data.get("source"),
            "f": data.get("id"),
            "at": case_id,
            "evidence_kind": expected["evidence_kind"],
            "title": data.get("title"),
            "source_file": str(path.relative_to(root)).replace("\\", "/"),
        }
    return specs


def verify_spec_alignment(specs=None, repo_root=None):
    """Compare loaded feature definitions against EXPECTED_SPECS."""
    loaded = specs if specs is not None else load_feature_specs(repo_root)
    mismatches = []
    for fid, expected in EXPECTED_SPECS.items():
        actual = loaded.get(fid)
        if not actual:
            mismatches.append(f"missing spec {fid}")
            continue
        for key in ("uh", "f", "at", "title"):
            if actual.get(key) != expected[key]:
                mismatches.append(
                    f"{fid}.{key}: expected {expected[key]!r}, got {actual.get(key)!r}"
                )
    return {
        "aligned": not mismatches,
        "mismatches": mismatches,
        "specs": loaded,
    }


def _nonempty_dict(value):
    return isinstance(value, dict) and bool(value)


def _nonempty_str(value):
    return isinstance(value, str) and bool(value.strip())


def _normalize_target(target):
    if not isinstance(target, dict):
        return {}
    return {
        "uh": target.get("uh"),
        "f": target.get("f"),
        "at": target.get("at"),
    }


def _check_kind_requirements(fid, obs, reasons):
    if not _nonempty_dict(obs):
        return
    if fid == "F-032":
        if not _nonempty_dict(obs.get("predictions")):
            reasons.append("missing_predictions")
        if obs.get("baseline_fixed_before_observation") is not True:
            reasons.append("baseline_not_fixed_before_observation")
        if not _nonempty_str(obs.get("data_kind")):
            reasons.append("missing_data_kind")
    elif fid == "F-033":
        if not _nonempty_dict(obs.get("diagnoses")):
            reasons.append("missing_diagnoses")
        if not _nonempty_dict(obs.get("section_coverage")):
            reasons.append("missing_section_coverage")
        if obs.get("ambiguity_preserved") is not True:
            reasons.append("ambiguity_not_preserved")
    elif fid == "F-034":
        changes = obs.get("changes")
        required_plans = {"none", "link", "receiver", "both", "rollback"}
        if not _nonempty_dict(changes):
            reasons.append("missing_changes")
        else:
            missing_plans = sorted(
                name
                for name, plans in changes.items()
                if not isinstance(plans, dict) or not required_plans.issubset(plans.keys())
            )
            if missing_plans:
                reasons.append("incomplete_comparison_plans")
        if obs.get("shifted_loss_not_counted_as_gain") is not True:
            reasons.append("shifted_loss_counted_as_gain")
    elif fid == "F-035":
        normals = obs.get("normal_cases")
        counters = obs.get("counterexamples")
        if not isinstance(normals, list) or not normals:
            reasons.append("missing_normal_cases")
        elif not all(isinstance(c, dict) and c.get("passed") is True for c in normals):
            reasons.append("failed_normal_case")
        if not isinstance(counters, list) or not counters:
            reasons.append("missing_counterexamples")
        elif not all(isinstance(c, dict) and c.get("passed") is True for c in counters):
            reasons.append("failed_counterexample")
        if obs.get("independent_oracle") is not True:
            reasons.append("oracle_not_independent")
        if obs.get("model_agreement_only") is True:
            reasons.append("model_agreement_only")


def evaluate_evidence(record, *, spec_map=None):
    """Evaluate a single evidence record strictly. Any gap produces status='hold'."""
    specs = spec_map if spec_map is not None else EXPECTED_SPECS
    reasons = []
    if not isinstance(record, dict):
        return {
            "target": {},
            "status": "hold",
            "reasons": ["invalid_record"],
            "version": None,
            "input": None,
            "observation": None,
            "unverified": ["entire record invalid"],
            "provenance": {},
            "evidence_kind": None,
            "executed": False,
            "rerun": False,
        }

    target = _normalize_target(record.get("target"))
    version = record.get("version")
    input_data = record.get("input")
    observation = record.get("observation")
    unverified = list(record.get("unverified") or [])
    provenance = dict(record.get("provenance") or {})
    evidence_kind = record.get("evidence_kind")
    executed = record.get("executed") is True
    rerun = record.get("rerun") is True

    fid = target.get("f")
    if any(v in LEGACY_IDS for v in target.values() if v is not None):
        reasons.append("legacy_id_only")
    elif fid not in specs:
        reasons.append("spec_mismatch")
    else:
        spec = specs[fid]
        if (
            target.get("uh") != spec["uh"]
            or target.get("at") != spec["at"]
        ):
            reasons.append("spec_mismatch")

    if provenance.get("relabelled") is True or provenance.get("legacy_converted") is True:
        reasons.append("relabelled_legacy_evidence")

    if not executed:
        reasons.append("not_executed")
    if not rerun:
        reasons.append("not_rerun_under_current_criteria")
    if not _nonempty_str(version):
        reasons.append("missing_version")
    if not _nonempty_dict(input_data):
        reasons.append("missing_input")
    if not _nonempty_dict(observation):
        reasons.append("missing_observation")

    if fid in specs and "spec_mismatch" not in reasons and "legacy_id_only" not in reasons:
        expected_kind = specs[fid]["evidence_kind"]
        if evidence_kind != expected_kind:
            if evidence_kind == "prediction":
                reasons.append("prediction_only")
            else:
                reasons.append("wrong_evidence_kind")
        else:
            _check_kind_requirements(fid, observation, reasons)

    return {
        "target": target,
        "status": "pass" if not reasons else "hold",
        "reasons": reasons,
        "version": version,
        "input": input_data,
        "observation": observation,
        "unverified": unverified,
        "provenance": provenance,
        "evidence_kind": evidence_kind,
        "executed": executed,
        "rerun": rerun,
    }


def relabel_legacy_record(legacy_record, new_target):
    """Preserve legacy provenance while marking a relabelled record as non-rerun."""
    old_target = _normalize_target(legacy_record.get("target"))
    provenance = dict(legacy_record.get("provenance") or {})
    provenance.update(
        {
            "legacy_f": old_target.get("f") or provenance.get("legacy_f") or "F-017",
            "legacy_at": old_target.get("at") or provenance.get("legacy_at") or "AT-22",
            "relabelled": True,
            "legacy_converted": True,
        }
    )
    return {
        "target": _normalize_target(new_target),
        "version": legacy_record.get("version"),
        "input": legacy_record.get("input"),
        "observation": legacy_record.get("observation"),
        "unverified": list(legacy_record.get("unverified") or [])
        + ["relabelled from legacy evidence without rerun"],
        "provenance": provenance,
        "evidence_kind": legacy_record.get("evidence_kind"),
        "executed": False,
        "rerun": False,
    }


def _independent_derived_cases(run_data, diagnose):
    """Verify hand-derived normal cases and counterexamples against current outputs."""
    predictions = run_data["predictions"]
    changes = run_data["changes"]

    # Hand-derived expected counters independent of simulate().
    expected_control = [[n, n, 0, 0] for n in (2, 4, 6, 8, 8, 8)]
    expected_loss = [[2, 1, 0, 1], [4, 2, 0, 2], [6, 3, 1, 2], [8, 4, 2, 2], [8, 5, 2, 1], [8, 6, 2, 0]]
    swapped_timeline = [expected_loss[1], expected_loss[0], *expected_loss[2:]]

    normal_cases = [
        {
            "id": "normal-control-healthy",
            "passed": diagnose(predictions, {"timeline_mb": expected_control, "sender_drop_mb": 0, "receiver_drop_mb": 0})["candidates"] == ["healthy"],
        },
        {
            "id": "normal-receiver-loss-isolated",
            "passed": diagnose(predictions, {"timeline_mb": expected_loss, "sender_drop_mb": 0, "receiver_drop_mb": 2})["candidates"] == ["receiver"],
        },
    ]

    moved = changes["both"]["link"]
    counterexamples = [
        {
            "id": "counter-aggregate-ambiguous",
            "passed": diagnose(predictions, {"timeline_mb": expected_loss, "sender_drop_mb": None, "receiver_drop_mb": None})["status"] == "hold:ambiguous",
        },
        {
            "id": "counter-shifted-loss-not-improved",
            "passed": (
                moved["sender_drop_mb"] == 0
                and moved["receiver_drop_mb"] == 2
                and moved["dropped_mb"] == 2
            ),
        },
        {
            "id": "counter-unmodeled-double-drop",
            "passed": diagnose(predictions, {"sender_drop_mb": 2, "receiver_drop_mb": 2})["status"] == "hold:unmodeled",
        },
        {
            "id": "counter-reordered-timeline-rejected",
            "passed": diagnose(predictions, {"timeline_mb": swapped_timeline})["candidates"] == [],
        },
    ]
    return normal_cases, counterexamples


def build_current_evidence(version="synthetic-local", *, repo_root=None):
    """Rerun the synthetic queue model and split evidence by F-032..035."""
    diagnose, report = _import_flow_modules()
    alignment = verify_spec_alignment(repo_root=repo_root)
    specs = alignment["specs"]
    run_data = report()

    base_input = {
        "demand_mb_per_second": run_data["demand_mb_per_second"],
        "buffer_mb_per_queue": run_data["buffer_mb_per_queue"],
        "timeline_columns": run_data["timeline_columns"],
        "data_kind": "synthetic",
    }
    common_provenance = dict(LEGACY_PROVENANCE, relabelled=False, legacy_converted=False)

    f032 = {
        "target": {"uh": specs["F-032"]["uh"], "f": "F-032", "at": specs["F-032"]["at"]},
        "version": version,
        "input": base_input,
        "observation": {
            "predictions": run_data["predictions"],
            "baseline_fixed_before_observation": True,
            "data_kind": "synthetic",
        },
        "unverified": [
            "real device capacity and latency",
            "concurrent event ordering ambiguity (AT-41)",
            "live demand distribution outside synthetic 6s trace",
        ],
        "provenance": dict(common_provenance),
        "evidence_kind": "prediction",
        "executed": True,
        "rerun": True,
    }

    stages = run_data["diagnoses"]
    f033 = {
        "target": {"uh": specs["F-033"]["uh"], "f": "F-033", "at": specs["F-033"]["at"]},
        "version": version,
        "input": {**base_input, "cases": sorted(stages.keys())},
        "observation": {
            "diagnoses": stages,
            "section_coverage": run_data["section_coverage"],
            "ambiguity_preserved": (
                stages["aggregate"]["status"] == "hold:ambiguous"
                and len(stages["aggregate"]["candidates"]) == 3
                and stages["sender_loss"]["status"] == "hold:ambiguous"
                and stages["sender_loss"]["next"] == "link_trial_drop_mb"
            ),
        },
        "unverified": [
            "real incident logs and external OSS trace correlation",
            "upstream outage masking downstream causes (AT-42)",
        ],
        "provenance": dict(common_provenance),
        "evidence_kind": "diagnosis",
        "executed": True,
        "rerun": True,
    }

    moved = run_data["changes"]["both"]["link"]
    f034 = {
        "target": {"uh": specs["F-034"]["uh"], "f": "F-034", "at": specs["F-034"]["at"]},
        "version": version,
        "input": {**base_input, "plans": ["none", "link", "receiver", "both", "rollback"]},
        "observation": {
            "changes": run_data["changes"],
            "shifted_loss_not_counted_as_gain": (
                moved["sender_drop_mb"] == 0
                and moved["receiver_drop_mb"] == 2
                and moved["dropped_mb"] == 2
                and run_data["changes"]["both"]["rollback"] == run_data["changes"]["both"]["none"]
            ),
        },
        "unverified": [
            "isolated live recovery time vs empty-queue rollback replay",
            "concurrent merge/review wait separation (AT-43)",
        ],
        "provenance": dict(common_provenance),
        "evidence_kind": "comparison",
        "executed": True,
        "rerun": True,
    }

    normal_cases, counterexamples = _independent_derived_cases(run_data, diagnose)
    f035 = {
        "target": {"uh": specs["F-035"]["uh"], "f": "F-035", "at": specs["F-035"]["at"]},
        "version": version,
        "input": {**base_input, "oracle": "hand_derived_independent_of_simulate"},
        "observation": {
            "normal_cases": normal_cases,
            "counterexamples": counterexamples,
            "all_passed": all(c["passed"] for c in normal_cases + counterexamples),
            "independent_oracle": True,
            "model_agreement_only": False,
        },
        "unverified": [
            "independent blind observer execution on target runtime",
            "parent/child termination race counterexamples (AT-44 -> AT-33)",
        ],
        "provenance": dict(common_provenance),
        "evidence_kind": "derived_test",
        "executed": True,
        "rerun": True,
    }

    records = {"F-032": f032, "F-033": f033, "F-034": f034, "F-035": f035}
    evaluated = {fid: evaluate_evidence(rec, spec_map=EXPECTED_SPECS) for fid, rec in records.items()}
    return {
        "version": version,
        "legacy_provenance": dict(LEGACY_PROVENANCE),
        "spec_alignment": alignment,
        "evidence": evaluated,
        "summary": {
            fid: {"status": ev["status"], "reasons": ev["reasons"]}
            for fid, ev in evaluated.items()
        },
    }


def split_report(version="synthetic-local"):
    """Return the split F-032..035 evidence report as a JSON-serializable dict."""
    return build_current_evidence(version=version)


if __name__ == "__main__":
    print(json.dumps(split_report(), indent=2, ensure_ascii=False, allow_nan=False))
