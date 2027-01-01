"""Split diagnostic-model evidence into F-032..035 / AT-41..44 checks.

Legacy provenance (F-017 / AT-22) is preserved as history and never treated as
passing evidence for current acceptance criteria. External records are never
trusted standalone: every evaluation reruns flow_diagnosis.report() and checks
the entire record against the canonical rerun output and hand-computed
reference expectations using strict type-preserving equality.
"""
import hashlib
import json
import math
import os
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
SPEC_FILES = (
    "docs/design/features/F-032.json",
    "docs/design/features/F-033.json",
    "docs/design/features/F-034.json",
    "docs/design/features/F-035.json",
)
TRACKED_FILES = CODE_FILES + SPEC_FILES

LEGACY_IDS = {"F-017", "AT-22", "UH-17"}
LEGACY_PROVENANCE = {
    "legacy_f": "F-017",
    "legacy_at": "AT-22",
    "note": "Original synthetic queue experiment provenance; not passing evidence for F-032..035.",
}

REVIEWED_SPECS = {
    "F-032": {
        "uh": "UH-32",
        "f": "F-032",
        "at": "AT-41",
        "evidence_kind": "prediction",
        "title": "条件付き予測と容量試算",
        "action_sha256": "0418840ac46a0008262c7743f076be0502ae28bdd2475399017c35e8c3931581",
        "expect_sha256": "95ea8ec026cfb00e0d072e9198b8632ea0cae16edb4973dc494a81b60e2a9691",
    },
    "F-033": {
        "uh": "UH-33",
        "f": "F-033",
        "at": "AT-42",
        "evidence_kind": "diagnosis",
        "title": "障害照会と原因診断",
        "action_sha256": "513e24f3a0bf3820b740d7b77b0df15ef6b77d8fb00b849f8d32a33fb8aea7cb",
        "expect_sha256": "def51c7023ea085cf6854fb2a9163dd12807fd7af4c1142f688d8a6e1a17cdd0",
    },
    "F-034": {
        "uh": "UH-34",
        "f": "F-034",
        "at": "AT-43",
        "evidence_kind": "comparison",
        "title": "改善案と副作用の比較",
        "action_sha256": "bb7348faea270200da82115f740dbe3a32ba115eac9198d84897e88774ebc092",
        "expect_sha256": "3d44b576e6733fff70c52d3a3ffb7f0d4400821f98dcfc7949338c5e4436eea0",
    },
    "F-035": {
        "uh": "UH-35",
        "f": "F-035",
        "at": "AT-44",
        "evidence_kind": "derived_test",
        "title": "試験導出と検出力の検証",
        "action_sha256": "bb6a1210b1c5d1ea7da915d8e5424a74b3e54e516752a96636968d58c6afad82",
        "expect_sha256": "487fc6698439dae716262a187c1c44a02cf538ad93ddec0ff51abf893360f415",
    },
}

UNEXECUTED_AT_ACTIONS = {
    "F-032": [
        "AT-41: 同時刻の終了・再試行・予約撤回の順を示す場合と伏せる場合で現状、単独変更、組合せを比較",
        "AT-41: 容量上限の直前・一致・直後、供給欠測、負荷変化の条件",
        "AT-41: 実測の到着時刻の変更と照会前後の結果記録",
    ],
    "F-033": [
        "AT-42: 事例にない現象と事例にだけある条件",
        "AT-42: 旧版の遅着",
        "AT-42: 同一負荷で通信容量と受信処理能力を個別・同時に変更し区間別記録の有無を比較（実測条件）",
        "AT-42: 上流の遮断と隔離先での復旧の比較",
        "AT-42: 同じ現象に類似した公開仕様を加え他の候補が残るか確認",
    ],
    "F-034": [
        "AT-43: 廃棄ゼロ目標で全候補と単独変更のみの候補群の比較",
        "AT-43: 区間記録の欠測時の比較",
        "AT-43: 直前合流とPR作成・回答時刻を突合し順序と処理時間を固定して着手時刻だけを動かす比較",
    ],
    "F-035": [
        "AT-44: 基準版と判定条件を1つ変更した版で親子両方・片方の終了記録の再生",
        "AT-44: 遅着・経路障害・復旧を同じ順に再生",
        "AT-44: 代表例と導出例の順の入替えと修正後の同一入力再実行",
        "AT-44: 外部事例から抽出した操作を期待未定と確定後の2条件で渡す",
    ],
}

UNVERIFIED_SCOPE = {
    "F-032": [
        "real device capacity and latency",
        *UNEXECUTED_AT_ACTIONS["F-032"],
    ],
    "F-033": [
        "real incident logs and external OSS trace correlation",
        *UNEXECUTED_AT_ACTIONS["F-033"],
    ],
    "F-034": [
        "isolated live recovery time vs empty-queue rollback replay",
        *UNEXECUTED_AT_ACTIONS["F-034"],
    ],
    "F-035": [
        "independent blind observer execution on target runtime",
        *UNEXECUTED_AT_ACTIONS["F-035"],
    ],
}


def _plan(link, recv, sp, rp, sd, rd, deliv, drop, pend, peak, wait):
    return {
        "link_mb_s": link,
        "receiver_mb_s": recv,
        "sender_peak_mb": float(sp),
        "receiver_peak_mb": float(rp),
        "sender_drop_mb": float(sd),
        "receiver_drop_mb": float(rd),
        "delivered_mb": float(deliv),
        "dropped_mb": float(drop),
        "pending_mb": float(pend),
        "peak_mb": float(peak),
        "max_delivered_wait_s": wait,
    }


_HEALTHY_TL_INT = [[2, 2, 0, 0], [4, 4, 0, 0], [6, 6, 0, 0], [8, 8, 0, 0], [8, 8, 0, 0], [8, 8, 0, 0]]
_LOSS_TL_INT = [[2, 1, 0, 1], [4, 2, 0, 2], [6, 3, 1, 2], [8, 4, 2, 2], [8, 5, 2, 1], [8, 6, 2, 0]]
_HEALTHY_TL_FLT = [[float(v) for v in row] for row in _HEALTHY_TL_INT]
_LOSS_TL_FLT = [[float(v) for v in row] for row in _LOSS_TL_INT]

_P_HEALTHY = _plan(2, 2, 0, 0, 0, 0, 8, 0, 0, 0, 0)
_P_LINK = _plan(1, 2, 2, 0, 2, 0, 6, 2, 0, 2, 2)
_P_RECV = _plan(2, 1, 0, 2, 0, 2, 6, 2, 0, 2, 2)
_P_BOTH = _plan(1, 1, 2, 0, 2, 0, 6, 2, 0, 2, 2)

_EXPECTED_REPORT = {
    "section_coverage": {
        "status": "represented",
        "distinguished": ["receiver_drop_mb", "sender_drop_mb"],
        "collapsed": [],
        "unobserved": [],
    },
    "scope": "synthetic F-017/AT-22",
    "demand_mb_per_second": [2, 2, 2, 2, 0, 0],
    "buffer_mb_per_queue": 2,
    "timeline_columns": ["total", "delivered", "dropped", "pending"],
    "predictions": {
        "healthy": {"timeline_mb": _HEALTHY_TL_FLT, "sender_drop_mb": 0.0, "receiver_drop_mb": 0.0, "link_trial_drop_mb": 0.0},
        "link": {"timeline_mb": _LOSS_TL_FLT, "sender_drop_mb": 2.0, "receiver_drop_mb": 0.0, "link_trial_drop_mb": 0.0},
        "receiver": {"timeline_mb": _LOSS_TL_FLT, "sender_drop_mb": 0.0, "receiver_drop_mb": 2.0, "link_trial_drop_mb": 2.0},
        "both": {"timeline_mb": _LOSS_TL_FLT, "sender_drop_mb": 2.0, "receiver_drop_mb": 0.0, "link_trial_drop_mb": 2.0},
    },
    "diagnoses": {
        "control": {"observed": {"timeline_mb": _HEALTHY_TL_INT, "sender_drop_mb": 0, "receiver_drop_mb": 0, "link_trial_drop_mb": None}, "status": "candidate", "candidates": ["healthy"], "next": None},
        "aggregate": {"observed": {"timeline_mb": _LOSS_TL_INT, "sender_drop_mb": None, "receiver_drop_mb": None, "link_trial_drop_mb": None}, "status": "hold:ambiguous", "candidates": ["link", "receiver", "both"], "next": "sender_drop_mb"},
        "sender_loss": {"observed": {"timeline_mb": _LOSS_TL_INT, "sender_drop_mb": 2, "receiver_drop_mb": 0, "link_trial_drop_mb": None}, "status": "hold:ambiguous", "candidates": ["link", "both"], "next": "link_trial_drop_mb"},
        "receiver_loss": {"observed": {"timeline_mb": _LOSS_TL_INT, "sender_drop_mb": 0, "receiver_drop_mb": 2, "link_trial_drop_mb": None}, "status": "candidate", "candidates": ["receiver"], "next": None},
    },
    "changes": {
        "healthy": {"none": _P_HEALTHY, "link": _P_HEALTHY, "receiver": _P_HEALTHY, "both": _P_HEALTHY, "rollback": _P_HEALTHY},
        "link": {"none": _P_LINK, "link": _P_HEALTHY, "receiver": _P_LINK, "both": _P_HEALTHY, "rollback": _P_LINK},
        "receiver": {"none": _P_RECV, "link": _P_RECV, "receiver": _P_HEALTHY, "both": _P_HEALTHY, "rollback": _P_RECV},
        "both": {"none": _P_BOTH, "link": _P_RECV, "receiver": _P_LINK, "both": _P_HEALTHY, "rollback": _P_BOTH},
    },
}

_RECORD_KEYS = (
    "target",
    "version",
    "version_source",
    "input",
    "observation",
    "unverified",
    "provenance",
    "evidence_kind",
    "unexecuted_at_actions",
)


def _strict_equal(a, b, *, _depth=0, _max_depth=32):
    """Exact structural and type comparison (distinguishes bool/int/float)."""
    if _depth > _max_depth:
        return False
    try:
        if type(a) is not type(b):
            return False
        if isinstance(a, float):
            return math.isfinite(a) and math.isfinite(b) and a == b
        if isinstance(a, (int, str, bool)) or a is None:
            return a == b
        if isinstance(a, list):
            return len(a) == len(b) and all(
                _strict_equal(x, y, _depth=_depth + 1, _max_depth=_max_depth)
                for x, y in zip(a, b)
            )
        if isinstance(a, dict):
            return a.keys() == b.keys() and all(
                _strict_equal(a[k], b[k], _depth=_depth + 1, _max_depth=_max_depth)
                for k in a
            )
        return False
    except (RecursionError, OverflowError, TypeError, ValueError):
        return False


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_text(text):
    return _sha256_bytes(text.encode("utf-8"))


def _append_unique(items, value):
    if value not in items:
        items.append(value)


def _clean_git_env():
    return {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}


def _run_git_bytes(*args):
    try:
        return subprocess.run(
            ["git", "-C", str(REPO_ROOT), *args],
            capture_output=True,
            env=_clean_git_env(),
            check=False,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _read_tracked_bytes():
    data = {}
    for rel in TRACKED_FILES:
        try:
            data[rel] = (REPO_ROOT / rel).read_bytes()
        except OSError:
            data[rel] = None
    return data


def _git_show_head(rel):
    proc = _run_git_bytes("show", f"HEAD:{rel}")
    if proc is None or proc.returncode != 0:
        return None
    return proc.stdout


def _bundle_digest(file_bytes):
    h = hashlib.sha256()
    for rel in TRACKED_FILES:
        h.update(rel.encode("utf-8"))
        h.update(b"\0")
        content = file_bytes.get(rel)
        if content is None:
            h.update(b"<missing>")
        else:
            h.update(content)
        h.update(b"\0")
    return h.hexdigest()


def _resolve_version_state(requested_version=None):
    """Resolve version and detect uncommitted diffs against HEAD."""
    file_bytes = _read_tracked_bytes()
    digest = _bundle_digest(file_bytes)
    dirty = False
    head = None
    if (REPO_ROOT / ".git").exists():
        proc = _run_git_bytes("rev-parse", "HEAD")
        if proc is not None and proc.returncode == 0:
            candidate = proc.stdout.decode("ascii", errors="ignore").strip()
            if len(candidate) == 40 and all(ch in "0123456789abcdef" for ch in candidate):
                head = candidate
    if head is not None:
        for rel in TRACKED_FILES:
            actual = file_bytes.get(rel)
            committed = _git_show_head(rel)
            if actual is None or committed is None or actual != committed:
                dirty = True
                break
        if dirty:
            resolved, source = f"dirty-{digest[:12]}", "working_tree_dirty"
        else:
            resolved, source = head, "git_head"
    else:
        resolved, source = f"bundle-{digest[:12]}", "code_bundle"
    if requested_version is not None:
        return requested_version, "explicit", dirty
    return resolved, source, dirty


def load_feature_specs():
    """Load F-032..035 definitions from REPO_ROOT without crashing on corrupt files."""
    specs = {}
    for fid, reviewed in REVIEWED_SPECS.items():
        path = FEATURES_DIR / f"{fid}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise TypeError("feature definition root is not an object")
            cases = data.get("cases")
            if not isinstance(cases, list) or not cases or not isinstance(cases[0], dict):
                raise KeyError("missing cases[0] object")
            case = cases[0]
            action = case.get("action")
            expect = case.get("expect")
            if not isinstance(action, str) or not isinstance(expect, str):
                raise TypeError("action/expect must be strings")
            specs[fid] = {
                "uh": data.get("source"),
                "f": data.get("id"),
                "at": case.get("id"),
                "evidence_kind": reviewed["evidence_kind"],
                "title": data.get("title"),
                "action_sha256": _sha256_text(action),
                "expect_sha256": _sha256_text(expect),
                "source_file": f"docs/design/features/{fid}.json",
                "error": None,
            }
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError, AttributeError) as exc:
            specs[fid] = {"error": f"{type(exc).__name__}: {exc}"}
    return specs


def verify_spec_alignment(specs=None):
    """Compare loaded feature definitions against REVIEWED_SPECS hashes."""
    loaded = specs if specs is not None else load_feature_specs()
    mismatches = []
    for fid, reviewed in REVIEWED_SPECS.items():
        actual = loaded.get(fid)
        if not isinstance(actual, dict):
            mismatches.append(f"missing spec {fid}")
            continue
        if actual.get("error"):
            mismatches.append(f"{fid}: {actual['error']}")
            continue
        for key in ("uh", "f", "at", "title", "action_sha256", "expect_sha256"):
            if actual.get(key) != reviewed[key]:
                mismatches.append(f"{fid}.{key}: mismatch")
    return {"aligned": not mismatches, "mismatches": mismatches, "specs": loaded}


def _import_flow_modules():
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    from diagnosis import diagnose
    from flow_diagnosis import report

    return diagnose, report


def _derive_f035_observation(run_data, diagnose):
    """Compute F-035 derived normal cases and counterexamples from rerun outputs."""
    predictions = run_data["predictions"]
    changes = run_data["changes"]
    swapped = [_LOSS_TL_INT[1], _LOSS_TL_INT[0], *_LOSS_TL_INT[2:]]

    ctrl_in = {"timeline_mb": _HEALTHY_TL_INT, "sender_drop_mb": 0, "receiver_drop_mb": 0}
    ctrl_act = {"candidates": diagnose(predictions, ctrl_in)["candidates"]}
    ctrl_exp = {"candidates": ["healthy"]}

    recv_in = {"timeline_mb": _LOSS_TL_INT, "sender_drop_mb": 0, "receiver_drop_mb": 2}
    recv_act = {"candidates": diagnose(predictions, recv_in)["candidates"]}
    recv_exp = {"candidates": ["receiver"]}

    agg_in = {"timeline_mb": _LOSS_TL_INT, "sender_drop_mb": None, "receiver_drop_mb": None}
    agg_act = {"status": diagnose(predictions, agg_in)["status"]}
    agg_exp = {"status": "hold:ambiguous"}

    base_both = changes["both"]["none"]
    moved = changes["both"]["link"]
    shift_in = {
        "sender_drop_mb": moved["sender_drop_mb"],
        "receiver_drop_mb": moved["receiver_drop_mb"],
        "dropped_mb": moved["dropped_mb"],
    }
    shift_act = {"improved": moved["dropped_mb"] < base_both["dropped_mb"]}
    shift_exp = {"improved": False}

    dbl_in = {"sender_drop_mb": 2, "receiver_drop_mb": 2}
    dbl_act = {"status": diagnose(predictions, dbl_in)["status"]}
    dbl_exp = {"status": "hold:unmodeled"}

    swap_in = {"timeline_mb": swapped}
    swap_act = {"candidates": diagnose(predictions, swap_in)["candidates"]}
    swap_exp = {"candidates": []}

    def _case(cid, inp, exp, act):
        return {
            "id": cid,
            "input": inp,
            "expected": exp,
            "actual": act,
            "passed": _strict_equal(act, exp),
        }

    return {
        "normal_cases": [
            _case("normal-control-healthy", ctrl_in, ctrl_exp, ctrl_act),
            _case("normal-receiver-loss-isolated", recv_in, recv_exp, recv_act),
        ],
        "counterexamples": [
            _case("counter-aggregate-ambiguous", agg_in, agg_exp, agg_act),
            _case("counter-shifted-loss-not-improved", shift_in, shift_exp, shift_act),
            _case("counter-unmodeled-double-drop", dbl_in, dbl_exp, dbl_act),
            _case("counter-reordered-timeline-rejected", swap_in, swap_exp, swap_act),
        ],
    }


def _build_records(run_data, diagnose, version, version_source):
    base_input = {
        "demand_mb_per_second": run_data["demand_mb_per_second"],
        "buffer_mb_per_queue": run_data["buffer_mb_per_queue"],
        "timeline_columns": run_data["timeline_columns"],
        "data_kind": "synthetic",
    }
    provenance = dict(LEGACY_PROVENANCE, relabelled=False, legacy_converted=False)
    inputs = {
        "F-032": dict(base_input),
        "F-033": {**base_input, "cases": sorted(run_data["diagnoses"].keys())},
        "F-034": {**base_input, "plans": ["none", "link", "receiver", "both", "rollback"]},
        "F-035": {**base_input, "oracle": "hand_derived_independent_of_simulate"},
    }
    observations = {
        "F-032": {"predictions": run_data["predictions"], "data_kind": "synthetic"},
        "F-033": {"diagnoses": run_data["diagnoses"], "section_coverage": run_data["section_coverage"]},
        "F-034": {"changes": run_data["changes"]},
        "F-035": _derive_f035_observation(run_data, diagnose),
    }
    records = {}
    for fid, reviewed in REVIEWED_SPECS.items():
        records[fid] = {
            "target": {"uh": reviewed["uh"], "f": reviewed["f"], "at": reviewed["at"]},
            "version": version,
            "version_source": version_source,
            "input": inputs[fid],
            "observation": observations[fid],
            "unverified": list(UNVERIFIED_SCOPE[fid]),
            "provenance": dict(provenance),
            "evidence_kind": reviewed["evidence_kind"],
            "unexecuted_at_actions": list(UNEXECUTED_AT_ACTIONS[fid]),
        }
    return records


def _empty_hold(reason):
    return {
        "target": {},
        "status": "hold",
        "synthetic_scope_status": "hold",
        "acceptance_status": "hold",
        "reasons": [reason],
        "unexecuted_at_actions": [],
        "version": None,
        "version_source": None,
        "input": None,
        "observation": None,
        "unverified": ["entire record invalid"],
        "provenance": {},
        "evidence_kind": None,
    }


def _evaluate_against_canonical(record, fid, canonical, expected_canonical, *, alignment, dirty):
    synthetic_reasons = []
    target = record.get("target")
    if not isinstance(target, dict) or not all(isinstance(target.get(k), str) for k in ("uh", "f", "at")):
        _append_unique(synthetic_reasons, "invalid_target")
    elif any(target.get(k) in LEGACY_IDS for k in ("uh", "f", "at")):
        _append_unique(synthetic_reasons, "legacy_id_only")
    elif fid not in REVIEWED_SPECS or not _strict_equal(target, expected_canonical["target"]):
        _append_unique(synthetic_reasons, "spec_mismatch")

    prov = record.get("provenance")
    if isinstance(prov, dict) and (
        ("relabelled" in prov and prov.get("relabelled") is not False)
        or ("legacy_converted" in prov and prov.get("legacy_converted") is not False)
    ):
        _append_unique(synthetic_reasons, "relabelled_legacy_evidence")

    checks = (
        ("version", "version_mismatch"),
        ("version_source", "version_source_mismatch"),
        ("input", "input_mismatch"),
        ("observation", "observation_mismatch"),
        ("unverified", "unverified_mismatch"),
        ("provenance", "provenance_mismatch"),
        ("unexecuted_at_actions", "unexecuted_at_actions_mismatch"),
    )
    for field, reason in checks:
        if not _strict_equal(record.get(field), expected_canonical[field]):
            _append_unique(synthetic_reasons, reason)

    # Also ensure the live rerun itself agrees with the hand-computed expectation.
    if not _strict_equal(canonical["input"], expected_canonical["input"]):
        _append_unique(synthetic_reasons, "input_mismatch")
    if not _strict_equal(canonical["observation"], expected_canonical["observation"]):
        _append_unique(synthetic_reasons, "observation_mismatch")

    kind = record.get("evidence_kind")
    if not _strict_equal(kind, expected_canonical["evidence_kind"]):
        reason = "prediction_only" if kind == "prediction" and fid != "F-032" else "evidence_kind_mismatch"
        _append_unique(synthetic_reasons, reason)

    extra_keys = set(record.keys()) - set(_RECORD_KEYS)
    if extra_keys:
        _append_unique(synthetic_reasons, "unexpected_fields")

    if not alignment["aligned"]:
        _append_unique(synthetic_reasons, "spec_alignment_mismatch")
    if dirty:
        _append_unique(synthetic_reasons, "uncommitted_changes")

    unexecuted = list(UNEXECUTED_AT_ACTIONS.get(fid, ()))
    all_reasons = list(synthetic_reasons)
    if unexecuted:
        _append_unique(all_reasons, "unexecuted_at_actions")

    syn_status = "pass" if not synthetic_reasons else "hold"
    acc_status = "pass" if not all_reasons else "hold"
    return {
        "target": {k: target.get(k) for k in ("uh", "f", "at")} if isinstance(target, dict) else {},
        "status": acc_status,
        "synthetic_scope_status": syn_status,
        "acceptance_status": acc_status,
        "reasons": all_reasons,
        "unexecuted_at_actions": unexecuted,
        "version": record.get("version"),
        "version_source": record.get("version_source"),
        "input": record.get("input"),
        "observation": record.get("observation"),
        "unverified": record.get("unverified") if isinstance(record.get("unverified"), list) else [],
        "provenance": prov if isinstance(prov, dict) else {},
        "evidence_kind": kind,
    }


def evaluate_evidence(record):
    """Evaluate a record solely by strict comparison against a fresh rerun."""
    try:
        if not isinstance(record, dict):
            return _empty_hold("invalid_record")
        target = record.get("target")
        fid = target.get("f") if isinstance(target, dict) and isinstance(target.get("f"), str) else None
        diagnose, report = _import_flow_modules()
        alignment = verify_spec_alignment()
        version, version_source, dirty = _resolve_version_state()
        run_data = report()
        actual_records = _build_records(run_data, diagnose, version, version_source)
        expected_records = _build_records(_EXPECTED_REPORT, diagnose, version, version_source)
        if fid not in REVIEWED_SPECS:
            ref = expected_records["F-032"]
            return _evaluate_against_canonical(record, fid, ref, ref, alignment=alignment, dirty=dirty)
        return _evaluate_against_canonical(
            record,
            fid,
            actual_records[fid],
            expected_records[fid],
            alignment=alignment,
            dirty=dirty,
        )
    except (RecursionError, OverflowError, TypeError, ValueError):
        return _empty_hold("invalid_record")


def relabel_legacy_record(legacy_record, new_target):
    """Preserve legacy provenance while marking a relabelled record as non-rerun."""
    old_target = legacy_record.get("target") if isinstance(legacy_record, dict) else {}
    if not isinstance(old_target, dict):
        old_target = {}
    target = dict(new_target) if isinstance(new_target, dict) else {}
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
        "version_source": legacy_record.get("version_source") if isinstance(legacy_record, dict) else None,
        "input": legacy_record.get("input") if isinstance(legacy_record, dict) else None,
        "observation": legacy_record.get("observation") if isinstance(legacy_record, dict) else None,
        "unverified": unverified,
        "provenance": provenance,
        "evidence_kind": legacy_record.get("evidence_kind") if isinstance(legacy_record, dict) else None,
        "unexecuted_at_actions": legacy_record.get("unexecuted_at_actions") if isinstance(legacy_record, dict) else [],
    }


def build_current_evidence(version=None):
    """Rerun the synthetic queue model, verify against expectations, and split F-032..035."""
    diagnose, report = _import_flow_modules()
    alignment = verify_spec_alignment()
    resolved_version, version_source, dirty = _resolve_version_state(requested_version=version)
    run_data = report()
    actual_records = _build_records(run_data, diagnose, resolved_version, version_source)
    expected_records = _build_records(_EXPECTED_REPORT, diagnose, resolved_version, version_source)
    report_version, report_source = resolved_version, version_source
    if version is not None:
        head_ver, head_src, _ = _resolve_version_state()
        expected_records = _build_records(_EXPECTED_REPORT, diagnose, head_ver, head_src)

    evaluated = {
        fid: _evaluate_against_canonical(
            actual_records[fid],
            fid,
            actual_records[fid],
            expected_records[fid],
            alignment=alignment,
            dirty=dirty,
        )
        for fid in REVIEWED_SPECS
    }
    return {
        "version": report_version,
        "version_source": report_source,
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
