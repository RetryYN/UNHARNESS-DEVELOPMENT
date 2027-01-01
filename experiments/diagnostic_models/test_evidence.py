"""Tests for splitting diagnostic-model evidence across F-032..035 / AT-41..44."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from evidence import (
    CODE_FILES,
    EXPECTED_SPECS,
    FEATURES_DIR,
    LEGACY_PROVENANCE,
    REPO_ROOT,
    build_current_evidence,
    evaluate_evidence,
    load_feature_specs,
    relabel_legacy_record,
    split_report,
    verify_spec_alignment,
)

EVIDENCE_SCRIPT = str(Path(__file__).resolve().parent / "evidence.py")


def _copy_specs_to_tempdir(tmpdir):
    dst = Path(tmpdir) / "docs" / "design" / "features"
    dst.mkdir(parents=True, exist_ok=True)
    for fid in EXPECTED_SPECS:
        shutil.copy2(FEATURES_DIR / f"{fid}.json", dst / f"{fid}.json")
    return Path(tmpdir), dst


def _resign_binding(record, *, repo_root=None):
    """Recompute execution_binding hashes for a modified record in negative tests."""
    import evidence as ev_mod

    rec = copy.deepcopy(record)
    fid = rec["target"]["f"]
    code_hashes = ev_mod._compute_code_hashes(repo_root)
    spec_hash = ev_mod._compute_spec_hash(fid, repo_root)
    rec["execution_binding"] = ev_mod._build_execution_binding(
        target=rec["target"],
        evidence_kind=rec["evidence_kind"],
        version=rec["version"],
        provenance=rec.get("provenance", {}),
        input_data=rec["input"],
        observation=rec["observation"],
        code_hashes=code_hashes,
        spec_sha256=spec_hash,
    )
    return rec


class SpecAlignmentTests(unittest.TestCase):
    def test_feature_definitions_match_docs(self):
        alignment = verify_spec_alignment()
        self.assertTrue(alignment["aligned"], alignment["mismatches"])
        self.assertEqual(alignment["mismatches"], [])
        specs = alignment["specs"]
        for fid, expected in EXPECTED_SPECS.items():
            self.assertEqual(specs[fid]["uh"], expected["uh"])
            self.assertEqual(specs[fid]["f"], expected["f"])
            self.assertEqual(specs[fid]["at"], expected["at"])
            self.assertEqual(specs[fid]["title"], expected["title"])
            self.assertEqual(specs[fid]["action"], expected["action"])
            self.assertEqual(specs[fid]["expect"], expected["expect"])
            self.assertTrue(specs[fid]["source_file"].endswith(f"{fid}.json"))

    def test_spec_mismatch_is_detected_for_all_checked_fields(self):
        for field in ("uh", "f", "at", "title", "action", "expect"):
            broken = load_feature_specs()
            broken["F-032"][field] = "MISMATCH"
            alignment = verify_spec_alignment(specs=broken)
            self.assertFalse(alignment["aligned"], field)
            self.assertTrue(any(f"F-032.{field}" in msg for msg in alignment["mismatches"]), field)

    def test_temp_repo_spec_edits_hold_all_four_records(self):
        mutations = [
            ("title", lambda d: d.__setitem__("title", "changed title")),
            ("id", lambda d: d.__setitem__("id", "F-099")),
            ("source", lambda d: d.__setitem__("source", "UH-99")),
            ("at", lambda d: d["cases"][0].__setitem__("id", "AT-99")),
            ("action", lambda d: d["cases"][0].__setitem__("action", "changed action")),
            ("expect", lambda d: d["cases"][0].__setitem__("expect", "changed expect")),
        ]
        for label, mutate in mutations:
            with self.subTest(mutation=label), tempfile.TemporaryDirectory() as tmp:
                root, dst = _copy_specs_to_tempdir(tmp)
                path = dst / "F-032.json"
                data = json.loads(path.read_text(encoding="utf-8"))
                mutate(data)
                path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

                report = build_current_evidence(repo_root=root)
                self.assertFalse(report["spec_alignment"]["aligned"], label)
                for fid in EXPECTED_SPECS:
                    ev = report["evidence"][fid]
                    self.assertEqual(ev["synthetic_scope_status"], "hold", f"{label}/{fid}")
                    self.assertEqual(ev["acceptance_status"], "hold", f"{label}/{fid}")
                    self.assertEqual(ev["status"], "hold", f"{label}/{fid}")
                    self.assertIn("spec_alignment_mismatch", ev["reasons"], f"{label}/{fid}")


class CurrentRerunEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = split_report()

    def test_all_four_features_bind_execution_and_separate_synthetic_from_acceptance(self):
        self.assertEqual(set(self.result["evidence"].keys()), {"F-032", "F-033", "F-034", "F-035"})
        self.assertEqual(self.result["legacy_provenance"]["legacy_f"], "F-017")
        self.assertEqual(self.result["legacy_provenance"]["legacy_at"], "AT-22")
        self.assertIn(self.result["version_source"], ("git_head", "code_sha256"))
        self.assertTrue(self.result["version"])

        for fid, expected in EXPECTED_SPECS.items():
            ev = self.result["evidence"][fid]
            self.assertEqual(ev["synthetic_scope_status"], "pass", f"{fid}: {ev['reasons']}")
            self.assertEqual(ev["acceptance_status"], "hold", fid)
            self.assertEqual(ev["status"], "hold", fid)
            self.assertEqual(ev["reasons"], ["unexecuted_at_actions"], fid)
            self.assertTrue(ev["unexecuted_at_actions"], fid)
            self.assertEqual(
                ev["target"],
                {"uh": expected["uh"], "f": expected["f"], "at": expected["at"]},
            )
            self.assertEqual(ev["version"], self.result["version"])
            self.assertEqual(ev["version_source"], self.result["version_source"])
            self.assertTrue(ev["input"])
            self.assertTrue(ev["observation"])
            self.assertTrue(ev["unverified"], f"{fid} must record unverified scope")
            self.assertEqual(ev["provenance"]["legacy_f"], "F-017")
            self.assertEqual(ev["provenance"]["legacy_at"], "AT-22")
            self.assertEqual(ev["evidence_kind"], expected["evidence_kind"])
            self.assertTrue(ev["executed"])
            self.assertTrue(ev["rerun"])

            binding = ev["execution_binding"]
            self.assertEqual(set(binding["code_sha256"].keys()), set(CODE_FILES))
            self.assertEqual(len(binding["spec_sha256"]), 64)
            self.assertEqual(len(binding["input_sha256"]), 64)
            self.assertEqual(len(binding["observation_sha256"]), 64)
            self.assertEqual(len(binding["binding_digest"]), 64)

        f035_obs = self.result["evidence"]["F-035"]["observation"]
        for case in f035_obs["normal_cases"] + f035_obs["counterexamples"]:
            for key in ("id", "input", "expected", "actual", "passed"):
                self.assertIn(key, case)
            self.assertTrue(case["passed"])
            self.assertEqual(case["actual"], case["expected"])

        self.assertEqual(
            json.loads(json.dumps(self.result, allow_nan=False)),
            self.result,
        )


class CounterexampleEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = split_report()["evidence"]

    def test_high1_manual_target_overwrite_and_truthy_relabel_flags_hold(self):
        for fid, expected in EXPECTED_SPECS.items():
            legacy = {
                "target": {"uh": "UH-17", "f": "F-017", "at": "AT-22"},
                "version": "legacy-v1",
                "input": copy.deepcopy(self.base[fid]["input"]),
                "observation": copy.deepcopy(self.base[fid]["observation"]),
                "unverified": ["legacy run"],
                "provenance": dict(LEGACY_PROVENANCE),
                "evidence_kind": expected["evidence_kind"],
                "executed": True,
                "rerun": True,
            }
            self.assertEqual(evaluate_evidence(legacy)["synthetic_scope_status"], "hold")
            self.assertIn("legacy_id_only", evaluate_evidence(legacy)["reasons"])

            # Direct manual target overwrite without calling relabel_legacy_record.
            manual = copy.deepcopy(legacy)
            manual["target"] = {"uh": expected["uh"], "f": expected["f"], "at": expected["at"]}
            res = evaluate_evidence(manual)
            self.assertEqual(res["synthetic_scope_status"], "hold", fid)
            self.assertEqual(res["acceptance_status"], "hold", fid)
            self.assertIn("version_mismatch", res["reasons"])
            self.assertIn("missing_execution_binding", res["reasons"])

            # Non-boolean truthy relabel flags must also hold.
            for truthy in ("true", 1, "yes"):
                flagged = copy.deepcopy(self.base[fid])
                flagged["provenance"]["relabelled"] = truthy
                flagged["provenance"]["legacy_converted"] = truthy
                res_flag = evaluate_evidence(flagged)
                self.assertEqual(res_flag["synthetic_scope_status"], "hold", f"{fid}/{truthy}")
                self.assertIn("relabelled_legacy_evidence", res_flag["reasons"])

    def test_high2_forged_never_run_records_hold(self):
        forged_observations = {
            "F-032": {
                "predictions": {"x": None},
                "baseline_fixed_before_observation": True,
                "data_kind": "x",
            },
            "F-033": {
                "diagnoses": {"x": None},
                "section_coverage": {"status": "missing"},
                "ambiguity_preserved": True,
            },
            "F-034": {
                "changes": {
                    "x": {"none": None, "link": None, "receiver": None, "both": None, "rollback": None}
                },
                "shifted_loss_not_counted_as_gain": True,
            },
            "F-035": {
                "normal_cases": [{"passed": True}],
                "counterexamples": [{"passed": True}],
                "independent_oracle": True,
                "all_passed": False,
            },
        }
        for fid, expected in EXPECTED_SPECS.items():
            forged = {
                "target": {"uh": expected["uh"], "f": expected["f"], "at": expected["at"]},
                "version": "never-run",
                "input": {"x": None},
                "observation": forged_observations[fid],
                "unverified": ["forged"],
                "provenance": dict(LEGACY_PROVENANCE),
                "evidence_kind": expected["evidence_kind"],
                "executed": True,
                "rerun": True,
            }
            res = evaluate_evidence(forged)
            self.assertEqual(res["synthetic_scope_status"], "hold", fid)
            self.assertIn("version_mismatch", res["reasons"])
            self.assertIn("missing_execution_binding", res["reasons"])

            # Even if someone forged a matching binding and version, value checks still hold.
            resigned = _resign_binding(
                {**forged, "version": self.base[fid]["version"]}
            )
            res2 = evaluate_evidence(resigned)
            self.assertEqual(res2["synthetic_scope_status"], "hold", fid)

    def test_medium4_simulator_output_tampering_holds(self):
        import flow_diagnosis

        orig_report = flow_diagnosis.report

        def tamper_delivered_pending():
            data = copy.deepcopy(orig_report())
            for cond in data["predictions"].values():
                for row in cond["timeline_mb"]:
                    row[1] = 999
                    row[3] = -5
            for plans in data["changes"].values():
                for plan in plans.values():
                    plan["delivered_mb"] = 999
                    plan["pending_mb"] = -5
            return data

        def tamper_peak():
            data = copy.deepcopy(orig_report())
            for plans in data["changes"].values():
                for plan in plans.values():
                    plan["peak_mb"] = 999
            return data

        def tamper_zero_totals():
            data = copy.deepcopy(orig_report())
            for cond in data["predictions"].values():
                for row in cond["timeline_mb"]:
                    row[0] = 0
            return data

        def tamper_zero_drops():
            data = copy.deepcopy(orig_report())
            for cond in data["predictions"].values():
                cond["sender_drop_mb"] = 0
                cond["receiver_drop_mb"] = 0
                cond["link_trial_drop_mb"] = 0
                for row in cond["timeline_mb"]:
                    row[2] = 0
            for plans in data["changes"].values():
                for plan in plans.values():
                    plan["dropped_mb"] = 0
                    plan["sender_drop_mb"] = 0
                    plan["receiver_drop_mb"] = 0
            return data

        def tamper_both_both_drop99():
            data = copy.deepcopy(orig_report())
            data["changes"]["both"]["both"]["dropped_mb"] = 99
            return data

        def tamper_empty_link_plans():
            data = copy.deepcopy(orig_report())
            for name in data["changes"]["link"]:
                data["changes"]["link"][name] = {}
            return data

        def tamper_f033_all_missing():
            data = copy.deepcopy(orig_report())
            for case in data["diagnoses"].values():
                case["status"] = "hold:missing"
                case["candidates"] = []
            return data

        cases = [
            ("delivered_999_pending_-5", tamper_delivered_pending, ("F-032", "F-034")),
            ("peak_999", tamper_peak, ("F-034",)),
            ("zero_totals", tamper_zero_totals, ("F-032",)),
            ("zero_drops", tamper_zero_drops, ("F-032", "F-034")),
            ("both_both_dropped_99", tamper_both_both_drop99, ("F-034",)),
            ("empty_link_plans", tamper_empty_link_plans, ("F-034",)),
            ("f033_all_missing", tamper_f033_all_missing, ("F-033",)),
        ]
        for label, fn, affected in cases:
            with self.subTest(case=label), mock.patch.object(flow_diagnosis, "report", side_effect=fn):
                res = split_report()
                for fid in affected:
                    ev = res["evidence"][fid]
                    self.assertEqual(ev["synthetic_scope_status"], "hold", f"{label}/{fid}")
                    self.assertEqual(ev["acceptance_status"], "hold", f"{label}/{fid}")

    def test_medium5_f035_self_report_flags_and_forged_cases_hold(self):
        base35 = copy.deepcopy(self.base["F-035"])
        for label, mutate in [
            ("all_passed_false", lambda r: r["observation"].__setitem__("all_passed", False)),
            ("all_passed_missing", lambda r: r["observation"].pop("all_passed")),
            ("model_agreement_1", lambda r: r["observation"].__setitem__("model_agreement_only", 1)),
            ("model_agreement_x", lambda r: r["observation"].__setitem__("model_agreement_only", "x")),
            ("model_agreement_missing", lambda r: r["observation"].pop("model_agreement_only")),
            ("oracle_false", lambda r: r["observation"].__setitem__("independent_oracle", False)),
            (
                "forged_passed_true_case",
                lambda r: r["observation"]["normal_cases"].__setitem__(
                    0, {"id": "normal-control-healthy", "passed": True}
                ),
            ),
            (
                "forged_wrong_actual",
                lambda r: r["observation"]["normal_cases"][0]["actual"].__setitem__(
                    "candidates", ["link"]
                ),
            ),
        ]:
            rec = copy.deepcopy(base35)
            mutate(rec)
            res = evaluate_evidence(_resign_binding(rec))
            self.assertEqual(res["synthetic_scope_status"], "hold", label)

    def test_medium6_missing_unverified_provenance_and_input_keys_hold(self):
        for fid in EXPECTED_SPECS:
            for meta_key, bad_val, reason in [
                ("unverified", None, "missing_unverified"),
                ("unverified", [], "missing_unverified"),
                ("provenance", None, "missing_provenance"),
                ("provenance", {}, "missing_provenance"),
            ]:
                rec = copy.deepcopy(self.base[fid])
                if bad_val is None:
                    del rec[meta_key]
                else:
                    rec[meta_key] = bad_val
                res = evaluate_evidence(_resign_binding(rec))
                self.assertEqual(res["synthetic_scope_status"], "hold", f"{fid}/{meta_key}")
                self.assertIn(reason, res["reasons"])

            for inp_key in list(self.base[fid]["input"].keys()):
                rec = copy.deepcopy(self.base[fid])
                del rec["input"][inp_key]
                res = evaluate_evidence(_resign_binding(rec))
                self.assertEqual(res["synthetic_scope_status"], "hold", f"{fid}/input.{inp_key}")
                self.assertIn("incomplete_input", res["reasons"])

    def test_medium8_fake_versions_hold(self):
        for fake_version in ("legacy-v1", "0" * 40, "test-run-v1"):
            res = split_report(version=fake_version)
            for fid in EXPECTED_SPECS:
                ev = res["evidence"][fid]
                self.assertEqual(ev["synthetic_scope_status"], "hold", f"{fake_version}/{fid}")
                self.assertIn("version_mismatch", ev["reasons"])

    def test_medium9_mutation_killer_counterexamples(self):
        # F-032: missing_predictions, missing_data_kind, baseline false
        r32 = copy.deepcopy(self.base["F-032"])
        del r32["observation"]["predictions"]
        del r32["observation"]["data_kind"]
        r32["observation"]["baseline_fixed_before_observation"] = False
        reasons32 = evaluate_evidence(_resign_binding(r32))["reasons"]
        self.assertIn("missing_predictions", reasons32)
        self.assertIn("missing_data_kind", reasons32)
        self.assertIn("baseline_not_fixed_before_observation", reasons32)

        # F-033: missing_diagnoses, missing_section_coverage, ambiguity false
        r33 = copy.deepcopy(self.base["F-033"])
        del r33["observation"]["diagnoses"]
        r33["observation"]["section_coverage"] = {}
        r33["observation"]["ambiguity_preserved"] = False
        reasons33 = evaluate_evidence(_resign_binding(r33))["reasons"]
        self.assertIn("missing_diagnoses", reasons33)
        self.assertIn("missing_section_coverage", reasons33)
        self.assertIn("ambiguity_not_preserved", reasons33)

        # F-034: missing_changes and missing non-rollback plan
        r34_empty = copy.deepcopy(self.base["F-034"])
        del r34_empty["observation"]["changes"]
        self.assertIn("missing_changes", evaluate_evidence(_resign_binding(r34_empty))["reasons"])

        r34_plan = copy.deepcopy(self.base["F-034"])
        del r34_plan["observation"]["changes"]["both"]["link"]
        self.assertIn(
            "incomplete_comparison_plans", evaluate_evidence(_resign_binding(r34_plan))["reasons"]
        )

        # F-035: missing_normal_cases, failed_normal_case, missing_counterexamples
        r35_mn = copy.deepcopy(self.base["F-035"])
        del r35_mn["observation"]["normal_cases"]
        self.assertIn("missing_normal_cases", evaluate_evidence(_resign_binding(r35_mn))["reasons"])

        r35_fn = copy.deepcopy(self.base["F-035"])
        r35_fn["observation"]["normal_cases"][1]["passed"] = False
        self.assertIn("failed_normal_case", evaluate_evidence(_resign_binding(r35_fn))["reasons"])

        r35_mc = copy.deepcopy(self.base["F-035"])
        del r35_mc["observation"]["counterexamples"]
        self.assertIn(
            "missing_counterexamples", evaluate_evidence(_resign_binding(r35_mc))["reasons"]
        )

        # Wrong evidence_kind (not prediction)
        r33_kind = copy.deepcopy(self.base["F-033"])
        r33_kind["evidence_kind"] = "comparison"
        self.assertIn("wrong_evidence_kind", evaluate_evidence(_resign_binding(r33_kind))["reasons"])

        # Unknown feature ID and UH mismatch
        r_unk = copy.deepcopy(self.base["F-032"])
        r_unk["target"]["f"] = "F-999"
        self.assertIn("spec_mismatch", evaluate_evidence(r_unk)["reasons"])

        r_uh = copy.deepcopy(self.base["F-032"])
        r_uh["target"]["uh"] = "UH-99"
        self.assertIn("spec_mismatch", evaluate_evidence(r_uh)["reasons"])

        # Truthy non-boolean executed/rerun must hold
        for field, reason in [("executed", "not_executed"), ("rerun", "not_rerun_under_current_criteria")]:
            for bad in ("true", 1, "yes", False):
                rec = copy.deepcopy(self.base["F-032"])
                rec[field] = bad
                self.assertIn(reason, evaluate_evidence(rec)["reasons"])

    def test_relabelled_legacy_record_and_prediction_only_hold(self):
        legacy = {
            "target": {"uh": "UH-17", "f": "F-017", "at": "AT-22"},
            "version": "legacy-v1",
            "input": copy.deepcopy(self.base["F-032"]["input"]),
            "observation": copy.deepcopy(self.base["F-032"]["observation"]),
            "unverified": ["legacy run"],
            "provenance": {},
            "evidence_kind": "prediction",
            "executed": True,
            "rerun": True,
        }
        for fid, expected in EXPECTED_SPECS.items():
            relabelled = relabel_legacy_record(
                legacy, {"uh": expected["uh"], "f": expected["f"], "at": expected["at"]}
            )
            res = evaluate_evidence(relabelled)
            self.assertEqual(res["synthetic_scope_status"], "hold", fid)
            self.assertIn("relabelled_legacy_evidence", res["reasons"])
            self.assertIn("not_executed", res["reasons"])
            self.assertIn("not_rerun_under_current_criteria", res["reasons"])
            self.assertEqual(res["provenance"]["legacy_f"], "F-017")
            self.assertEqual(res["provenance"]["legacy_at"], "AT-22")

        prediction_obs = copy.deepcopy(self.base["F-032"]["observation"])
        for fid in ("F-033", "F-034", "F-035"):
            expected = EXPECTED_SPECS[fid]
            record = {
                "target": {"uh": expected["uh"], "f": expected["f"], "at": expected["at"]},
                "version": self.base[fid]["version"],
                "input": copy.deepcopy(self.base["F-032"]["input"]),
                "observation": prediction_obs,
                "unverified": ["prediction only"],
                "provenance": dict(LEGACY_PROVENANCE),
                "evidence_kind": "prediction",
                "executed": True,
                "rerun": True,
            }
            res = evaluate_evidence(_resign_binding(record))
            self.assertEqual(res["synthetic_scope_status"], "hold", fid)
            self.assertIn("prediction_only", res["reasons"])

    def test_low10_broken_types_never_raise_and_hold(self):
        broken_records = [
            None,
            "not-a-dict",
            123,
            {**copy.deepcopy(self.base["F-032"]), "unverified": 1},
            {**copy.deepcopy(self.base["F-032"]), "provenance": "x"},
            {**copy.deepcopy(self.base["F-032"]), "provenance": ["x"]},
            {**copy.deepcopy(self.base["F-032"]), "target": {"uh": [], "f": "F-032", "at": "AT-41"}},
            {**copy.deepcopy(self.base["F-032"]), "target": {"uh": "UH-32", "f": {}, "at": "AT-41"}},
            {**copy.deepcopy(self.base["F-032"]), "target": {"uh": "UH-32", "f": "F-032", "at": []}},
        ]
        for rec in broken_records:
            res = evaluate_evidence(rec)
            self.assertEqual(res["status"], "hold")
            self.assertEqual(res["synthetic_scope_status"], "hold")
            self.assertEqual(res["acceptance_status"], "hold")
            self.assertTrue(res["reasons"])

    def test_low11_cli_succeeds_under_cp1252_and_ascii(self):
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
            for fid in EXPECTED_SPECS:
                self.assertEqual(parsed["evidence"][fid]["synthetic_scope_status"], "pass")
                self.assertEqual(parsed["evidence"][fid]["acceptance_status"], "hold")
                self.assertEqual(parsed["evidence"][fid]["status"], "hold")
