"""End-to-end: keep manually fixed requirements apart from model-derived expectations."""
from copy import deepcopy
from itertools import combinations
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import cycle
from engine import load_cartridge, HERE, read

TEMPLATE = HERE.parents[1] / "docs/design/cartridge.template.json"


class Cycle(unittest.TestCase):
    def test_frozen_requirements_and_model_results(self):
        rows = cycle.collect(["unharness", "cms", "media"])
        self.assertEqual(cycle.outcome(rows), 0, rows["errors"])
        self.assertEqual([p["derived"]["passed"] for p in rows["items"]], [264, 261, 264])
        for p in rows["items"]:
            self.assertEqual(p["executed"], ["simulate", "incident", "derive"])
            self.assertEqual(len(p["plan"]["steps"]), 16)
            self.assertEqual(p["state"], "checked")
            self.assertTrue(p["derived"]["red"]["examplesDetected"])
            self.assertTrue(p["derived"]["red"]["detected"])
            self.assertEqual(p["probe"]["status"], "unverified")
            self.assertTrue(all(t["execution"] == "pending" and t["action"] and t["observe"]
                                for t in p["focus"]))
            self.assertTrue(any(t["status"] == "unmatched" for t in p["focus"]))
            self.assertTrue(any(t["status"] == "uncovered" for t in p["focus"]))
            self.assertEqual(p["plan"]["mode"], "plan-only")
        harness = rows["items"][0]
        self.assertEqual(harness["derived"]["red"]["exampleFailures"], ["F-026/AT-33 親の終了が未確認"])
        self.assertEqual([r["status"] for r in harness["incident"]["forward"] if r["tag"] == "retry"],
                         ["partial"])
        variants = harness["simulation"]["retry"]["cases"]
        self.assertEqual([variants[k]["post_dropped_mb"] for k in ("immediate", "spread")], [80, 40])

    def test_enterprise_examples_are_not_cause_matches_or_completed_trials(self):
        plain = cycle.collect(["unharness"])["items"][0]
        item = cycle.collect(["unharness"], precedents=True)["items"][0]
        self.assertNotIn("precedents", plain["incident"])
        for key in ("forward", "reverse"):
            self.assertEqual(item["incident"][key], plain["incident"][key])
        self.assertEqual(item["derived"], plain["derived"])
        self.assertEqual(item["probe"], plain["probe"])
        leads = item["incident"]["precedents"]
        self.assertEqual({k for lead in leads for k in lead["cases"]}, {"AT-32", "AT-33"})
        focus = [x for x in item["focus"] if x["status"] == "precedent"]
        self.assertEqual([x["tag"] for x in focus], [lead["id"] for lead in leads])
        self.assertTrue(all(x["execution"] == "undecided" and not x["expect"] and x["back"] == "spec"
                            for x in focus))

    def test_precedents_do_not_enable_unselected_phases(self):
        pack = load_cartridge("unharness")
        pack["plan"].update(profile="Micro", risks=[], precedents=True)
        item = cycle.run(pack)
        self.assertEqual(item["executed"], [])
        self.assertIsNone(item["incident"])
        pack["plan"]["add"] = ["simulate", "incident"]
        item = cycle.run(pack)
        self.assertTrue(item["incident"]["precedents"])
        self.assertIsNone(item["derived"])
        self.assertEqual(item["focus"], [])

    def test_refine_and_replay_without_changing_the_evidence_budget(self):
        pack = load_cartridge("media")
        before = deepcopy(pack)
        before["review"]["goal"]["schedule"] = "direct"
        a, b = cycle.run(before), cycle.run(pack)
        self.assertEqual(a["state"], "difference")
        self.assertEqual(a["feedback"][0]["step"], "design")
        self.assertEqual(b["state"], "checked")
        self.assertEqual(a["derived"], b["derived"])
        flows = b["simulation"]["flows"]
        self.assertEqual({v["total"] for v in flows}, {30})
        self.assertEqual([(v["dropped"],v["pending"]) for v in flows], [(6,0),(4,0),(12,0),(0,0),(0,0),(8,2)])
        for inputs in (pack["model"]["sources"], pack["paced"]):
            inputs.update(a=[0], b=[0])
        self.assertEqual(cycle.run(pack)["state"], "difference")

    def test_extra_example_must_resolve_and_can_detect_a_bad_contract(self):
        pack = load_cartridge("unharness")
        feature = cycle.load_scoped(["F-026"])[0]
        example = feature["cases"][0]["examples"][0]
        with patch.object(cycle, "load_scoped", return_value=[feature]):
            example["model"] = "missing"
            with self.assertRaisesRegex(ValueError, "missing acceptance examples"):
                cycle.run(pack)
            example["model"] = "unharness"
            example["expect"] = "ready"
            result = cycle.run(pack)
            self.assertEqual(result["state"], "difference")
            self.assertEqual(result["derived"]["mismatches"], [])
            self.assertEqual(result["feedback"][0]["step"], "spec")

    def test_moving_a_common_guard_to_only_one_path_cannot_pass(self):
        pack = load_cartridge("cms")
        pack["common"].remove("permission")
        pack["entries"]["編集画面"].append("permission")
        result = cycle.run(pack)
        self.assertEqual(result["derived"]["mismatches"], [])
        self.assertEqual(result["state"], "difference")
        self.assertIn({"key":"permission", "match":False}, result["guards"])

    def test_only_selected_stages_execute(self):
        for size in range(4):
            for subset in combinations(cycle.PHASES, size):
                pack = load_cartridge("unharness")
                pack["plan"].update(profile="Micro", risks=[], add=list(subset))
                pack["review"]["prior"] = {"id":pack["id"], "revision":pack["revision"],
                                          "source":"local trial", "signals":{"unknown":"記録未着"}}
                item = cycle.run(pack)
                self.assertEqual(item["executed"], list(subset))
                for step, key in zip(cycle.PHASES, ("simulation","incident","derived")):
                    self.assertEqual(bool(item[key]), step in subset)
                self.assertTrue(all(t["action"] for t in item["focus"]))
                if "incident" in subset and "simulate" not in subset:
                    self.assertEqual(item["incident"]["forward"][0]["status"], "unmatched")
                    pack["review"]["prior"]["revision"] -= 1
                    with self.assertRaisesRegex(ValueError,"same model and revision"):
                        cycle.run(pack)
                if not subset:
                    self.assertEqual(item["state"], "plan-only")

    def test_unresolved_requirement_survives_without_generating_tests(self):
        pack = read(TEMPLATE)
        for steps in (["simulate"], ["simulate", "incident"], ["incident"]):
            pack["plan"].update(profile="Micro", add=steps)
            pack["review"]["prior"] = {"id": pack["id"], "revision": pack["revision"],
                                      "source": "local", "signals": {"late": "訂正待ち"}}
            item = cycle.run(pack)
            self.assertEqual(item["executed"], steps)
            self.assertIsNone(item["derived"])
            self.assertEqual(item["focus"], [])
            self.assertEqual([r["action"] for r in item["feedback"] if r["step"] == "spec"],
                             [pack["review"]["questions"][0]["action"]])

    def test_release_remains_a_plan(self):
        rows = cycle.collect(["unharness"], risks=["release"])
        self.assertEqual(cycle.outcome(rows), 2)
        plan = rows["items"][0]["plan"]
        self.assertEqual(len(plan["steps"]), 18)
        self.assertEqual(plan["design"]["gaps"], ["operations"])
        self.assertNotIn("release", rows["items"][0]["executed"])

    def test_undecided_is_not_success_and_broken_neighbor_is_local(self):
        with TemporaryDirectory() as tmp:
            bad = Path(tmp)/"bad.json"
            bad.write_text('{"broken":true}', encoding="utf-8")
            rows = cycle.collect(inputs=[bad, TEMPLATE])
            self.assertEqual(cycle.outcome(rows), 2)
            self.assertEqual(list(rows["errors"]), [str(bad)])
            item, = rows["items"]
            self.assertEqual(item["derived"]["total"], 69)
            self.assertTrue(any(t["back"] == "spec" and not t["expect"] and t["execution"] == "undecided"
                                for t in item["focus"]))
            self.assertTrue(all(t["execution"] == ("pending" if t["expect"] else "undecided")
                                for t in item["focus"]))
            self.assertEqual(cycle.collect(inputs=[TEMPLATE])["items"], [item])

    def test_cli_template_roundtrip_and_html_escaping(self):
        with TemporaryDirectory() as tmp:
            fn, view = Path(tmp)/"design.json", Path(tmp)/"result.html"
            pack = read(TEMPLATE)
            pack["title"] = "</script><p>not markup"
            fn.write_text(json.dumps(pack), encoding="utf-8")
            args = [sys.executable, "-B", str(HERE/"cycle.py"), "--input", str(fn), "--json", "--html", str(view)]
            output = subprocess.check_output(args, text=True)
            self.assertEqual(json.loads(output)["items"][0]["title"], pack["title"])
            html = view.read_text(encoding="utf-8")
            self.assertNotIn(pack["title"], html)
            self.assertNotIn("/*CYCLE_DATA*/", html)
            self.assertNotEqual(subprocess.run(args, capture_output=True).returncode, 0)
            self.assertEqual(view.read_text(encoding="utf-8"), html)
