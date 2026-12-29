"""Exercise project-specific process composition without running any project steps."""
import json
from contextlib import redirect_stdout
from io import StringIO
from itertools import combinations
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import design_views
from process_plan import CATALOG, compile_plan, display, read


def plan(profile="Micro", **options):
    config = {"project": "example", "reason": "既存の表示を局所修正", "profile": profile, "risks": []}
    return compile_plan({**config, **options})


class FeatureScope(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        for key in ("F-001", "F-008", "F-009", "F-010", "F-030"):
            path = design_views.FEATURES / (key + ".json")
            self.write(key, {**read(path), "depends_on": []})
        patcher = patch.object(design_views, "FEATURES", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, key, data):
        (self.root / (key + ".json")).write_text(json.dumps(data), encoding="utf-8")

    def depends(self, key, *parents):
        data = read(self.root / (key + ".json"))
        self.write(key, {**data, "depends_on": list(parents)})

    def test_unknown_stage_does_not_reach_plan(self):
        data = read(self.root / "F-001.json")
        data["cases"][0]["stage"] = "Micro"
        self.write("F-001", data)
        with self.assertRaisesRegex(ValueError, "acceptance stage"):
            plan(features=["F-001"])

    def test_parts_compare_only_their_own_prerequisites(self):
        self.depends("F-010", "F-008")
        self.depends("F-008", "F-030")
        item = {"feature": "F-010", "source": "OSS", "name": "reader", "ref": "v1", "basis": "standalone"}
        result = plan(features=["F-010", "F-001"], parts=[item, dict(item, feature="F-008", source="DEMOLEGACY")])
        first, second = result["parts"]
        self.assertEqual(list(first["scope"]), ["F-010", "F-008", "F-030"])
        self.assertEqual(list(second["scope"]), ["F-008", "F-030"])
        self.assertEqual(first["scope"]["F-030"], ["AT-39"])
        self.assertNotIn("#3", first["checks"])
        self.assertEqual(first["checks"], second["checks"])
        self.assertEqual(result["groups"], plan()["groups"])
        for change in ({"feature": "F-001"}, {"basis": "ut-d4"}, {"source": "unknown"},
                       {"source": "UT", "basis": "unknown"}, {"ref": ""}, {"passed": True}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "parts"):
                plan(features=["F-010"], parts=[dict(item, **change)])

    def test_candidate_trials_never_replace_required_dependency_tests(self):
        self.depends("F-010", "F-008")
        part = {"feature": "F-010", "source": "OSS", "name": "reader", "ref": "v1",
                "basis": "standalone", "method": "partial", "tests": ["AT-13"]}
        row, = plan(features=["F-010"], parts=[part])["parts"]
        self.assertEqual(row["tests"], ["AT-13"])
        self.assertIn("AT-09", row["scope"]["F-008"])
        for change in ({"tests": ["AT-09"]}, {"tests": []}, {"tests": ["AT-13", "AT-13"]},
                       {"tests": "AT-13"}, {"tests": [None]}, {"method": "transfer"},
                       {"method": None}, {"method": []}, {"admitted": True}, {"flow": []}):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "parts"):
                plan(features=["F-010"], parts=[dict(part, **change)])

    def test_part_deltas_keep_existing_plan_and_show_scoped_routes(self):
        routes = {"requirement": "spec", "design": "design", "incident": "simulate",
                  "candidate": "design", "excess": "spec", "future": "feedback"}
        part = dict(feature="F-008", source="OSS", name="例", ref="example@1",
                    method="behavior", basis="standalone", tests=["AT-10"])
        before = plan(features=["F-008"], parts=[part])
        for n, (kind, first) in enumerate(routes.items()):
            severity = ["Critical", "High", "Medium", "Low"][n % 4]
            change = dict(kind=kind, at="AT-10", finding="FND-008", severity=severity,
                          impact="再起動", next="実行IDを照合")
            after = plan(features=["F-008"], parts=[dict(part, deltas=[change])])
            with self.subTest(kind=kind):
                row, = after["parts"][0]["deltas"]
                self.assertEqual(row["returns"][0], first)
                self.assertEqual(row["missing"], [k for k in row["returns"] if k not in before["steps"]])
                self.assertNotIn("returns", change)
                self.assertEqual(after["mode"], "plan-only")
                for key in ("steps", "depends", "groups", "risks", "waves", "regression"):
                    self.assertEqual(after[key], before[key])
                with redirect_stdout(StringIO()) as out:
                    display(after)
                self.assertIn(f"FND-008  AT-10  {severity}", out.getvalue())
                if first == "design":
                    self.assertIn("計画外 design", out.getvalue())

    def test_reject_bad_delta_or_cross_feature_evidence(self):
        part = dict(feature="F-008", source="OSS", name="例", ref="example@1",
                    method="behavior", basis="standalone", tests=["AT-10"])
        row = dict(kind="incident", at="AT-10", finding="FND-008", severity="High",
                   impact="再起動", next="照合")
        query = dict(at="AT-09", claim="一度", counter="重複", target=["A", "v", "local"],
                     kind="observation", sources=["runner"], affects="test")
        for bad in (dict(at="AT-09"), dict(finding="FND-009"), dict(kind="approval"),
                    dict(severity="P0"), dict(question="foreign"), dict(question="wrong"),
                    dict(next=" "), dict(approved=True), dict(kind=[])):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "deltas"):
                plan(features=["F-008", "F-009"], parts=[dict(part, deltas=[{**row, **bad}])],
                     questions={"wrong": query})

    def test_unrelated_errors_do_not_change_the_plan(self):
        expected = plan(features=["F-010"])
        self.assertEqual(list(expected["features"]), ["F-010"])
        path = self.root / "F-030.json"
        typo = read(path)
        typo["cases"][0]["stage"] = "高速化X"
        for error in (json.dumps(typo), "{"):
            with self.subTest(error=error[:20]):
                self.depends("F-010")
                path.write_text(error, encoding="utf-8")
                with patch.object(design_views, "read", wraps=read) as reads:
                    self.assertEqual(plan(features=["F-010"]), expected)
                    self.assertNotIn(path, [call.args[0] for call in reads.call_args_list])
                with self.assertRaises(ValueError):
                    plan(features=["F-030"])
                self.depends("F-010", "F-030")
                with self.assertRaises(ValueError):
                    plan(features=["F-010"])

    def test_only_declared_dependencies_are_followed(self):
        self.depends("F-010", "F-008")
        self.depends("F-008", "F-030")
        # F-009 shares a requirement and area with F-008, but is not a prerequisite.
        (self.root / "F-009.json").write_text("{", encoding="utf-8")
        result = plan(features=["F-010"])
        features = result["features"]
        self.assertEqual(list(features), ["F-010", "F-008", "F-030"])
        self.assertEqual(features["F-010"]["scope"], "requested")
        self.assertEqual(features["F-010"]["depends_on"], ["F-008"])
        self.assertEqual(features["F-008"]["scope"], "dependency")
        self.assertEqual(features["F-030"]["scope"], "dependency")
        self.assertEqual(features["F-030"]["acceptance"], {"AT-39": "高速化"})
        with redirect_stdout(StringIO()) as output:
            display(result)
        self.assertIn("対象  R-002 → F-010", output.getvalue())
        self.assertIn("依存先  R-004 → F-008", output.getvalue())
        both = plan(features=["F-010", "F-030"])["features"]
        self.assertEqual(list(both), ["F-010", "F-030", "F-008"])
        self.assertEqual(both["F-030"]["scope"], "requested")

    def test_observer_uses_only_a_unique_valid_owner(self):
        (self.root / "F-030.json").write_text("{", encoding="utf-8")
        data = read(self.root / "F-010.json")
        data["cases"][0]["action"] = "変更中の操作"
        self.write("F-010", data)
        packet = design_views.scoped_packet("AT-13")
        self.assertEqual(set(packet), {"trial", "action"})
        self.assertEqual(packet["action"], "変更中の操作")
        with self.assertRaisesRegex(ValueError, "unknown case"):
            design_views.scoped_packet("AT-39")
        self.depends("F-010", "F-030")
        with self.assertRaisesRegex(ValueError, "F-030"):
            design_views.scoped_packet("AT-13")
        self.write("F-030", {**data, "id": "F-030"})
        with self.assertRaisesRegex(ValueError, "multiple owners"):
            design_views.scoped_packet("AT-13")

    def test_reuse_an_inline_finding_without_adding_a_dependency(self):
        consumer = read(self.root / "F-010.json")
        producer = read(self.root / "F-030.json")
        entry = {"id": "FND-99999", "source": "[履歴](L3-functional-requirements.md)",
                 "observation": "模擬記録", "decision": "保留", "next": "条件を確認"}
        producer["links"]["findings"].append(entry)
        producer["cases"][0]["stage"] = "調整中"
        consumer["links"]["findings"].append(entry["id"])
        self.write("F-010", consumer)
        self.write("F-030", producer)
        self.assertEqual(list(plan(features=["F-010"])["features"]), ["F-010"])
        entry["source"] = ""
        self.write("F-030", producer)
        with self.assertRaisesRegex(ValueError, entry["id"]):
            plan(features=["F-010"])

    def test_invalid_selected_catalog_references_and_filename(self):
        original = (self.root / "F-010.json").read_text(encoding="utf-8")
        for field, bad in [("id", "F-001"), ("interfaces", ["IF-99999"]), ("quality", ["NF-99999"]),
                           ("operations", ["OT-004"]), ("system", ["ST-99999"]),
                           ("depends_on", ["../F-001"])]:
            with self.subTest(field=field):
                item = json.loads(original)
                target, = (obj for obj in (item, item["links"], item["cases"][0])
                           if field in obj and (field != "id" or obj is item))
                target[field] = bad
                self.write("F-010", item)
                with self.assertRaises(ValueError):
                    plan(features=["F-010"])
                self.assertEqual(list(plan(features=["F-001"])["features"]), ["F-001"])

    def test_missing_or_cyclic_dependencies_only_block_their_dependents(self):
        self.depends("F-010", "F-008")
        self.depends("F-008", "F-030")
        for parent in ("F-999", "F-008"):
            with self.subTest(parent=parent):
                self.depends("F-030", parent)
                self.assertEqual(list(plan(features=["F-001"])["features"]), ["F-001"])
                with self.assertRaises(ValueError):
                    plan(features=["F-010"])


class ProcessPlan(unittest.TestCase):
    def test_shared_findings_do_not_expand_feature_reads(self):
        for name in ("resume", "existing-project", "capacity"):
            cfg = read(CATALOG.parent / "examples" / (name + ".json"))
            with self.subTest(name=name), patch.object(design_views, "read", wraps=read) as reads:
                selected = compile_plan(cfg)["features"]
                opened = [call.args[0].stem for call in reads.call_args_list
                          if call.args[0].parent == design_views.FEATURES]
                self.assertCountEqual(opened, selected.keys())

    def test_only_forecast_plans_require_the_forecast_definition(self):
        examples = CATALOG.parent / "examples"
        forecast = design_views.FEATURES / "F-032.json"

        def without_forecast(path):
            if path == forecast:
                raise FileNotFoundError(path)
            return read(path)

        with patch.object(design_views, "read", side_effect=without_forecast):
            for name in ("resume", "existing-project"):
                with self.subTest(name=name):
                    result = compile_plan(read(examples / (name + ".json")))
                    self.assertNotIn("F-032", result["features"])
            with self.assertRaisesRegex(ValueError, "F-032"):
                compile_plan(read(examples / "capacity.json"))

    def test_part_research_has_no_import_checklist_or_audit(self):
        item = {"feature": "F-023", "source": "OSS", "name": "Orca", "ref": "fixed",
                "basis": "standalone", "tests": ["AT-30"]}
        cfg = dict(features=["F-023"], parts=[dict(item, method=m)
                   for m in ("reference", "behavior", "reject")])
        result = plan(**cfg)
        self.assertEqual(result["groups"], plan()["groups"])
        self.assertNotIn("audit", result["steps"])
        for row in result["parts"]:
            self.assertEqual(row["checks"], {})
            self.assertEqual(row["tests"], ["AT-30"])
            self.assertEqual(row["scope"]["F-023"], ["AT-29", "AT-30"])
            self.assertEqual(row["flow"][-1]["id"], "decision")
            self.assertFalse({"prototype", "verify", "merge"} & {s["id"] for s in row["flow"]})
        self.assertEqual([len(row["flow"]) for row in result["parts"]], [3, 6, 2])
        direct = plan(features=["F-023"], parts=[dict(item, method="independent")])
        self.assertNotIn("component", direct["risks"])
        own, = direct["parts"]
        self.assertFalse({"acquire", "decompose"} & {s["id"] for s in own["flow"]})
        self.assertIn("元コードを含まない", own["action"])

    def test_adoption_methods_select_existing_steps_only(self):
        base = {"feature": "F-023", "source": "OSS", "name": "Orca", "ref": "fixed",
                "basis": "standalone"}
        for method in ("partial", "refactor", "dependency", "external"):
            with self.subTest(method=method):
                risks = []
                result = plan(features=["F-023"], risks=risks, parts=[
                    dict(base, method="behavior"), dict(base, method=method, tests=["AT-30"])])
                self.assertEqual(risks, [])
                self.assertEqual(result["risks"], ["component"])
                self.assertEqual(result["steps"], plan(risks=["component"])["steps"])
                self.assertEqual(result["mode"], "plan-only")
                self.assertNotIn("release", result["steps"])
                research, imported = result["parts"]
                self.assertEqual(research["checks"], {})
                self.assertEqual(research["tests"], ["AT-29", "AT-30"])
                self.assertNotIn("audit", [k for s in research["flow"] for k in s["steps"]])
                self.assertEqual(imported["tests"], ["AT-30"])
                self.assertEqual(list(imported["checks"]), ["#4", "#5", "#6", "#7", "#8", "#9"])
                stages = imported["flow"]
                self.assertEqual([s["id"] for s in stages], [
                    "scope", "search", "acquire", "decompose", "select", "prototype",
                    "verify", "decision", "merge"])
                self.assertTrue({"simulate", "incident", "derive", "integrate", "recovery"}
                                <= set(stages[6]["planned"]))
                self.assertIn("simulate", stages[4]["planned"])
                self.assertIn("audit", stages[7]["planned"])
                self.assertTrue(all(set(s["planned"]) <= result["steps"].keys() for s in stages))
        omit = {"simulate": "同一の版と条件で確認済み"}
        reduced = plan(features=["F-023"], risks=["component"], omit=omit,
                       parts=[dict(base, method="partial")])
        self.assertEqual(reduced["omitted"], omit)
        self.assertNotIn("simulate", reduced["parts"][0]["flow"][6]["planned"])
        self.assertIn("audit", reduced["steps"])
        with redirect_stdout(StringIO()) as output:
            display(reduced)
        self.assertIn("シミュレーションは計画外", output.getvalue())
        self.assertIn("比較する受入例  AT-29・AT-30", output.getvalue())

    def test_self_development_can_be_planned_without_ut(self):
        cfg = read(CATALOG.parent / "examples" / "self-development.json")
        initial = compile_plan(cfg)
        cfg["parts"] = [{"feature": feature, "source": source, "name": feature,
                         "ref": "test fixture", "basis": "standalone"}
                        for feature, source in zip(cfg["features"], ("native", "DEMOAPP", "DEMOLEGACY"))]
        result = compile_plan(cfg)
        self.assertEqual(len(result["parts"]), 3)
        self.assertTrue(all("#3" not in row["checks"] for row in result["parts"]))
        self.assertEqual(initial["steps"], result["steps"])
        self.assertTrue({"integrate", "observe", "audit", "recovery"} <= result["steps"].keys())
        self.assertEqual(result["regression"], "full")
        self.assertEqual(result["mode"], "plan-only")

    def test_only_the_ut_pack_candidate_needs_d4_evidence(self):
        cfg = read(CATALOG.parent / "examples" / "parts.json")
        sample = compile_plan(cfg)
        self.assertIn("audit", sample["steps"])
        self.assertEqual(sample["mode"], "plan-only")
        ordinary = compile_plan({k: v for k, v in cfg.items() if k != "parts"})
        self.assertEqual({k: v for k, v in sample.items() if k != "parts"}, ordinary)
        for row in sample["parts"]:
            self.assertFalse({"flow", "tests", "method", "action"} & row.keys())
            self.assertEqual(row["scope"], {"F-010": ["AT-13"]})
            self.assertEqual(list(row["checks"]), ["#4", "#5", "#6", "#7", "#8", "#9"])
        cfg["parts"][0].update(basis="ut-d4", ref="fixture-pack")
        result = compile_plan(cfg)
        self.assertIn("#3", result["parts"][0]["checks"])
        self.assertEqual(result["parts"][1], sample["parts"][1])
        with redirect_stdout(StringIO()) as output:
            display(result)
        self.assertEqual(output.getvalue().count("UT④-D"), 1)

    def test_example_files_and_change_specific_risk(self):
        script = Path(__file__).with_name("process_plan.py")
        for filename, extra, count in (("local", [], 3), ("local", ["--risk", "permissions"], 5),
                                       ("local", ["--feature", "F-010", "--feature", "F-003"], 3),
                                       ("connector", [], 13), ("connector", ["--risk", "release"], 15)):
            path = CATALOG.parent / "examples" / (filename + ".json")
            before = path.read_bytes()
            output = subprocess.check_output([sys.executable, "-B", str(script), str(path), "--json", *extra])
            result = json.loads(output)
            self.assertEqual(result["mode"], "plan-only")
            self.assertEqual(len(result["groups"]), count)
            self.assertEqual(path.read_bytes(), before)
            if "--feature" in extra:
                requested = [k for k, item in result["features"].items() if item["scope"] == "requested"]
                self.assertEqual(requested, ["F-010", "F-003"])
            if filename == "connector":
                self.assertEqual(result["features"]["F-003"]["acceptance"], {"AT-03": "A"})
                self.assertIn("test", result["depends"]["integrate"])
                self.assertIn("test", result["depends"]["audit"])
                # The original grouping is still valid, with new steps inserted once.
                self.assertEqual(result["groups"][2:5], [["simulate"], ["incident"], ["derive"]])

    def test_all_risk_subsets_preserve_dependencies_when_regrouped(self):
        catalog = read(CATALOG)
        risks = catalog["risks"]
        for profile in catalog["profiles"]:
            for length in range(len(risks) + 1):
                for selection in combinations(risks, length):
                    result = compile_plan({"project": "example", "reason": "依存順を比較",
                                           "profile": profile, "risks": list(selection)}, catalog)
                    flat = [k for group in result["groups"] for k in group]
                    self.assertCountEqual(flat, result["steps"].keys(), (profile, selection))
                    for k, before in result["depends"].items():
                        self.assertTrue(set(before) <= set(flat[:flat.index(k)]), (profile, selection, k))
                    for risk in selection:
                        self.assertTrue(set(risks[risk]) <= result["steps"].keys())
                    if "audit" in flat:
                        self.assertTrue({"test", "integrate"} <= set(result["depends"]["audit"]))
                    if "release" in flat or {"uncertain", "post_merge"}.intersection(selection):
                        self.assertEqual(result["regression"], "full")

    def test_profiles_keep_all_four_areas_and_independent_judgment(self):
        for profile, count in (("Micro", 3), ("Light", 5), ("Standard", 9), ("Advanced", 14), ("Full", 18)):
            with self.subTest(profile=profile):
                result = plan(profile)
                steps = result["steps"]
                self.assertEqual(len(result["groups"]), count)
                self.assertCountEqual([s for group in result["groups"] for s in group], steps.keys())
                self.assertEqual(len({s["area"] for s in steps.values()}), 4)
                self.assertTrue({"test", "observe"} <= set(result["depends"]["judge"]))
                self.assertNotEqual(steps["build"]["owner"], steps["judge"]["owner"])
                self.assertNotEqual(steps["spec"]["owner"], steps["observe"]["owner"])
                for step in steps.values():
                    self.assertTrue(all(step[k] for k in ("input", "output", "owner", "done", "back")))
                    self.assertTrue(set(step["back"].values()) <= steps.keys())

    def test_risks_add_transitive_requirements_to_small_changes(self):
        self.assertEqual(plan()["regression"], "required")
        self.assertNotIn("design", plan()["steps"])
        rights = plan(risks=["permissions"])
        self.assertTrue({"design", "recovery"} <= rights["steps"].keys())
        self.assertIn("recovery", rights["depends"]["judge"])
        component = plan(risks=["component"], features=["F-003"])
        self.assertIn("integrate", component["depends"]["audit"])
        self.assertIn("design", component["depends"]["integrate"])
        self.assertIn("audit", component["depends"]["judge"])
        self.assertIn("recovery", component["steps"])
        self.assertNotIn("release", component["steps"])

    def test_regression_and_release(self):
        for risk in ("uncertain", "post_merge", "release"):
            with self.subTest(risk=risk):
                self.assertEqual(plan(risks=[risk])["regression"], "full")
        self.assertEqual(plan("Full")["regression"], "full")
        self.assertEqual(plan(add=["release"])["regression"], "full")
        self.assertNotIn("audit", plan(risks=["release"])["steps"])
        deps = plan(risks=["release", "component"])["depends"]
        self.assertTrue({"audit", "recovery"} <= set(deps["judge"]))
        self.assertIn("judge", deps["release"])
        self.assertIn("release", deps["monitor"])
        self.assertNotIn("monitor", deps["feedback"])

    def test_add_omit_and_regroup_are_local_to_one_plan(self):
        groups = [["scope", "spec"], ["design", "red", "build"],
                  ["test", "integrate", "observe"], ["judge", "feedback"]]
        result = plan("Standard", add=["integrate"], omit={"research": "同版の調査を再利用",
                                                          "derive": "同版の試験仕様を再利用"}, groups=groups)
        self.assertEqual(result["groups"], groups)
        self.assertNotIn("research", result["steps"])
        self.assertIn("integrate", result["depends"]["judge"])
        self.assertIn("research", plan("Standard")["depends"]["spec"])
        self.assertIn("design", plan(add=["integrate"])["steps"])

    def test_design_steps_are_individually_selectable_before_red(self):
        optional = ["simulate", "incident", "derive"]
        self.assertEqual(set(optional) & plan("Standard")["steps"].keys(), {"derive"})
        for count in range(4):
            for chosen in combinations(optional, count):
                result = plan(add=list(reversed(chosen)))
                self.assertEqual(set(optional) & result["steps"].keys(), set(chosen))
                self.assertEqual("design" in result["steps"], bool(chosen))
                if chosen:
                    chain = ["design", *chosen, "red"]
                    for left, right in zip(chain, chain[1:]):
                        self.assertIn(left, result["depends"][right])
                        self.assertTrue(result["steps"][left]["area"].startswith("①"))
                self.assertNotIn("research", result["steps"])
        with self.assertRaisesRegex(ValueError, "cycle"):
            plan(add=optional, after={"simulate": ["red"]})

    def test_risk_suggestions_do_not_become_new_gates(self):
        optional = {"simulate", "incident", "derive"}
        for risk in ("component", "uncertain"):
            selected = plan(risks=[risk])
            for key in optional:
                self.assertIn("suggest:" + risk, selected["selected_by"][key])
            reduced = plan(risks=[risk], omit={key: "同版で同じ条件を確認済み" for key in optional})
            self.assertEqual(selected["steps"].keys() - reduced["steps"].keys(), optional)
            self.assertEqual(selected["regression"], reduced["regression"])
        with self.assertRaisesRegex(ValueError, "cannot omit"):
            plan(risks=["component"], add=["simulate"], omit={"simulate": "既存実績を利用"})
        with self.assertRaisesRegex(ValueError, "cannot omit"):
            plan(risks=["component"], omit={"audit": "既存実績を利用"})

    def test_full_profile_has_18_unique_steps_with_four_pyramid_owners(self):
        result = plan("Full")
        self.assertEqual(list(result["steps"]), [
            "scope", "research", "spec", "design", "simulate", "incident", "derive",
            "red", "build", "test", "integrate", "observe", "audit", "judge",
            "recovery", "release", "monitor", "feedback"])
        self.assertEqual("".join(s["area"][0] for s in result["steps"].values()),
                         "①" * 7 + "②" * 4 + "③" * 3 + "④" * 4)
        catalog = read(CATALOG)
        for key, value in (("derive", ["unknown"]), ("missing", ["component"])):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "unknown"):
                compile_plan({"profile": "Micro", "project": "a", "reason": "b", "risks": []},
                             {**catalog, "suggest": {key: value}})

    def test_parallel_work_can_be_serialized_without_removing_dependencies(self):
        deps = plan()["depends"]
        self.assertNotIn("observe", deps["test"])
        self.assertNotIn("test", deps["observe"])
        deps = plan(after={"observe": ["test"]})["depends"]
        self.assertTrue({"build", "test"} <= set(deps["observe"]))
        self.assertNotIn("test", plan()["depends"]["observe"])

    def test_invalid_plans_are_rejected(self):
        core = ["scope", "spec", "red", "build", "test", "observe", "judge", "feedback"]
        for options in ({"profile": "unknown"}, {"project": " "}, {"reason": ""},
                        {"risks": ["unknown"]}, {"add": ["unknown"]},
                        {"groups": [core[:-1]]}, {"groups": [core, ["test"]]},
                        {"omit": {"judge": "省略"}}, {"profile": "Standard", "omit": {"research": " "}},
                        {"risks": ["permissions"], "omit": {"recovery": "省略"}},
                        {"risks": ["component"], "omit": {"audit": "省略"}},
                        {"risks": ["component"], "after": {"test": ["audit"]}},
                        {"features": ["F-999"]}, {"features": ["F-010", "F-010"]},
                        {"features": "F-010"}, {"features": [None]}, {"features": ["../F-010"]},
                        {"profile": "Advanced", "omit": {"design": "結合試験は残す"}},
                        {"after": {"scope": ["judge"]}}, {"after": {"test": ["unknown"]}}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                plan(**options)

    def test_cycle_in_component_definitions_is_not_a_return_path(self):
        path = Path(__file__).resolve().parents[1] / "docs/design/process.json"
        catalog = json.loads(path.read_text(encoding="utf-8"))
        catalog["components"]["scope"]["needs"] = ["judge"]
        with self.assertRaises(ValueError):
            compile_plan({"project": "example", "reason": "循環の検査", "profile": "Micro", "risks": []},
                         catalog=catalog)


class ResearchPlan(unittest.TestCase):
    def setUp(self):
        self.config = read(CATALOG.parent / "examples/questions.json")
        self.question = self.config["questions"]["cap"]

    def test_out_of_scope_questions_and_invalid_conditions(self):
        for change in ({"at": "AT-55"}, {"affects": "release"}, {"kind": "blog"},
                       {"sources": ["same", "same"]}, {"sources": []}, {"target": ["r1"]},
                       {"counter": self.question["claim"]}, {"measure": {"unit": "turn"}},
                       {"complete": True}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                compile_plan(dict(self.config, questions={"cap": dict(self.question, **change)}))

    def test_question_does_not_schedule_or_approve_work(self):
        submitted = compile_plan(self.config)
        original = compile_plan({k: v for k, v in self.config.items() if k != "questions"})
        self.assertEqual(submitted.pop("questions"), self.config["questions"])
        self.assertEqual(original, submitted)

    def test_unplanned_part_stages_are_visible(self):
        config = read(CATALOG.parent / "examples/upstream.json")
        config.update(profile="Micro", add=[])
        result = compile_plan(config)
        with redirect_stdout(StringIO()) as stream:
            display(result)
        for stage in ("探索", "固定版取得", "分解"):
            self.assertIn(stage + "（計画外", stream.getvalue())


if __name__ == "__main__":
    unittest.main()
