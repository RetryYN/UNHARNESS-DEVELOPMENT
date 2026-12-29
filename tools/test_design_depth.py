"""Design declarations are local to the requested plan and do not supply test results."""
import json
import subprocess
import sys
import unittest
from pathlib import Path

from process_plan import CATALOG, compile_plan, read


EXAMPLE = CATALOG.parent / "examples" / "depth.json"


def plan(profile="Micro", **updates):
    return compile_plan({"project": "試験", "reason": "設計範囲の比較",
                         "profile": profile, "risks": [], "design": {}, **updates})


class DepthPlan(unittest.TestCase):
    def test_generalization_compares_a_frozen_candidate_before_deployment(self):
        config = read(EXAMPLE.with_name("generalization.json"))
        plan = compile_plan(config)
        self.assertEqual((len(plan["groups"]), len(plan["steps"])), (15, 16))
        self.assertIn("test", plan["depends"]["integrate"])
        self.assertIn("integrate", plan["depends"]["observe"])
        self.assertEqual(len(plan["design"]["filled"]), 10)
        self.assertEqual(plan["design"]["gaps"], [])
        config["risks"].append("release")
        extended = compile_plan(config)
        self.assertEqual(len(extended["steps"]), 18)
        self.assertEqual(extended["design"]["gaps"], ["operations"])
        self.assertEqual({p["step"] for p in extended["design"]["pending"]
                          if "operations" in p["checks"]}, {"monitor", "release"})

    def test_selected_design_checks_are_pending_and_return_to_active_steps(self):
        full = plan("Advanced")
        checks = [p for p in full["design"]["pending"] if p["area"].startswith("①")]
        self.assertEqual([p["step"] for p in checks], ["simulate", "incident", "derive"])
        for row in checks:
            self.assertIn("counterexample", row["checks"])
            self.assertTrue({"spec", "design"} <= set(row["back"].values()))
        scoped = plan("Advanced", omit={"incident": "同版の照会記録を参照"})["design"]
        self.assertIn("incident", scoped["outside"])
        self.assertNotIn("incident", [p["step"] for p in scoped["pending"]])
        self.assertNotIn("incident", scoped["gaps"])

    def test_opt_in_does_not_change_plan_or_invent_outcomes(self):
        config = read(EXAMPLE)
        trial = compile_plan(config)
        report = trial.pop("design")
        del config["design"]
        self.assertEqual(trial, compile_plan(config))
        self.assertEqual(len(trial["groups"]), 3)
        self.assertEqual(report["status"], "specified")
        self.assertEqual(report["required"], report["filled"])
        self.assertEqual(report["gaps"], [])
        self.assertIn("monitor", report["outside"])
        self.assertIn("judge", {row["step"] for row in report["pending"]})
        self.assertEqual(trial["mode"], "plan-only")

    def test_default_depth_and_active_return_routes(self):
        for profile, count in [("Micro", 4), ("Light", 4), ("Standard", 7), ("Advanced", 9), ("Full", 11)]:
            with self.subTest(profile=profile):
                result = plan(profile)
                report = result["design"]
                self.assertEqual(len(report["required"]), count)
                self.assertEqual(report["required"], report["gaps"])
                self.assertEqual(report["status"], "incomplete")
                self.assertEqual(report["filled"], [])
                self.assertTrue(all(v["area"].startswith("①") and v["step"] in result["steps"]
                                    for v in report["obligations"].values()))
                checked = set()
                for row in report["pending"]:
                    step = result["steps"][row["step"]]
                    self.assertEqual(step["back"], row["back"])
                    self.assertEqual(step["area"], row["area"])
                    self.assertTrue(row["checks"])
                    checked.update(row["checks"])
                self.assertEqual(checked, set(report["required"]))

    def test_triggers_follow_risks_additions_and_omissions(self):
        base = plan("Advanced", risks=["component", "permissions"])["design"]
        self.assertEqual(len(base["required"]), 10)
        self.assertNotIn("operations", base["required"])
        self.assertIn("risk:permissions", base["obligations"]["authority"]["why"])
        self.assertIn("operations", plan(add=["release"])["design"]["required"])
        reduced = plan("Standard", omit={"research": "既存資料を流用"},
                       design={"alternatives": "既存の比較を参照"})["design"]
        self.assertEqual(reduced["unused"], ["alternatives"])
        self.assertNotIn("alternatives", reduced["required"])
        self.assertEqual(reduced["filled"], [])
        self.assertIn("integration", plan(add=["integrate"])["design"]["gaps"])

    def test_unknown_or_malformed_facts_are_not_evidence(self):
        for value in (None, False, [], {"result": "approved"}, {"purpose": True}, {"authority": " "},
                      {"acceptance": ["成功"]}, {"rollback": "a\nb"}):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "design"):
                plan(design=value)

    def test_cli_explains_gaps_without_blocking_related_work(self):
        command = [sys.executable, "-B", str(Path(__file__).with_name("process_plan.py")),
                   str(EXAMPLE), "--risk", "permissions"]
        report = json.loads(subprocess.check_output(command + ["--json"]))["design"]
        self.assertCountEqual(report["gaps"], ["boundary", "transitions", "authority", "recovery"])
        text = subprocess.check_output(command, text=True)
        self.assertIn("4/8項目", text)
        self.assertIn("未記入　design / authority", text)
        self.assertIn("稼働は未判定", text)


if __name__ == "__main__":
    unittest.main()
