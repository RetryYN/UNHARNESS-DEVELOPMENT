"""Tests for splitting diagnostic-model evidence across F-032..035 / AT-41..44."""
import copy
import json
import unittest

from evidence import (
    EXPECTED_SPECS,
    LEGACY_PROVENANCE,
    evaluate_evidence,
    load_feature_specs,
    relabel_legacy_record,
    split_report,
    verify_spec_alignment,
)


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
            self.assertTrue(specs[fid]["source_file"].endswith(f"{fid}.json"))

    def test_spec_mismatch_is_detected(self):
        broken = load_feature_specs()
        broken["F-032"]["at"] = "AT-99"
        alignment = verify_spec_alignment(specs=broken)
        self.assertFalse(alignment["aligned"])
        self.assertTrue(any("F-032.at" in msg for msg in alignment["mismatches"]))


class CurrentRerunEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = split_report(version="test-run-v1")

    def test_all_four_features_are_separated_and_pass_with_full_metadata(self):
        self.assertEqual(set(self.result["evidence"].keys()), {"F-032", "F-033", "F-034", "F-035"})
        self.assertEqual(self.result["legacy_provenance"]["legacy_f"], "F-017")
        self.assertEqual(self.result["legacy_provenance"]["legacy_at"], "AT-22")
        for fid, expected in EXPECTED_SPECS.items():
            ev = self.result["evidence"][fid]
            self.assertEqual(ev["status"], "pass", f"{fid}: {ev['reasons']}")
            self.assertEqual(ev["reasons"], [])
            self.assertEqual(
                ev["target"],
                {"uh": expected["uh"], "f": expected["f"], "at": expected["at"]},
            )
            self.assertEqual(ev["version"], "test-run-v1")
            self.assertTrue(ev["input"])
            self.assertTrue(ev["observation"])
            self.assertTrue(ev["unverified"], f"{fid} must record unverified scope")
            self.assertEqual(ev["provenance"]["legacy_f"], "F-017")
            self.assertEqual(ev["provenance"]["legacy_at"], "AT-22")
            self.assertEqual(ev["evidence_kind"], expected["evidence_kind"])
            self.assertTrue(ev["executed"])
            self.assertTrue(ev["rerun"])
        self.assertEqual(
            json.loads(json.dumps(self.result, allow_nan=False)),
            self.result,
        )


class CounterexampleEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.base = split_report(version="counter-v1")["evidence"]

    def test_legacy_id_only_stays_on_hold(self):
        legacy = {
            "target": {"uh": "UH-17", "f": "F-017", "at": "AT-22"},
            "version": "legacy-v1",
            "input": {"demand_mb_per_second": [2, 2, 2, 2, 0, 0]},
            "observation": {"predictions": {"healthy": {}}},
            "unverified": ["legacy only"],
            "provenance": dict(LEGACY_PROVENANCE),
            "evidence_kind": "prediction",
            "executed": True,
            "rerun": True,
        }
        res = evaluate_evidence(legacy)
        self.assertEqual(res["status"], "hold")
        self.assertIn("legacy_id_only", res["reasons"])
        self.assertEqual(res["provenance"]["legacy_f"], "F-017")
        self.assertEqual(res["provenance"]["legacy_at"], "AT-22")

    def test_relabelled_legacy_record_preserves_provenance_and_cannot_pass(self):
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
            self.assertEqual(res["status"], "hold", fid)
            self.assertIn("relabelled_legacy_evidence", res["reasons"])
            self.assertIn("not_executed", res["reasons"])
            self.assertIn("not_rerun_under_current_criteria", res["reasons"])
            self.assertEqual(res["provenance"]["legacy_f"], "F-017")
            self.assertEqual(res["provenance"]["legacy_at"], "AT-22")

    def test_prediction_only_cannot_pass_diagnosis_comparison_or_derived_test(self):
        prediction_obs = copy.deepcopy(self.base["F-032"]["observation"])
        for fid in ("F-033", "F-034", "F-035"):
            expected = EXPECTED_SPECS[fid]
            record = {
                "target": {"uh": expected["uh"], "f": expected["f"], "at": expected["at"]},
                "version": "pred-only-v1",
                "input": copy.deepcopy(self.base["F-032"]["input"]),
                "observation": prediction_obs,
                "unverified": ["prediction only"],
                "provenance": dict(LEGACY_PROVENANCE),
                "evidence_kind": "prediction",
                "executed": True,
                "rerun": True,
            }
            res = evaluate_evidence(record)
            self.assertEqual(res["status"], "hold", fid)
            self.assertIn("prediction_only", res["reasons"])

    def test_missing_conditions_and_not_executed_stay_on_hold(self):
        base = copy.deepcopy(self.base["F-032"])
        cases = [
            ("version", "", "missing_version"),
            ("input", {}, "missing_input"),
            ("observation", {}, "missing_observation"),
            ("executed", False, "not_executed"),
            ("rerun", False, "not_rerun_under_current_criteria"),
        ]
        for field, bad_value, expected_reason in cases:
            rec = copy.deepcopy(base)
            rec[field] = bad_value
            res = evaluate_evidence(rec)
            self.assertEqual(res["status"], "hold", field)
            self.assertIn(expected_reason, res["reasons"])

    def test_target_spec_mismatch_stays_on_hold(self):
        rec = copy.deepcopy(self.base["F-032"])
        rec["target"]["at"] = "AT-42"
        res = evaluate_evidence(rec)
        self.assertEqual(res["status"], "hold")
        self.assertIn("spec_mismatch", res["reasons"])

    def test_feature_specific_counterexamples_stay_on_hold(self):
        # F-032: baseline not fixed before observation
        r32 = copy.deepcopy(self.base["F-032"])
        r32["observation"]["baseline_fixed_before_observation"] = False
        self.assertIn("baseline_not_fixed_before_observation", evaluate_evidence(r32)["reasons"])

        # F-033: ambiguity dropped or section_coverage missing
        r33 = copy.deepcopy(self.base["F-033"])
        r33["observation"]["ambiguity_preserved"] = False
        r33["observation"]["section_coverage"] = {}
        reasons33 = evaluate_evidence(r33)["reasons"]
        self.assertIn("ambiguity_not_preserved", reasons33)
        self.assertIn("missing_section_coverage", reasons33)

        # F-034: missing rollback or shifted loss counted as gain
        r34 = copy.deepcopy(self.base["F-034"])
        del r34["observation"]["changes"]["both"]["rollback"]
        r34["observation"]["shifted_loss_not_counted_as_gain"] = False
        reasons34 = evaluate_evidence(r34)["reasons"]
        self.assertIn("incomplete_comparison_plans", reasons34)
        self.assertIn("shifted_loss_counted_as_gain", reasons34)

        # F-035: model agreement only, non-independent oracle, failing counterexample
        r35 = copy.deepcopy(self.base["F-035"])
        r35["observation"]["independent_oracle"] = False
        r35["observation"]["model_agreement_only"] = True
        r35["observation"]["counterexamples"][0]["passed"] = False
        reasons35 = evaluate_evidence(r35)["reasons"]
        self.assertIn("oracle_not_independent", reasons35)
        self.assertIn("model_agreement_only", reasons35)
        self.assertIn("failed_counterexample", reasons35)
