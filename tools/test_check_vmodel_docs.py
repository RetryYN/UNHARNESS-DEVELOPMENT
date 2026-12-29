"""Mutation checks on in-memory copies of the UNHARNESS design."""
import json
import re
import subprocess
import sys
import unittest
from itertools import combinations
from pathlib import Path
from unittest.mock import patch

import check_vmodel_docs as docs


class DesignLinks(unittest.TestCase):
    def test_current_index(self):
        self.assertEqual(docs.TRACE.read_text(encoding="utf-8"), docs.render(docs.matrix()))

    def test_read_only_rehearsal(self):
        script = docs.ROOT / "experiments/pyramid/replay.py"
        result = subprocess.check_output([sys.executable, "-B", str(script)], encoding="utf-8")
        for label in ("正常 一致", "別入力で上書き 実装差", "採取欠落 観測不足", "入力違い 比較不能"):
            self.assertIn(label, result)

    def test_mirrors_are_reproducible(self):
        _, outputs = docs.build()
        for name in ("REQUIREMENTS.md", "ACCEPTANCE.md"):
            self.assertIn(docs.ROOT / name, outputs)
        for path, body in outputs.items():
            self.assertEqual(path.read_text(encoding="utf-8"), body)

    def test_removal_preview_distinguishes_ui_and_shared_stop_control(self):
        data, _, trace, ops = docs.checked_design()
        owners = {f["id"]: f for f in data["changes"] if f["need"] == "R-010"}
        self.assertTrue({"F-023", "F-026"} <= owners.keys())
        ui = docs.removal_preview(data, trace, ops, ["F-023"])
        self.assertEqual(ui["purposes"]["R-010"]["remaining_features"], sorted(owners.keys() - {"F-023"}))
        self.assertEqual(ui["lost_purposes"], [])
        self.assertNotIn("NF-002", ui["affected_quality"])
        both = docs.removal_preview(data, trace, ops, ["R-010"])
        self.assertEqual(both, docs.removal_preview(data, trace, ops, sorted(owners)))
        self.assertEqual(both["lost_purposes"], ["R-010"])
        affected = sorted(c["id"] for f in owners.values() for c in f["cases"] if "NF-002" in c["quality"])
        self.assertIn("AT-33", affected)
        self.assertEqual(both["affected_quality"]["NF-002"], affected)
        self.assertIn("ST-008", both["impact"]["F-026"]["check_with_retained"]["F-025"])
        self.assertIn("R-011", both["retained_needs_to_check"])
        self.assertIn("OT-015", both["operations_and_value"])

    def test_separate_removals_can_jointly_lose_all_quality_tests(self):
        data, _, trace, ops = docs.checked_design()
        owners = {f["id"] for f in data["changes"] if any("NF-006" in c["quality"] for c in f["cases"])}
        self.assertTrue({"F-024", "F-030"} <= owners)
        for f in sorted(owners):
            single = docs.removal_preview(data, trace, ops, [f])
            self.assertNotIn("NF-006", single["quality_without_tests"])
        joint = docs.removal_preview(data, trace, ops, sorted(owners))
        self.assertEqual(joint["lost_purposes"], [])
        self.assertEqual(joint["quality_without_tests"], ["NF-006"])
        self.assertIn("保留", joint["advice"])
        self.assertNotIn("F-030", joint["impact"]["F-024"]["check_with_retained"])

    def test_project_scopes_joint_checks_without_imposing_prediction(self):
        examples = docs.ROOT / "docs/design/examples"
        cmd = [sys.executable, "-B", str(Path(docs.__file__))]
        def preview(project, *targets):
            output = subprocess.check_output([*cmd, "--without", *targets, "--plan",
                                              str(examples / project)], encoding="utf-8")
            return json.loads(output)

        result = preview("capacity.json", "F-017")
        tests = result["project"]["check_together"]
        for number in (24, 25, 26):
            key = f"F-{number:03}"
            self.assertEqual(tests[key], [f"AT-{number + 7}"])
            self.assertIn("project", result["impact"]["F-017"]["check_with_retained"][key])
            self.assertNotIn(key, result["blocked_dependents"])
        self.assertEqual(tests["F-032"], ["AT-41"])
        joint = preview("capacity.json", "F-032", "F-025")["project"]
        self.assertEqual(joint["omitted"], ["F-025", "F-032"])
        self.assertNotIn("F-025", joint["check_together"])
        self.assertEqual(preview("resume.json", "F-017")["project"]["check_together"], {})
        resume = preview("resume.json", "F-026")["project"]["check_together"]
        self.assertEqual(resume["F-025"], ["AT-32"])
        self.assertNotIn("F-032", resume)
        self.assertNotIn("F-017", resume)
        for args in ([], ["--write"], ["--without", "F-017"]):
            bad = subprocess.run([*cmd, *args, "--plan", str(examples / "missing.json")],
                                 capture_output=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertFalse(bad.stdout)

    def test_existing_project_does_not_require_forecast_or_product_assets(self):
        from process_plan import compile_plan
        plan = compile_plan(docs.views.read(docs.ROOT / "docs/design/examples/existing-project.json"))
        scope = plan["features"]
        self.assertTrue({"F-041", "F-042", "F-043", "F-044"} <= scope.keys())
        self.assertTrue({"F-011", "F-020", "F-032", "F-033"}.isdisjoint(scope))
        for key in ("F-003", "F-007", "F-009"):
            self.assertEqual(scope[key]["scope"], "dependency")
        self.assertNotIn("simulate", plan["steps"])
        self.assertNotIn("release", plan["steps"])

    def test_removal_is_read_only_and_rejects_unknown_targets(self):
        command = [sys.executable, "-B", str(Path(docs.__file__)), "--without", "F-026"]
        before = docs.TRACE.read_bytes()
        self.assertEqual(json.loads(subprocess.check_output(command))["mode"], "design-preview-only")
        for extra in (["R-999"], ["--write"], ["--packet", "AT-22"]):
            proc = subprocess.run(command + extra, capture_output=True)
            self.assertNotEqual(proc.returncode, 0)
            self.assertFalse(proc.stdout)
        self.assertEqual(docs.TRACE.read_bytes(), before)

    def test_each_pair_against_remaining_goals_and_acceptance_cases(self):
        data, _, trace, ops = docs.checked_design()
        all_goals = {f["need"] for f in data["changes"]}
        for pair in combinations([f["id"] for f in data["changes"]], 2):
            remaining = [f for f in data["changes"] if f["id"] not in pair]
            goals = {f["need"] for f in remaining}
            tests = {c["id"] for f in remaining for c in f["cases"]}
            gaps = [q["id"] for q in data["quality"] if tests.isdisjoint(q["cases"])]
            report = docs.removal_preview(data, trace, ops, pair)
            self.assertEqual(report["lost_purposes"], sorted(all_goals - goals), pair)
            self.assertEqual(report["quality_without_tests"], sorted(gaps), pair)

    def test_generated_links_reject_unknown_features_and_missing_owners(self):
        files = docs.load_docs()
        features = docs.collect(files[docs.views.FEATURE], "F", columns=7)
        unknown = "F-" + str(max(int(key[2:]) for key in features) + 1).zfill(3)
        for name, key, pattern, replacement, message in (
                ("research.md", "FND-001", r"F-\d+", unknown, "FND-001 unknown requirement"),
                ("L9-system-test-design.md", "ST-002", r"・F-007(?=[・、])", "",
                 "F-007 missing system link ST-002 / AT-08"),
                ("L9-system-test-design.md", "ST-003", r"・F-007(?=[・、])", "",
                 "F-007 missing system link ST-003 / AT-08")):
            with self.subTest(row=key):
                # Mutate one link in this row, keeping any newly registered owners.
                line, = (s for s in files[name].splitlines() if s.startswith(f"| {key} |"))
                head, links = line.rsplit(" | ", 1)
                damaged, count = re.subn(pattern, replacement, links, count=1)
                self.assertEqual(count, 1)
                body = files[name].replace(line, head + " | " + damaged, 1)
                with self.assertRaisesRegex(ValueError, message):
                    docs.matrix({**files, name: body})

    def test_inconsistent_designs(self):
        tests = docs.collect(docs.load_docs()[docs.views.ACCEPT], "AT", columns=6)
        unknown = "AT-" + str(max(int(key[3:]) for key in tests) + 1)
        cases = [
            ("L9", "  - docs/vmodel/L4-architecture.md\n", "", "paired_artifacts mismatch"),
            ("L14", "[docs/vmodel/L0-charter.md,", "[docs/vmodel/L0-missing.md,", "paired_artifacts mismatch"),
            ("L11", "UH-08・F-008", "UH-080・F-008", "F-008 UH / AT mismatch"),
            ("ACCEPTANCE", "| AT-09 | [UH-08]", "| AT-09 | [UH-080]", "AT-09 L12 link"),
            ("L4-function", "| F-008 | — | T-003、", "| F-008 | — | T-999、", "F-008 invalid CRUD"),
            ("L3", "配布の単位 DEC-005", "配布の単位 DEC-003", "DEC-005 heading mismatch"),
            ("L3", "[DEC-001](../adr/DEC-001.md)", "[DEC-001](../adr/DEC-003.md)", "DEC-001 invalid ADR"),
            ("research", "| 採用 |", "| 検討 |", "FND-001 missing disposition"),
            ("L2", "| 01 | SC-001 |", "| 01 | SC-901 |", "transition 01 endpoint"),
            ("L3", "| SC-005 | 担当機", "| SC-405 | 担当機", "L2/L3 screen mismatch"),
            ("L12", "| AT-09 | 入口ごとの応答", f"| {unknown} | 入口ごとの応答", "AT missing"),
            ("L12", "| AT-31 |", "| removed |", "AT missing"),
            ("L12", "受付は1件。", "受付は2件。", "AT-09 action or outcome"),
            ("L3", "pair_artifact: docs/vmodel/L12-acceptance-test-design.md",
             "pair_artifact: docs/vmodel/L9-system-test-design.md", "invalid pair"),
            ("L3", "pair_artifact: docs/vmodel/L12-acceptance-test-design.md",
             "pair_artifact: docs/vmodel/L12-acceptance-test-design.md\npair_artifact: docs/vmodel/L9-system-test-design.md",
             "repeated pair_artifact"),
            ("L11", "AT-09・AT-10", "AT-09・" + unknown, "F-008 L11 link"),
        ]
        read = Path.read_text
        for layer, old, changed, message in cases:
            with self.subTest(layer=layer, error=message):
                target = (docs.ROOT if layer == "ACCEPTANCE" else docs.BASE) / (layer + ".md")
                if not target.is_file():
                    target, = docs.BASE.glob(layer + "-*.md")
                original = read(target, encoding="utf-8")
                self.assertIn(old, original)

                def modified(path, *args, **kwargs):
                    if path == target:
                        return original.replace(old, changed, 1)
                    return read(path, *args, **kwargs)

                with patch.object(Path, "read_text", modified), self.assertRaisesRegex(ValueError, message):
                    docs.matrix()

    def test_decision_order_is_free_but_referenced_records_must_exist(self):
        files = docs.load_docs()
        l3 = docs.views.FEATURE
        first, second = [re.search(rf"^#### 9-\d+ [^\n]+ {key}\n.*?(?=^##)", files[l3], re.M | re.S)[0]
                         for key in ("DEC-004", "DEC-005")]
        body = files[l3].replace(second, "")
        with self.assertRaisesRegex(ValueError, "missing L3 decisions.*DEC-005"):
            docs.matrix(docs={**files, l3: body})
        self.assertEqual(docs.matrix(docs={**files, l3: body.replace(first, second + first)}),
                         docs.matrix(docs=files))

    def test_approval_format_does_not_grant_authority(self):
        # Synthetic records only. No decisions in L3 are approved by this test.
        valid = ("承認者: test-po / 承認日: 2026-12-22 / 承認対象 revision: " + "a" * 40
                 + " / 承認根拠: https://example.invalid/issues/1#issuecomment-2")
        proposed = {"記録 ID": "DEC-001", "状態": "proposed", "承認": ""}
        docs.check_decision(proposed)
        with self.assertRaisesRegex(ValueError, "proposed decision has approval"):
            docs.check_decision({**proposed, "承認": "済"})
        with self.assertRaisesRegex(ValueError, "unknown status"):
            docs.check_decision({**proposed, "状態": "invalid"})
        for state in ("approved", "superseded"):
            record = {"記録 ID": "DEC-001", "状態": state, "承認": valid}
            docs.check_decision(record)
            for invalid in ("", "仮文字", valid.replace("test-po", "<PO>"),
                            valid.replace("12-22", "02-30"), valid.replace("a" * 40, "0" * 40),
                            valid.replace("https://", "https:///")):
                with self.subTest(state=state, invalid=invalid), self.assertRaises(ValueError):
                    docs.check_decision({**record, "承認": invalid})


if __name__ == "__main__":
    unittest.main()
