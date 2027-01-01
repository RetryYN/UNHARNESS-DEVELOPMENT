"""Tests for strict rerun-based evidence verification across F-032..035 / AT-41..44."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import evidence as ev_mod
from evidence import (
    FEATURES_DIR,
    LEGACY_PROVENANCE,
    REPO_ROOT,
    REVIEWED_SPECS,
    UNEXECUTED_AT_ACTIONS,
    build_current_evidence,
    evaluate_evidence,
    load_feature_specs,
    relabel_legacy_record,
    split_report,
    verify_spec_alignment,
)

EVIDENCE_SCRIPT = str(Path(__file__).resolve().parent / "evidence.py")
FAKE_HEAD = "a" * 40


def _clean_version_state(requested_version=None):
    if requested_version is not None:
        return requested_version, "explicit", False
    return FAKE_HEAD, "git_head", False


def _clean_record(fid):
    with mock.patch.object(ev_mod, "_resolve_version_state", side_effect=_clean_version_state):
        return _strip_eval_fields(build_current_evidence()["evidence"][fid])


def _strip_eval_fields(evaluated):
    return {k: copy.deepcopy(evaluated[k]) for k in ev_mod._RECORD_KEYS}


def _iter_numeric_paths(obj, prefix=()):
    """Yield (path_tuple, owning_fids) for every non-bool int/float in report()."""
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        root = prefix[0]
        if root in ("demand_mb_per_second", "buffer_mb_per_queue"):
            owners = ("F-032", "F-033", "F-034", "F-035")
        elif root == "predictions":
            owners = ("F-032",)
        elif root == "diagnoses":
            owners = ("F-033",)
        elif root == "changes":
            owners = ("F-034",)
        else:
            owners = ("F-032", "F-033", "F-034", "F-035")
        yield prefix, owners
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            yield from _iter_numeric_paths(item, (*prefix, i))
    elif isinstance(obj, dict):
        for key, val in obj.items():
            yield from _iter_numeric_paths(val, (*prefix, key))


def _set_path(obj, path, value):
    cur = obj
    for key in path[:-1]:
        cur = cur[key]
    cur[path[-1]] = value


def _get_path(obj, path):
    cur = obj
    for key in path:
        cur = cur[key]
    return cur


class SpecAlignmentTests(unittest.TestCase):
    def test_reviewed_specs_match_docs(self):
        alignment = verify_spec_alignment()
        self.assertTrue(alignment["aligned"], alignment["mismatches"])
        self.assertEqual(alignment["mismatches"], [])
        for fid, reviewed in REVIEWED_SPECS.items():
            actual = alignment["specs"][fid]
            for key in ("uh", "f", "at", "title", "action_sha256", "expect_sha256"):
                self.assertEqual(actual[key], reviewed[key], f"{fid}.{key}")

    def test_spec_field_mutations_and_corrupt_json_hold_without_raising(self):
        mutations = [
            ("title", lambda d: d.__setitem__("title", "changed title")),
            ("id", lambda d: d.__setitem__("id", "F-099")),
            ("source", lambda d: d.__setitem__("source", "UH-99")),
            ("at", lambda d: d["cases"][0].__setitem__("id", "AT-99")),
            ("action", lambda d: d["cases"][0].__setitem__("action", "changed action")),
            ("expect", lambda d: d["cases"][0].__setitem__("expect", "changed expect")),
            ("cases_dict", lambda d: d.__setitem__("cases", {"id": "AT-41"})),
            ("corrupt_json", None),
        ]
        for label, mutate in mutations:
            with self.subTest(mutation=label), tempfile.TemporaryDirectory() as tmp:
                tmp_dir = Path(tmp)
                for fid in REVIEWED_SPECS:
                    src = FEATURES_DIR / f"{fid}.json"
                    (tmp_dir / f"{fid}.json").write_bytes(src.read_bytes())
                target = tmp_dir / "F-032.json"
                if mutate is None:
                    target.write_text("{broken json", encoding="utf-8")
                else:
                    data = json.loads(target.read_text(encoding="utf-8"))
                    mutate(data)
                    target.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                with mock.patch.object(ev_mod, "FEATURES_DIR", tmp_dir), mock.patch.object(
                    ev_mod, "_resolve_version_state", side_effect=_clean_version_state
                ):
                    loaded = load_feature_specs()
                    alignment = verify_spec_alignment(specs=loaded)
                    self.assertFalse(alignment["aligned"], label)
                    report = build_current_evidence()
                    for fid in REVIEWED_SPECS:
                        ev = report["evidence"][fid]
                        self.assertEqual(ev["synthetic_scope_status"], "hold", f"{label}/{fid}")
                        self.assertEqual(ev["acceptance_status"], "hold", f"{label}/{fid}")
                        self.assertIn("spec_alignment_mismatch", ev["reasons"], f"{label}/{fid}")

    def test_unexecuted_at_actions_cover_all_spec_action_items(self):
        required_phrases = {
            "F-032": ("順を示す場合と伏せる場合", "容量上限", "供給欠測", "負荷変化", "到着時刻", "照会前後"),
            "F-033": ("事例にない現象", "事例にだけある条件", "旧版の遅着", "上流の遮断", "隔離先での復旧", "公開仕様"),
            "F-034": ("全候補", "単独変更", "欠測", "着手時刻"),
            "F-035": ("親子", "遅着", "経路障害", "順の入替え", "修正後", "期待未定", "確定後"),
        }
        for fid, phrases in required_phrases.items():
            joined = "\n".join(UNEXECUTED_AT_ACTIONS[fid])
            for phrase in phrases:
                self.assertIn(phrase, joined, f"{fid} missing unexecuted phrase: {phrase}")


class VersionAndGitIsolationTests(unittest.TestCase):
    def test_uncommitted_change_holds_with_dirty_version(self):
        with mock.patch.object(ev_mod, "_git_show_head", return_value=b"different"):
            version, source, dirty = ev_mod._resolve_version_state()
            self.assertTrue(dirty)
            self.assertEqual(source, "working_tree_dirty")
            self.assertTrue(version.startswith("dirty-"))
            res = build_current_evidence()
            for fid in REVIEWED_SPECS:
                ev = res["evidence"][fid]
                self.assertEqual(ev["synthetic_scope_status"], "hold", fid)
                self.assertIn("uncommitted_changes", ev["reasons"], fid)

    def test_git_dir_env_pollution_is_ignored(self):
        real_proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
        )
        if real_proc.returncode != 0:
            self.skipTest("no git HEAD available")
        real_head = real_proc.stdout.strip()
        with tempfile.TemporaryDirectory() as empty_git:
            subprocess.run(["git", "init", "--bare", empty_git], capture_output=True, check=True, timeout=5)
            with mock.patch.dict(os.environ, {"GIT_DIR": empty_git, "GIT_WORK_TREE": empty_git}):
                proc = ev_mod._run_git_bytes("rev-parse", "HEAD")
                self.assertIsNotNone(proc)
                self.assertEqual(proc.returncode, 0)
                self.assertEqual(proc.stdout.decode("ascii").strip(), real_head)

    def test_fake_explicit_version_holds(self):
        with mock.patch.object(ev_mod, "_resolve_version_state", side_effect=_clean_version_state):
            for fake_version in ("legacy-v1", "0" * 40, "test-run-v1"):
                res = split_report(version=fake_version)
                for fid in REVIEWED_SPECS:
                    ev = res["evidence"][fid]
                    self.assertEqual(ev["synthetic_scope_status"], "hold", f"{fake_version}/{fid}")
                    self.assertIn("version_mismatch", ev["reasons"])
                    self.assertIn("version_source_mismatch", ev["reasons"])


class CurrentRerunEvidenceTests(unittest.TestCase):
    def test_clean_rerun_passes_synthetic_scope_and_holds_acceptance(self):
        with mock.patch.object(ev_mod, "_resolve_version_state", side_effect=_clean_version_state):
            result = split_report()
            self.assertEqual(set(result["evidence"].keys()), set(REVIEWED_SPECS.keys()))
            self.assertEqual(result["version"], FAKE_HEAD)
            self.assertEqual(result["version_source"], "git_head")
            for fid, reviewed in REVIEWED_SPECS.items():
                ev = result["evidence"][fid]
                self.assertEqual(ev["synthetic_scope_status"], "pass", f"{fid}: {ev['reasons']}")
                self.assertEqual(ev["acceptance_status"], "hold", fid)
                self.assertEqual(ev["status"], "hold", fid)
                self.assertEqual(ev["reasons"], ["unexecuted_at_actions"], fid)
                self.assertEqual(
                    ev["target"],
                    {"uh": reviewed["uh"], "f": reviewed["f"], "at": reviewed["at"]},
                )
                self.assertEqual(ev["evidence_kind"], reviewed["evidence_kind"])
                self.assertTrue(ev["unexecuted_at_actions"])
                self.assertEqual(ev["provenance"]["legacy_f"], "F-017")
                self.assertEqual(ev["provenance"]["legacy_at"], "AT-22")

            self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)

    def test_evaluate_accepts_canonical_json_roundtrip(self):
        with mock.patch.object(ev_mod, "_resolve_version_state", side_effect=_clean_version_state):
            for fid in REVIEWED_SPECS:
                rec = json.loads(json.dumps(_clean_record(fid), allow_nan=False))
                res = evaluate_evidence(rec)
                self.assertEqual(res["synthetic_scope_status"], "pass", f"{fid}: {res['reasons']}")
                self.assertEqual(res["acceptance_status"], "hold", fid)
                self.assertEqual(res["reasons"], ["unexecuted_at_actions"], fid)


class CounterexampleEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with mock.patch.object(ev_mod, "_resolve_version_state", side_effect=_clean_version_state):
            cls.base = {fid: _clean_record(fid) for fid in REVIEWED_SPECS}

    def test_all_437_single_number_report_perturbations_hold(self):
        import flow_diagnosis

        orig_report = flow_diagnosis.report
        baseline = orig_report()
        paths = list(_iter_numeric_paths(baseline))
        self.assertEqual(len(paths), 437, f"expected 437 numeric fields, got {len(paths)}")

        with mock.patch.object(ev_mod, "_resolve_version_state", side_effect=_clean_version_state):
            for path, owners in paths:
                tampered = copy.deepcopy(baseline)
                _set_path(tampered, path, _get_path(tampered, path) + 1)
                with mock.patch.object(flow_diagnosis, "report", return_value=tampered):
                    res = split_report()
                for fid in owners:
                    ev = res["evidence"][fid]
                    self.assertEqual(
                        ev["synthetic_scope_status"],
                        "hold",
                        f"perturbation at {path} did not hold {fid}",
                    )
                    self.assertEqual(ev["acceptance_status"], "hold", f"{path}/{fid}")

    def test_evaluate_external_record_holds_when_live_rerun_is_tampered(self):
        import flow_diagnosis

        baseline = flow_diagnosis.report()
        tampered_obs = copy.deepcopy(baseline)
        tampered_obs["predictions"]["healthy"]["sender_drop_mb"] = 1.0
        tampered_inp = copy.deepcopy(baseline)
        tampered_inp["buffer_mb_per_queue"] = 3
        with mock.patch.object(ev_mod, "_resolve_version_state", side_effect=_clean_version_state):
            with mock.patch.object(flow_diagnosis, "report", return_value=tampered_obs):
                res = evaluate_evidence(copy.deepcopy(self.base["F-032"]))
                self.assertEqual(res["synthetic_scope_status"], "hold")
                self.assertIn("observation_mismatch", res["reasons"])
            with mock.patch.object(flow_diagnosis, "report", return_value=tampered_inp):
                res = evaluate_evidence(copy.deepcopy(self.base["F-032"]))
                self.assertEqual(res["synthetic_scope_status"], "hold")
                self.assertIn("input_mismatch", res["reasons"])

    def test_single_field_counterexamples_report_specific_reasons(self):
        cases = [
            ("target_uh", lambda r: r["target"].__setitem__("uh", "UH-99"), "spec_mismatch"),
            ("target_legacy", lambda r: r["target"].__setitem__("f", "F-017"), "legacy_id_only"),
            ("version", lambda r: r.__setitem__("version", "0" * 40), "version_mismatch"),
            ("version_source", lambda r: r.__setitem__("version_source", "fake"), "version_source_mismatch"),
            ("input_data_kind", lambda r: r["input"].__setitem__("data_kind", "zzz"), "input_mismatch"),
            ("input_demand", lambda r: r["input"]["demand_mb_per_second"].__setitem__(0, 999), "input_mismatch"),
            ("observation", lambda r: r["observation"].clear(), "observation_mismatch"),
            ("unverified", lambda r: r["unverified"].pop(), "unverified_mismatch"),
            ("provenance", lambda r: r["provenance"].__setitem__("legacy_at", "x"), "provenance_mismatch"),
            ("relabelled_flag", lambda r: r["provenance"].__setitem__("relabelled", True), "relabelled_legacy_evidence"),
            ("evidence_kind", lambda r: r.__setitem__("evidence_kind", "comparison"), "evidence_kind_mismatch"),
            ("unexecuted", lambda r: r["unexecuted_at_actions"].pop(), "unexecuted_at_actions_mismatch"),
            ("missing_version", lambda r: r.pop("version"), "version_mismatch"),
            ("extra_field", lambda r: r.__setitem__("executed", True), "unexpected_fields"),
        ]
        with mock.patch.object(ev_mod, "_resolve_version_state", side_effect=_clean_version_state):
            for label, mutate, expected_reason in cases:
                with self.subTest(case=label):
                    rec = copy.deepcopy(self.base["F-032"])
                    mutate(rec)
                    res = evaluate_evidence(rec)
                    self.assertEqual(res["synthetic_scope_status"], "hold", label)
                    self.assertIn(expected_reason, res["reasons"], f"{label}: {res['reasons']}")

    def test_bool_substitution_and_missing_keys_hold(self):
        with mock.patch.object(ev_mod, "_resolve_version_state", side_effect=_clean_version_state):
            # F-035 bool substitution: 0 -> False, 1 -> True
            r35 = copy.deepcopy(self.base["F-035"])
            r35["observation"]["normal_cases"][0]["input"]["sender_drop_mb"] = False
            self.assertIn("observation_mismatch", evaluate_evidence(r35)["reasons"])

            r35_b = copy.deepcopy(self.base["F-035"])
            r35_b["observation"]["counterexamples"][0]["input"]["timeline_mb"][0][1] = True
            self.assertIn("observation_mismatch", evaluate_evidence(r35_b)["reasons"])

            # F-035 missing key inside input
            r35_c = copy.deepcopy(self.base["F-035"])
            del r35_c["observation"]["counterexamples"][0]["input"]["sender_drop_mb"]
            self.assertIn("observation_mismatch", evaluate_evidence(r35_c)["reasons"])

            # F-033 missing key inside diagnosis
            r33 = copy.deepcopy(self.base["F-033"])
            del r33["observation"]["diagnoses"]["control"]["next"]
            self.assertIn("observation_mismatch", evaluate_evidence(r33)["reasons"])

    def test_relabelled_legacy_and_prediction_only_hold(self):
        with mock.patch.object(ev_mod, "_resolve_version_state", side_effect=_clean_version_state):
            legacy = {
                "target": {"uh": "UH-17", "f": "F-017", "at": "AT-22"},
                "version": FAKE_HEAD,
                "version_source": "git_head",
                "input": copy.deepcopy(self.base["F-032"]["input"]),
                "observation": copy.deepcopy(self.base["F-032"]["observation"]),
                "unverified": ["legacy run"],
                "provenance": dict(LEGACY_PROVENANCE),
                "evidence_kind": "prediction",
                "unexecuted_at_actions": list(UNEXECUTED_AT_ACTIONS["F-032"]),
            }
            for fid, reviewed in REVIEWED_SPECS.items():
                relabelled = relabel_legacy_record(
                    legacy, {"uh": reviewed["uh"], "f": reviewed["f"], "at": reviewed["at"]}
                )
                res = evaluate_evidence(relabelled)
                self.assertEqual(res["synthetic_scope_status"], "hold", fid)
                self.assertIn("relabelled_legacy_evidence", res["reasons"])
                self.assertEqual(res["provenance"]["legacy_f"], "F-017")
                self.assertEqual(res["provenance"]["legacy_at"], "AT-22")

            for fid in ("F-033", "F-034", "F-035"):
                rec = copy.deepcopy(self.base[fid])
                rec["evidence_kind"] = "prediction"
                res = evaluate_evidence(rec)
                self.assertEqual(res["synthetic_scope_status"], "hold", fid)
                self.assertIn("prediction_only", res["reasons"])

    def test_huge_int_deep_nesting_and_broken_types_hold_without_raising(self):
        deep = "leaf"
        for _ in range(100000):
            deep = [deep]
        huge_rec = copy.deepcopy(self.base["F-032"])
        huge_rec["observation"]["predictions"]["healthy"]["timeline_mb"][0][0] = 10 ** 400
        deep_rec = copy.deepcopy(self.base["F-032"])
        deep_rec["input"]["nested"] = deep
        broken_records = [
            None,
            "not-a-dict",
            123,
            huge_rec,
            deep_rec,
            {**copy.deepcopy(self.base["F-032"]), "target": {"uh": [], "f": "F-032", "at": "AT-41"}},
            {**copy.deepcopy(self.base["F-032"]), "provenance": "x"},
            {**copy.deepcopy(self.base["F-032"]), "unverified": 1},
        ]
        with mock.patch.object(ev_mod, "_resolve_version_state", side_effect=_clean_version_state):
            for rec in broken_records:
                res = evaluate_evidence(rec)
                self.assertEqual(res["synthetic_scope_status"], "hold")
                self.assertEqual(res["acceptance_status"], "hold")
                self.assertTrue(res["reasons"])


class CliTests(unittest.TestCase):
    def test_cli_succeeds_under_cp1252_and_ascii(self):
        for enc in ("cp1252", "ascii"):
            env = dict(os.environ)
            env["PYTHONIOENCODING"] = enc
            proc = subprocess.run(
                [sys.executable, "-B", EVIDENCE_SCRIPT],
                capture_output=True,
                text=True,
                encoding=enc,
                env=env,
                cwd=str(REPO_ROOT),
                check=False,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, f"{enc}: {proc.stderr}")
            parsed = json.loads(proc.stdout)
            for fid in REVIEWED_SPECS:
                ev = parsed["evidence"][fid]
                self.assertEqual(ev["acceptance_status"], "hold")
                self.assertEqual(ev["status"], "hold")
                self.assertIn("unexecuted_at_actions", ev["reasons"])
                unexpected = [r for r in ev["reasons"] if r not in ("unexecuted_at_actions", "uncommitted_changes")]
                self.assertEqual(unexpected, [], f"{enc}/{fid}: {ev['reasons']}")


if __name__ == "__main__":
    unittest.main()
