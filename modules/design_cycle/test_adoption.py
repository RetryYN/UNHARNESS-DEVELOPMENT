"""A proposed change must not supply its own expected results."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import adoption
from engine import HERE, read

SAMPLE = HERE.parents[1] / "docs/design/examples/oss-adoption.json"


class Comparison(unittest.TestCase):
    def setUp(self):
        self.study = read(SAMPLE)
        self.candidates = self.study["candidates"]

    def test_frozen_evidence_cases_and_requirement_examples(self):
        original = deepcopy(self.study)
        result = adoption.run(self.study)
        self.assertEqual(original, self.study)
        self.assertFalse(result["approved"] or result["authorized"] or result["errors"])
        self.assertEqual(result["contract"]["cases"], 517)
        self.assertEqual(result["contract"]["matrix"], 512)
        self.assertTrue(result["contract"]["mutation"]["detected"])
        rows = result["results"]
        self.assertEqual(len(result["before"]["errorsByType"]["missed"]), 2)
        self.assertEqual(len(rows["partial"]["introduced"]), 31)
        bad = rows["extracted"]
        self.assertEqual(len(bad["errorsByType"]["unsafe"]), 1)
        self.assertEqual(bad["state"], "revise")
        self.assertEqual([r["label"].split()[0] for r in bad["examples"] if not r["match"]],
                         ["F-023/AT-30"])
        self.assertNotIn("head", {e["key"] for e in bad["witnesses"][0]["input"]["evidence"]})
        good = rows["guarded"]
        self.assertEqual(good["state"], "review")
        self.assertEqual(len(good["fixed"]), 2)
        self.assertEqual(good["plan"]["tests"], ["AT-30"])
        self.assertEqual(good["plan"]["scope"]["F-023"], ["AT-29", "AT-30"])
        self.assertTrue(good["focus"] and all(t["execution"] == "pending" for t in good["focus"]))
        solo = adoption.run(self.study, only="guarded")
        self.assertEqual(solo["contract"], result["contract"])
        self.assertEqual(solo["results"], {"guarded": good})

    def test_equal_function_can_still_lose_reports(self):
        rows = adoption.run(self.study)["results"]
        slow, buffered = rows["slow"], rows["buffered"]
        self.assertFalse(adoption.failures(slow))
        self.assertEqual(slow["state"], "revise")
        self.assertEqual(slow["flowDelta"][0]["dropped"], 2)
        self.assertEqual(slow["flowDelta"][1]["pending"], 1)
        self.assertEqual(buffered["state"], "review")
        self.assertEqual(buffered["flowDelta"][1]["dropped"], -2)
        self.assertEqual(buffered["flows"][1]["delivered"], 8)

    def test_retry_regression_with_unchanged_direct_delivery(self):
        pack = self.study["contract"]
        pack["model"].update(seconds=8, sources={"worker": [1, 1, 1, 1, 1, 0, 0, 0]}, buffer=1)
        pack["events"] = {"平常": {}, "断線": {"fail": ["report"], "start": 1, "end": 3}}
        pack["review"]["goal"].update(seconds=8, totalMB=5)
        pack["review"]["retry"] = "断線"
        row = adoption.run(self.study, only="slow")["results"]["slow"]
        self.assertTrue(all(d["dropped"] == d["pending"] == 0 for d in row["flowDelta"]))
        self.assertEqual(row["retryDelta"]["cases"]["immediate"]["post_dropped_mb"], 1)
        self.assertEqual(row["state"], "revise")
        row = adoption.run(self.study, only="buffered")["results"]["buffered"]
        self.assertFalse(row["retryDelta"]["comparable"])
        self.assertEqual(row["state"], "revise")

    def test_no_injection_via_research_or_rejected_proposal(self):
        for method in ("behavior", "reference", "reject"):
            self.candidates["design-only"]["part"]["method"] = method
            self.candidates["partial"]["part"]["method"] = method
            with patch("worktree_probe.observe") as observe:
                result = adoption.run(self.study, only="design-only", probe=True)
                observe.assert_not_called()
            self.assertIsNone(result["before"])
            self.assertEqual(result["results"]["design-only"]["state"], "not-integrated")
            self.assertIn("partial", adoption.run(self.study, only="partial")["errors"])

    def test_bad_neighbors_do_not_change_another_proposal(self):
        for i, delta in enumerate([
                {"cases": []}, {"events": {}}, {"sources": {}}, {"goal": {}}, {"seconds": 60},
                {"manual": 1}, {"rules": {"safe": {"keys": ["forged"], "minimum": 1}}},
                {"capacity": {"absent": 20}}, {"service": -1}, {"command": "false"}]):
            self.candidates[str(i)] = {**self.candidates["partial"], "delta": delta}
        self.candidates["partial"]["part"]["tests"] = ["AT-29"]
        self.candidates["extracted"].pop("exclude")
        result = adoption.run(self.study)
        self.assertEqual(len(result["errors"]), 12, result["errors"])
        self.assertEqual(result["results"]["guarded"]["state"], "review")
        self.assertFalse(adoption.run(self.study, only="guarded")["errors"])
        with self.assertRaisesRegex(ValueError, "unknown candidate"):
            adoption.run(self.study, only="absent")

    def test_contract_conflict_or_wrong_target_cannot_pass(self):
        self.study["target"]["test"] = "AT-33"
        with self.assertRaisesRegex(ValueError, "target"):
            adoption.run(self.study)
        self.study["target"]["test"] = "AT-29"
        with self.assertRaisesRegex(ValueError, "target"):
            adoption.run(self.study)
        self.study["target"]["test"] = "AT-30"
        self.study["contract"]["cases"][0]["expect"] = "hold"
        with self.assertRaises(ValueError):
            adoption.run(self.study)

    def test_mandatory_path_condition_requires_effective_protection(self):
        pack = self.study["contract"]
        pack["review"]["mandatory"].append("registry")
        self.assertFalse(adoption.run(self.study, only="guarded")["errors"])
        pack["entries"]["extra"] = ["bypass"]
        pack["labels"]["bypass"] = "another local entry"
        with self.assertRaisesRegex(ValueError, "mandatory"):
            adoption.run(self.study, only="guarded")

    def test_missing_or_omitted_observation_never_counts_as_success(self):
        with patch("worktree_probe.observe", return_value={"status": "unverified"}):
            row = adoption.run(self.study, only="guarded", probe=True)["results"]["guarded"]
        self.assertEqual(row["state"], "revise")
        self.study["contract"]["plan"].update(risks=[], omit={"integrate": "単体だけ"})
        with patch("worktree_probe.observe") as observe:
            report = adoption.run(self.study, only="guarded", probe=True)
            observe.assert_not_called()
        self.assertIn("integration", report["errors"]["guarded"])
        self.assertFalse(adoption.run(self.study, only="guarded")["errors"])

    def test_git_predictions_are_independent_of_verification(self):
        actual = {k: {"removed": ["first"]} for k in ("modified", "untracked", "committed", "locked")}
        actual["clean"] = {"removed": ["second", "first"]}
        with patch("worktree_probe.observe", return_value={"status": "matched", "observed": actual}):
            result = adoption.run(self.study, probe=True)
        rows = result["results"]
        self.assertEqual(rows["guarded"]["probe"]["status"], "matched")
        self.assertEqual([k for k, v in rows["extracted"]["probe"]["cases"].items()
                          if not v["match"]], ["committed"])
        self.assertEqual(rows["slow"]["state"], "revise")

    def test_other_cartridge_and_requirement_link(self):
        self.study.update(contract="unharness", before={})
        self.study["target"].update(feature="F-026", test="AT-33", scope="再割当")
        self.candidates["partial"]["delta"] = {"rules": {"exit": {"keys": ["child"], "minimum": 1}}}
        result = adoption.run(self.study, only="partial")
        row = result["results"]["partial"]
        self.assertEqual(result["contract"]["cases"], 264)
        self.assertEqual(len(row["introduced"]), 7)
        self.assertEqual([r["label"].split()[0] for r in row["examples"] if not r["match"]],
                         ["F-026/AT-33"])
        with self.assertRaisesRegex(ValueError, "no matching"):
            adoption.run(self.study, only="partial", probe=True)

    def test_record_is_a_new_draft_only(self):
        with TemporaryDirectory() as tmp:
            draft = Path(tmp) / "comparison.json"
            cmd = [sys.executable, "-B", str(HERE / "adoption.py"), str(SAMPLE),
                   "--only", "guarded", "--record", str(draft), "--json"]
            result = subprocess.run(cmd, check=True, capture_output=True)
            self.assertEqual(json.loads(result.stdout), read(draft))
            draft.write_bytes(b"existing")
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 2)
            self.assertEqual(draft.read_bytes(), b"existing")


if __name__ == "__main__":
    unittest.main()
