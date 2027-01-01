"""Tests for pure-function design verification entry points (Issue #141 PR A)."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
for _p in (str(ROOT / "tools"), str(HERE)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import cycle
import design_verify
import engine
import verify_focus


TICKET_KEYS = {
    "focus_id", "pack", "target", "revision",
    "phase", "action", "observe", "expectation_pending",
}
GRADING_KEYS = {
    "focus_id", "pack", "target", "revision",
    "phase", "expect", "expectation_pending",
}


class DesignVerifyPlanTests(unittest.TestCase):
    def test_rejects_uncompiled_and_invalid_plans(self):
        bad_plans = [
            None,
            "derive",
            ["derive"],
            {},
            {"profile": "Standard", "risks": ["component"]},
            {"groups": [["derive"]]},
            {"steps": "derive"},
            {"steps": {"derive": {}}},
            {"steps": [123]},
            {"steps": [""]},
            {"steps": [{"other": "derive"}]},
            {"steps": [{"id": ""}]},
            {"steps": [{"phase": 1}]},
            {"steps": [{"name": None}]},
        ]
        for bad in bad_plans:
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(ValueError, "uncompiled or invalid plan"):
                    design_verify.selected_phases(bad)

    def test_extracts_ordered_unique_phases_from_strings_and_dicts(self):
        plan = {
            "steps": [
                "scope",
                {"id": "derive"},
                "spec",
                {"phase": "simulate"},
                "derive",
                {"name": "incident"},
                {"id": "simulate"},
                "build",
            ]
        }
        self.assertEqual(
            design_verify.selected_phases(plan),
            ["derive", "simulate", "incident"],
        )

    def test_unselected_plan_skips_without_loading_design_cycle_or_json(self):
        script = (
            "import builtins, json, sys\n"
            f"sys.path.insert(0, {str(ROOT / 'tools')!r})\n"
            "import design_verify\n"
            "orig_open = builtins.open\n"
            "opened = []\n"
            "def spy_open(file, *a, **kw):\n"
            "    opened.append(str(file))\n"
            "    return orig_open(file, *a, **kw)\n"
            "builtins.open = spy_open\n"
            "res = design_verify.run_selected({'steps': ['scope', 'build']}, input_path='C:/does-not-exist/pack.json')\n"
            "loaded = [k for k in sys.modules if k.startswith('modules.design_cycle') or k in ('cycle', 'engine', 'verify_focus')]\n"
            "print(json.dumps({'res': res, 'loaded': loaded, 'opened': [p for p in opened if p.endswith('.json')]}))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", script],
            capture_output=True,
            text=True,
            check=True,
        )
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["loaded"], [])
        self.assertEqual(payload["opened"], [])
        self.assertEqual(payload["res"], {
            "status": "skipped",
            "reason": "no_design_verify_phase_selected",
            "selected_phases": [],
            "loaded_design_cycle": False,
            "tickets": [],
            "grading": [],
        })

    def test_requires_exactly_one_of_pack_or_input_path(self):
        plan = {"steps": ["simulate"]}
        with self.assertRaises(ValueError):
            design_verify.run_selected(plan)
        with self.assertRaises(ValueError):
            design_verify.run_selected(plan, pack="cms", input_path="x.json")

    def test_works_with_only_tools_on_sys_path(self):
        script = (
            "import json, sys\n"
            f"sys.path = [{str(ROOT / 'tools')!r}, *[p for p in sys.path if 'UNHARNESS' not in p]]\n"
            "import design_verify\n"
            "res = design_verify.run_selected({'steps': ['derive']}, pack='cms')\n"
            "print(json.dumps({'status': res['status'], 'executed': res['executed'], 'approved': res['approved'], 'authorized': res['authorized']}))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", script],
            capture_output=True,
            text=True,
            check=True,
        )
        payload = json.loads(proc.stdout)
        self.assertEqual(payload, {
            "status": "ok",
            "executed": ["derive"],
            "approved": False,
            "authorized": False,
        })


class VerifyFocusBehaviorTests(unittest.TestCase):
    def _write_pack(self, tmpdir, data):
        path = Path(tmpdir) / "custom.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def test_runs_only_selected_simulate_phase(self):
        import derived_tests
        import incident_lookup

        with patch.object(cycle, "simulate", wraps=cycle.simulate) as sim_spy, \
             patch.object(incident_lookup, "lookup", side_effect=AssertionError("incident must not run")), \
             patch.object(derived_tests, "derive", side_effect=AssertionError("derive must not run")):
            res = design_verify.run_selected({"steps": ["simulate"]}, pack="cms")

        self.assertEqual(sim_spy.call_count, 1)
        self.assertEqual(res["executed"], ["simulate"])
        self.assertEqual(res["tickets"], [])
        self.assertEqual(res["grading"], [])
        self.assertIs(res["approved"], False)
        self.assertIs(res["authorized"], False)

    def test_runs_only_selected_derive_phase_and_separates_tickets_from_grading(self):
        import incident_lookup

        with patch.object(cycle, "simulate", side_effect=AssertionError("simulate must not run")), \
             patch.object(incident_lookup, "lookup", side_effect=AssertionError("incident must not run")):
            res = design_verify.run_selected({"steps": ["derive"]}, pack="cms")

        self.assertEqual(res["executed"], ["derive"])
        self.assertTrue(res["tickets"])
        self.assertEqual(len(res["tickets"]), len(res["grading"]))
        for ticket, grade in zip(res["tickets"], res["grading"]):
            self.assertEqual(set(ticket.keys()), TICKET_KEYS)
            self.assertNotIn("expect", ticket)
            self.assertEqual(set(grade.keys()), GRADING_KEYS)
            self.assertEqual(ticket["focus_id"], grade["focus_id"])
            self.assertTrue(ticket["focus_id"].startswith("focus-"))
            self.assertEqual(len(ticket["focus_id"]), len("focus-") + 16)
            self.assertIs(ticket["expectation_pending"], not bool(grade["expect"]))
            self.assertIs(ticket["expectation_pending"], grade["expectation_pending"])

    def test_rejects_mismatch_between_selected_phases_and_cartridge_plan(self):
        pack = deepcopy(engine.load_cartridge("cms"))
        pack["plan"]["risks"] = []
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_pack(tmp, pack)
            with self.assertRaisesRegex(ValueError, "selected phases mismatch cartridge plan"):
                design_verify.run_selected({"steps": ["simulate"]}, input_path=path)

    def test_pending_expectation_and_no_substring_rejection(self):
        items = [
            {
                "tag": "q1",
                "action": "step 1: trigger retry once",
                "observe": "count log",
                "expect": "1",
            },
            {
                "tag": "q2",
                "action": "check undecided behavior",
                "observe": "raw output",
                "expect": "",
            },
        ]
        tickets, grading = verify_focus.split_focus_items(
            items, pack_id="demo", target="svc", revision=3
        )
        self.assertEqual(len(tickets), 2)
        self.assertIs(tickets[0]["expectation_pending"], False)
        self.assertEqual(grading[0]["expect"], "1")
        self.assertNotIn("expect", tickets[0])
        self.assertIs(tickets[1]["expectation_pending"], True)
        self.assertEqual(grading[1]["expect"], "")

    def test_deterministic_id_changes_with_content_and_rejects_conflicting_duplicate(self):
        base = {"tag": "withdraw", "action": "revoke one", "observe": "rows", "expect": "0"}
        t1, _ = verify_focus.split_focus_items([base], pack_id="cms", target="a", revision=1)
        t2, _ = verify_focus.split_focus_items([base], pack_id="cms", target="a", revision=1)
        self.assertEqual(t1[0]["focus_id"], t2[0]["focus_id"])

        for field, value in (
            ("pack_id", "other"),
            ("target", "b"),
            ("revision", 2),
        ):
            kw = {"pack_id": "cms", "target": "a", "revision": 1}
            kw[field] = value
            tx, _ = verify_focus.split_focus_items([base], **kw)
            self.assertNotEqual(t1[0]["focus_id"], tx[0]["focus_id"])

        for key, value in (("tag", "other"), ("action", "revoke two"), ("observe", "logs")):
            mutated = {**base, key: value}
            tx, _ = verify_focus.split_focus_items([mutated], pack_id="cms", target="a", revision=1)
            self.assertNotEqual(t1[0]["focus_id"], tx[0]["focus_id"])

        conflicting = {**base, "expect": "1"}
        with self.assertRaisesRegex(ValueError, "duplicate focus id with differing content"):
            verify_focus.split_focus_items([base, conflicting], pack_id="cms", target="a", revision=1)


if __name__ == "__main__":
    unittest.main()
