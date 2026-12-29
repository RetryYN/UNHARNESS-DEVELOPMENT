"""Engineering references are scoped prompts, never execution evidence."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from design_views import DESIGN, read
from precedents import CATALOG, leads
from process_plan import compile_plan, traces

EXAMPLE = DESIGN / "examples/upstream.json"
SMALL = dict(project="局所変更", reason="表示の修正", profile="Micro", risks=[], features=["F-010"])


class Precedents(unittest.TestCase):
    def test_opt_in_does_not_expand_a_plan(self):
        with patch("precedents.read", side_effect=AssertionError("not needed")):
            minimal = compile_plan(SMALL)
            self.assertEqual(compile_plan(dict(SMALL, precedents=False)), minimal)
            self.assertEqual(compile_plan(dict(SMALL, features=[], precedents=True))["precedents"], [])
        selected = compile_plan(dict(SMALL, precedents=True))
        self.assertTrue(selected.pop("precedents"))
        self.assertEqual(selected, minimal)
        self.assertEqual((len(minimal["groups"]), len(minimal["steps"])), (3, 8))
        with self.assertRaisesRegex(ValueError, "boolean"):
            compile_plan(dict(SMALL, precedents="false"))

    def test_dependencies_stay_in_regression_without_inflating_research(self):
        plan = compile_plan(read(EXAMPLE))
        self.assertEqual(plan["features"]["F-009"]["scope"], "dependency")
        self.assertIn("F-009", plan["parts"][1]["scope"])
        self.assertEqual({r["id"]: r["cases"] for r in plan["precedents"]},
                         {"handoff": {"AT-46": "F-037"}, "hidden-inputs": {"AT-55": "F-031"},
                          "watch-gap": {"AT-55": "F-031"}})
        self.assertTrue(all(r["status"] == "unverified" for r in plan["precedents"]))
        self.assertNotIn("component", plan["risks"])
        self.assertEqual(plan["regression"], "required")

    def test_catalogue_points_to_real_cases_and_documented_fixed_revisions(self):
        features = traces([p.stem for p in sorted((DESIGN / "features").glob("F-*.json"))])
        raw, rows = read(CATALOG), leads(features)
        self.assertEqual([(r["id"], list(r["cases"])) for r in rows],
                         [(r["id"], r["cases"]) for r in raw])
        sources = {url for r in rows for url in r["sources"]}
        comparison = "\n".join((DESIGN / name).read_text(encoding="utf-8") for name in
                                ("nvidia-agents.md", "nvidia-compute.md", "nvidia-evaluation.md", "industry-oss.md"))
        for url in sources:
            self.assertIn(url, comparison)

    def test_reject_duplicate_or_unpinned_source_and_do_not_supply_an_oracle(self):
        features = traces(["F-037"])
        row = next(x for x in read(CATALOG) if x["id"] == "handoff")
        for bad in [[row, row], [dict(row, sources=["https://github.com/o/r/blob/main/page"])],
                    [dict(row, expect="success")], [dict(row, action="")]]:
            with patch("precedents.read", return_value=bad), self.assertRaises(ValueError):
                leads(features)

    def test_blind_action_is_the_only_output_even_with_json(self):
        command = [sys.executable, "-B", str(Path(__file__).with_name("process_plan.py")),
                   str(EXAMPLE), "--json", "--observation"]
        a, b = [json.loads(subprocess.check_output(command + ["handoff"])) for _ in range(2)]
        self.assertEqual(a.keys(), {"trial", "action"})
        self.assertEqual(a["action"], b["action"])
        self.assertNotEqual(a["trial"], b["trial"])
        self.assertNotRegex(a["action"], r"https?://|NeMo|AT-\d|F-\d")
        unavailable = subprocess.run(command + ["skills"], capture_output=True)
        self.assertNotEqual(unavailable.returncode, 0)
        self.assertFalse(unavailable.stdout)
