"""Regression and counterexample tests on disposable copies of the design."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import check_vmodel_docs as docs
import design_views as views


class DesignViews(unittest.TestCase):
    def setUp(self):
        self.data = views.load()
        self.case = next(c for f in self.data["changes"] for c in f["cases"] if c["id"] == "AT-09")

    def build(self):
        with patch.object(views, "load", return_value=self.data):
            return docs.build()[1]

    def test_reproducible(self):
        for path, output in self.build().items():
            self.assertEqual(output, path.read_text(encoding="utf-8"))
        original = docs.load_docs()
        generated = original.copy()
        views.project(self.data, generated)
        self.assertEqual(generated, original)

    def test_shared_finding_must_keep_its_source(self):
        files = docs.load_docs()
        source = docs.collect(files["research.md"], "FND")["FND-029"][1]
        files["research.md"] = files["research.md"].replace(f"| FND-029 | {source} |", "| FND-029 | []() |")
        with self.assertRaisesRegex(ValueError, "FND-029 missing source link"):
            views.project(self.data, files)

    def test_acceptance_examples_stay_out_of_observer_and_compatibility_views(self):
        feature = next(f for f in self.data["changes"] if f["id"] == "F-026")
        packet = views.packet(self.data, "AT-33")
        self.assertEqual(set(packet), {"trial", "action"})
        self.assertNotIn(feature["cases"][0]["examples"][0]["label"], packet["action"])
        old = json.loads(views.compatibility(self.data))
        self.assertFalse(any("examples" in c for f in old["changes"] for c in f["cases"]))

    def test_examples_reject_malformed_facts_ambiguous_labels_and_unknown_expectations(self):
        example = {"model":"report", "label":"未着", "facts":[["file","a"]], "expect":"hold"}
        for variants in (None, [example, example], [{**example, "facts": [["file"]]}],
                         [{**example, "model": "../report"}], [{**example, "expect": "PASS"}]):
            with self.subTest(variants=variants), self.assertRaisesRegex(ValueError, "example"):
                self.case["examples"] = variants
                views.validate_features(self.data["changes"])

    def test_new_feature_from_blank_template_round_trip(self):
        def next_id(keys):
            prefix, n = max(keys, key=lambda key: int(key.split("-")[1])).split("-")
            return f"{prefix}-{int(n) + 1:0{len(n)}}"

        changes = self.data["changes"]
        key = next_id(f["id"] for f in changes)
        uh = next_id(f["source"] for f in changes)
        at = next_id(c["id"] for f in changes for c in f["cases"])
        finding = next_id(docs.collect(docs.load_docs()["research.md"], "FND"))
        feature = views.read(views.TEMPLATE)
        feature.update(id=key, source=uh, need="R-004", area="横断開発とMCP", actor="依頼者",
                       title="F-008の照会履歴の抽出", requirement="再送した依頼も履歴に1件だけ表示します。",
                       challenge="入口を替えて再送すると別件になるか", design="同じ主体とキーで集約",
                       check="応答消失後に再送して件数を比較", signal="同じ依頼の重複表示",
                       respond="抽出だけを保留し、受付記録と履歴を再照合")
        feature["links"].update(
            findings=["FND-008", {"id": finding, "source": "[履歴](L3-functional-requirements.md)",
                                  "observation": "模擬入力", "decision": "採用", "next": "境界を確認"}],
            interfaces=["IF-001"], screens=["SC-002"],
            verification={"method": "照合", "level": "結合", "technique": "境界値"})
        feature["links"]["crud"]["R"] = ["T-003"]
        case, = feature["cases"]
        case.update(id=at, stage="B", title="再送時の履歴", action="CLIで依頼後、MCPで再送して履歴を抽出",
                    expect="同一依頼の履歴は1件", observe="所有者・依頼ID・件数を照合",
                    diagnose="受付と抽出の件数を比較", system=["ST-001"], operations=["OT-004"],
                    quality=["NF-002"])

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for folder in ("docs/design", "docs/vmodel", "docs/adr"):
                shutil.copytree(docs.ROOT / folder, root / folder)
            for name in ("REQUIREMENTS.md", "ACCEPTANCE.md"):
                shutil.copyfile(docs.ROOT / name, root / name)
            (root / "tools").mkdir()
            for path in [Path(docs.__file__), *(docs.ROOT / "tools").glob("design_*.py")]:
                shutil.copyfile(path, root / "tools" / path.name)

            def cli(*args, reject=False):
                result = subprocess.run([sys.executable, "-B", "-X", "utf8", "tools/check_vmodel_docs.py", *args],
                                        cwd=root, capture_output=True, encoding="utf-8")
                if reject:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(result.stdout)
                    self.assertIn("FAIL:", result.stderr)
                    return result.stderr
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout

            def snapshot():
                return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}

            def assert_snapshot(expected):
                actual = snapshot()
                self.assertEqual(actual.keys(), expected.keys())
                for path in actual:
                    self.assertTrue(actual[path] == expected[path], f"changed {path}")

            def table(name, row, columns=None):
                body = (root / "docs/vmodel" / name).read_text(encoding="utf-8")
                return docs.collect(body, row.split("-")[0], columns=columns)[row]

            before = snapshot()
            source = root / "docs/design/features" / (key + ".json")
            source.write_text(json.dumps(feature, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            self.assertIn(key, cli("--feature", key))
            self.assertIn("--write", cli(reject=True))
            cli("--write")
            generated = snapshot()
            cli()
            self.assertEqual(views.read(source), feature)
            self.assertIn(feature["requirement"], (root / "REQUIREMENTS.md").read_text(encoding="utf-8"))
            self.assertIn(case["expect"], (root / "ACCEPTANCE.md").read_text(encoding="utf-8"))
            self.assertEqual(table(views.BOUNDARY, key, 5)[1:], ["—", "T-003", "—", "—"])
            self.assertEqual(table(views.ACCEPT, at, 3)[1:], [case["observe"], case["diagnose"]])
            self.assertEqual(table(views.ACCEPT, at, 6)[-1], uh + "・" + key)
            for name, row, col in [("L1-requirements.md", "R-004", -1), ("L2-screen-list.md", "SC-002", 3),
                                   (views.FEATURE, "IF-001", -1), (views.FEATURE, "FT-002", 2),
                                   ("research.md", "FND-008", -1), ("research.md", finding, -1),
                                   ("L9-system-test-design.md", "ST-001", -1)]:
                self.assertIn(key, docs.ids(table(name, row)[col], "F"), row)
            for name, row in [(views.FEATURE, "FT-002"), ("L9-system-test-design.md", "ST-001"),
                              (views.OPERATE, "OT-004"), (views.FEATURE, "NF-002"), (views.BOUNDARY, "NF-002")]:
                self.assertIn(at, docs.ids(table(name, row)[-1], "AT"), row)
            packet = json.loads(cli("--packet", at))
            self.assertEqual(set(packet), {"trial", "action"})
            self.assertEqual(packet["action"], case["action"])
            self.assertNotIn(case["expect"], packet["action"])
            cli("--write")
            assert_snapshot(generated)
            source.write_text("{", encoding="utf-8")
            invalid = snapshot()
            self.assertIn("F-010", cli("--feature", "F-010"))
            self.assertIn(key, cli("--feature", key, reject=True))
            self.assertIn(key, cli(reject=True))
            self.assertIn(key, cli("--write", reject=True))
            assert_snapshot(invalid)
            source.unlink()
            cli("--write")
            cli()
            assert_snapshot(before)

    def test_one_change_many_views_without_changing_observer_action(self):
        self.case["expect"] += " 反例テスト用"
        f = next(f for f in self.data["changes"] if f["id"] == "F-008")
        f["requirement"] += " 要件テスト用"
        f["design"] += " 設計テスト用"
        f["respond"] += " 復旧テスト用"
        output = self.build()
        for path in [docs.BASE / views.ACCEPT, docs.ROOT / "ACCEPTANCE.md"]:
            self.assertIn("反例テスト用", output[path])
        for path in [docs.BASE / views.FEATURE, docs.ROOT / "REQUIREMENTS.md"]:
            self.assertIn("要件テスト用", output[path])
        self.assertIn("設計テスト用", output[docs.BASE / views.BOUNDARY])
        self.assertIn("復旧テスト用", output[views.INDEX])
        self.assertNotIn("テスト用", views.packet(self.data, "AT-09")["action"])

    def test_packet_for_every_case(self):
        trials = set()
        for f in self.data["changes"]:
            for case in f["cases"]:
                packet = views.packet(self.data, case["id"])
                self.assertEqual(set(packet), {"trial", "action"})
                self.assertRegex(packet["trial"], r"^[a-f0-9]{32}$")
                self.assertNotIn(packet["trial"], trials)
                trials.add(packet["trial"])
                self.assertEqual(packet["action"], case["action"])
                self.assertNotIn(case["expect"], packet["action"])
        with self.assertRaisesRegex(ValueError, "unknown case"):
            views.packet(self.data, "AT-999")

    def test_missing_quality_cannot_be_replaced_by_old_table(self):
        self.data["quality"].pop(0)
        with self.assertRaisesRegex(ValueError, "quality source differs|unknown NF-001"):
            self.build()

    def test_missing_outcome_and_observation(self):
        for key in ("action", "expect", "observe", "diagnose"):
            with self.subTest(field=key), patch.dict(self.case, {key: "  "}):
                with self.assertRaisesRegex(ValueError, "invalid " + key):
                    self.build()

    def test_duplicate_id(self):
        self.case["id"] = "AT-01"
        with self.assertRaisesRegex(ValueError, "duplicate AT-01"):
            self.build()

    def test_stage_is_an_acceptance_scope_not_a_workflow_step(self):
        cases = {c["id"]: c for f in self.data["changes"] for c in f["cases"]}
        for at, wrong in [("AT-01", "B"), ("AT-01", "未定義の工程"), ("AT-01", "Micro"),
                          ("AT-19", "D"), ("AT-16", "終了判断"), ("AT-22", "販売"), ("AT-37", "移行")]:
            with self.subTest(at=at, wrong=wrong), patch.dict(cases[at], stage=wrong):
                with self.assertRaisesRegex(ValueError, at + " .*expected acceptance stage"):
                    self.build()

    def test_case_under_wrong_l12_heading_cannot_be_regenerated(self):
        changed = docs.load_docs()
        lines = changed[views.ACCEPT].splitlines()
        row = next(line for line in lines if line.startswith("| AT-01 |") and line.count("|") == 7)
        lines.remove(row)
        pos = next(i for i, line in enumerate(lines) if line.startswith("| AT-04 |"))
        lines.insert(pos, row.replace("| AT-01 |", "|  AT-01  |"))
        changed[views.ACCEPT] = "\n".join(lines) + "\n"
        before = changed.copy()
        with self.assertRaisesRegex(ValueError, "AT-01 wrong L12 section B .*expected A "):
            views.project(self.data, changed)
        self.assertEqual(changed, before)

    def test_stage_override_must_belong_to_its_area(self):
        feature = next(f for f in self.data["changes"] if f["id"] == "F-001")
        feature["links"]["stage"] = "終了判断"
        with self.assertRaisesRegex(ValueError, "invalid stage for area"):
            views.validate(self.data)

    def test_reject_results_inside_plan(self):
        self.case["passed"] = True
        with self.assertRaisesRegex(ValueError, "expected fields"):
            self.build()

    def test_no_oracle_as_action(self):
        self.case["action"] += self.case["expect"]
        with self.assertRaisesRegex(ValueError, "expected result in action"):
            self.build()

    def test_missing_operational_test(self):
        doc = docs.load_docs()[views.OPERATE]
        with self.assertRaisesRegex(ValueError, "AT-09 no operational test"):
            views.operational_links(self.data, doc.replace("、AT-09、AT-10", "、AT-10"))

    def test_removal_includes_transitive_dependents_without_inferring_from_shared_tests(self):
        data, _, trace, ops = docs.checked_design()
        features = {f["id"]: f for f in data["changes"]}
        for f in features.values():
            f["depends_on"] = []
        features["F-010"]["depends_on"] = ["F-008"]
        features["F-008"]["depends_on"] = ["F-030"]
        result = docs.removal_preview(data, trace, ops, ["F-030"])
        self.assertEqual(result["blocked_dependents"], ["F-008", "F-010"])
        self.assertEqual(list(result["impact"]), ["F-030"])

    def test_unknown_quality_reference(self):
        doc = docs.load_docs()[views.OPERATE]
        with self.assertRaisesRegex(ValueError, "OT-002 unknown operational scope"):
            views.operational_links(self.data, doc.replace("R-002、NR-001", "R-002、NR-999"))

    def test_feature_group_is_refreshed_without_renumbering(self):
        original = docs.load_docs()
        changed = original.copy()
        changed[views.FEATURE] = original[views.FEATURE].replace(
            "| FT-001 | 自己開発 | F-001、F-002、F-003", "| FT-001 | 自己開発 | F-001、F-002")
        self.assertNotEqual(changed, original)
        views.project(self.data, changed)
        self.assertEqual(changed, original)

    def test_wrong_need(self):
        doc = docs.load_docs()[views.OPERATE]
        with self.assertRaisesRegex(ValueError, "no operational test for R-004"):
            views.operational_links(self.data, doc.replace("R-004、NR-001", "R-001、NR-001"))

    def test_missing_feedback(self):
        self.data["changes"][0]["respond"] = ""
        with self.assertRaisesRegex(ValueError, "invalid respond"):
            self.build()

    def test_duplicate_json_key(self):
        with self.assertRaisesRegex(ValueError, "duplicate key"):
            json.loads('{"check":"A","check":"B"}', object_pairs_hook=views.unique)


if __name__ == "__main__":
    unittest.main()
