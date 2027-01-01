"""Tests for Issue #141: lazy entry, 5-state focus lifecycle, SQLite exclusivity, and receipt guards."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
if str(_HERE) not in sys.path:
    sys.path.append(str(_HERE))
if str(_REPO_ROOT / "tools") not in sys.path:
    sys.path.append(str(_REPO_ROOT / "tools"))

import design_verify  # noqa: E402
import verify_runner as vr  # noqa: E402

TEMPLATE = _REPO_ROOT / "docs" / "design" / "cartridge.template.json"


def _sample_focus() -> list[dict]:
    return [
        {
            "id": "demo/v1/focus-01",
            "tag": "late",
            "status": "open",
            "action": "旧版の再送を行う",
            "expect": "新版の結果が変わらない",
            "observe": "受け手の版と確定回数",
            "back": "observe",
        },
        {
            "id": "demo/v1/focus-02",
            "tag": "unknown-policy",
            "status": "open",
            "action": "締め後の訂正を送る",
            "expect": "",
            "observe": "締切時刻と訂正処理の記録",
            "back": "spec",
        },
        {
            "id": "demo/v1/focus-03",
            "tag": "retry",
            "status": "partial",
            "action": "復旧後に再送する",
            "expect": "二重確定が起きない",
            "observe": "再送回数と確定回数",
            "back": "observe",
        },
    ]


_CONCURRENT_START_SCRIPT = """
import json, sys, time
from pathlib import Path

repo_root = sys.argv[1]
db_path = Path(sys.argv[2])
test_id = sys.argv[3]
run_id = sys.argv[4]
barrier_file = Path(sys.argv[5])
ready_file = Path(sys.argv[6])

sys.path.append(repo_root)
from modules.design_cycle import verify_runner as vr

ready_file.write_text("ready", encoding="utf-8")
deadline = time.monotonic() + 5.0
while not barrier_file.exists() and time.monotonic() < deadline:
    time.sleep(0.005)

ledger = vr.VerifyLedger.open_sqlite(db_path)
res = ledger.start(test_id, run_id=run_id, worker=run_id)
print(json.dumps({"outcome": res["outcome"], "test_id": test_id, "run_id": res.get("run_id")}))
"""


class TestLazyEntryAndImports(unittest.TestCase):
    def test_unselected_plan_never_imports_design_cycle(self):
        script = (
            "import json, sys\n"
            f"repo_root = {str(_REPO_ROOT)!r}\n"
            f"tools_dir = {str(_REPO_ROOT / 'tools')!r}\n"
            "sys.path = [tools_dir] + [p for p in sys.path if p != repo_root and p != '']\n"
            "import design_verify\n"
            "res = design_verify.run_selected({'steps': ['scope', 'spec', 'build', 'test', 'observe']})\n"
            "loaded = [m for m in sys.modules if m == 'modules.design_cycle' or m.startswith('modules.design_cycle.')]\n"
            "print(json.dumps({'res': res, 'loaded': loaded}))\n"
        )
        out = subprocess.check_output([sys.executable, "-B", "-c", script], text=True)
        payload = json.loads(out)
        self.assertEqual(payload["res"]["status"], "skipped")
        self.assertEqual(payload["res"]["selected_phases"], [])
        self.assertFalse(payload["res"]["loaded_design_cycle"])
        self.assertEqual(payload["loaded"], [])

    def test_selected_plan_works_with_only_tools_on_sys_path(self):
        with TemporaryDirectory() as tmp:
            ledger_file = Path(tmp) / "ledger.db"
            script = (
                "import json, sys\n"
                f"tools_dir = {str(_REPO_ROOT / 'tools')!r}\n"
                "sys.path = [tools_dir] + [p for p in sys.path if 'site-packages' in p or 'lib' in p.lower() or 'DLLs' in p]\n"
                f"orig = list(sys.path)\n"
                "import design_verify\n"
                "res = design_verify.run_selected("
                f"{{'steps': ['derive']}}, input_path={str(TEMPLATE)!r}, "
                f"target='t', revision=1, ledger_path={str(ledger_file)!r})\n"
                "print(json.dumps({'status': res['status'], 'phases': res['selected_phases'], 'same_path': sys.path == orig}))\n"
            )
            out = subprocess.check_output([sys.executable, "-B", "-c", script], cwd=tmp, text=True)
            payload = json.loads(out)
            self.assertEqual(payload["status"], "executed")
            self.assertIn("derive", payload["phases"])
            self.assertTrue(payload["same_path"])

    def test_import_verify_runner_does_not_mutate_sys_path_or_hijack_cycle(self):
        script = (
            "import json, sys, types\n"
            f"sys.path.append({str(_REPO_ROOT)!r})\n"
            "fake = types.ModuleType('cycle')\n"
            "fake.MARKER = 'caller-cycle'\n"
            "sys.modules['cycle'] = fake\n"
            "before = list(sys.path)\n"
            "import modules.design_cycle.verify_runner as vr\n"
            "after = list(sys.path)\n"
            "print(json.dumps({'same_path': before == after, 'marker': sys.modules['cycle'].MARKER, 'has_class': hasattr(vr, 'VerifyLedger')}))\n"
        )
        out = subprocess.check_output([sys.executable, "-B", "-c", script], text=True)
        payload = json.loads(out)
        self.assertTrue(payload["same_path"])
        self.assertEqual(payload["marker"], "caller-cycle")
        self.assertTrue(payload["has_class"])

    def test_uncompiled_plan_rejected(self):
        with self.assertRaisesRegex(ValueError, "uncompiled plan"):
            design_verify.run_selected({"project": "p", "reason": "r", "profile": "Standard", "risks": []})
        with self.assertRaisesRegex(ValueError, "uncompiled plan"):
            design_verify.selected_phases({"profile": "Micro", "risks": ["release"]})

    def test_selected_plan_requires_explicit_pack_or_input(self):
        with self.assertRaisesRegex(ValueError, "exactly one of pack or input_path"):
            design_verify.run_selected({"steps": ["derive"]})
        with self.assertRaisesRegex(ValueError, "exactly one of pack or input_path"):
            design_verify.run_selected({"steps": ["derive"]}, pack="unharness", input_path=TEMPLATE)

    def test_selected_phases_and_template_execution(self):
        with TemporaryDirectory() as tmp:
            ledger_file = Path(tmp) / "ledger.json"
            result = design_verify.run_selected(
                {"groups": [["scope"], ["simulate", "derive"]]},
                input_path=TEMPLATE,
                target="template-target",
                revision=1,
                ledger_path=ledger_file,
                proposal_only=True,
            )
            self.assertEqual(result["status"], "executed")
            self.assertTrue(result["loaded_design_cycle"])
            self.assertTrue(ledger_file.is_file())
            self.assertFalse(result["approved"])
            self.assertFalse(result["authorized"])
            summary = result["summary"]
            self.assertGreater(summary["counts"][vr.STATE_EXPECTATION_PENDING], 0)
            self.assertEqual(summary["passed"], 0)
            self.assertGreater(summary["unresolved"], 0)
            self.assertGreater(len(result["handoff"]["to_spec"]), 0)
            for ticket in result["tickets"]:
                self.assertEqual(set(ticket.keys()), {"ticket_id", "target", "revision", "run_id", "action", "observe"})

    def test_cycle_plan_groups_omit_and_full_preserved(self):
        # Verify cartridge plan is NOT overwritten with Micro/add/risks.
        for pack_name in ("cms", "unharness", "media"):
            res = design_verify.run_selected({"steps": ["simulate", "derive"]}, pack=pack_name)
            self.assertEqual(res["status"], "executed")
            self.assertIn("derive", res["selected_phases"])

        # Build a Full cms cartridge and confirm incomplete state is preserved (not overwritten to checked).
        cms_path = _REPO_ROOT / "modules" / "design_cycle" / "packs" / "cms.json"
        cms_data = json.loads(cms_path.read_text(encoding="utf-8"))
        cms_data["plan"]["profile"] = "Full"
        with TemporaryDirectory() as tmp:
            custom_pack = Path(tmp) / "cms_full.json"
            custom_pack.write_text(json.dumps(cms_data, ensure_ascii=False), encoding="utf-8")
            res = design_verify.run_selected({"steps": ["simulate", "derive"]}, input_path=custom_pack)
            self.assertEqual(res["status"], "executed")
            self.assertEqual(res["state"], "incomplete")


class TestConcurrentSQLiteLedger(unittest.TestCase):
    def _run_pair(self, db_path: Path, id_a: str, run_a: str, id_b: str, run_b: str, tmp: Path):
        barrier = tmp / f"go-{run_a}-{run_b}"
        ready_a = tmp / f"ready-{run_a}"
        ready_b = tmp / f"ready-{run_b}"
        p_a = subprocess.Popen(
            [sys.executable, "-B", "-c", _CONCURRENT_START_SCRIPT, str(_REPO_ROOT), str(db_path), id_a, run_a, str(barrier), str(ready_a)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        p_b = subprocess.Popen(
            [sys.executable, "-B", "-c", _CONCURRENT_START_SCRIPT, str(_REPO_ROOT), str(db_path), id_b, run_b, str(barrier), str(ready_b)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        import time
        deadline = time.monotonic() + 5.0
        while not (ready_a.exists() and ready_b.exists()) and time.monotonic() < deadline:
            time.sleep(0.005)
        barrier.write_text("go", encoding="utf-8")
        out_a, err_a = p_a.communicate(timeout=15)
        out_b, err_b = p_b.communicate(timeout=15)
        self.assertEqual(p_a.returncode, 0, msg=err_a)
        self.assertEqual(p_b.returncode, 0, msg=err_b)
        return json.loads(out_a), json.loads(out_b)

    def test_same_item_concurrent_start_only_one_wins_8_rounds(self):
        for round_idx in range(8):
            with TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                db = tmp_path / "ledger.db"
                vr.VerifyLedger.open_sqlite(
                    db,
                    model_id="demo",
                    target="svc-a",
                    revision=1,
                    selected_phases=["derive"],
                    focus_items=_sample_focus()[:1],
                    proposal_only=False,
                )
                r_a, r_b = self._run_pair(db, "demo/v1/focus-01", f"r-{round_idx}-a", "demo/v1/focus-01", f"r-{round_idx}-b", tmp_path)
                outcomes = sorted([r_a["outcome"], r_b["outcome"]])
                self.assertEqual(outcomes, ["duplicate_launch", "started"], msg=f"round {round_idx}: {r_a}, {r_b}")
                reloaded = vr.VerifyLedger.load(db)
                self.assertEqual(reloaded.items["demo/v1/focus-01"]["launch_count"], 1)

    def test_different_items_concurrent_start_no_lost_updates_8_rounds(self):
        for round_idx in range(8):
            with TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                db = tmp_path / "ledger.db"
                vr.VerifyLedger.open_sqlite(
                    db,
                    model_id="demo",
                    target="svc-a",
                    revision=1,
                    selected_phases=["derive"],
                    focus_items=[_sample_focus()[0], _sample_focus()[2]],
                    proposal_only=False,
                )
                r_a, r_b = self._run_pair(db, "demo/v1/focus-01", f"d-{round_idx}-a", "demo/v1/focus-03", f"d-{round_idx}-b", tmp_path)
                self.assertEqual(r_a["outcome"], "started", msg=f"round {round_idx}: {r_a}")
                self.assertEqual(r_b["outcome"], "started", msg=f"round {round_idx}: {r_b}")
                reloaded = vr.VerifyLedger.load(db)
                self.assertEqual(reloaded.items["demo/v1/focus-01"]["state"], vr.STATE_RUNNING)
                self.assertEqual(reloaded.items["demo/v1/focus-03"]["state"], vr.STATE_RUNNING)

    def test_sqlite_rollback_on_failure_leaves_item_pending(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.db"
            vr.VerifyLedger.open_sqlite(
                db,
                model_id="demo",
                target="svc-a",
                revision=1,
                selected_phases=["derive"],
                focus_items=_sample_focus()[:1],
                proposal_only=False,
            )
            with patch.object(vr, "_canonical_json", side_effect=RuntimeError("simulated crash")):
                with self.assertRaisesRegex(RuntimeError, "simulated crash"):
                    ledger = vr.VerifyLedger.open_sqlite(db)
                    ledger.start("demo/v1/focus-01", run_id="run-crash")
            reloaded = vr.VerifyLedger.load(db)
            self.assertEqual(reloaded.items["demo/v1/focus-01"]["state"], vr.STATE_PENDING)
            self.assertEqual(reloaded.items["demo/v1/focus-01"]["launch_count"], 0)
            self.assertNotIn("run-crash", reloaded.used_run_ids)


class TestFocusIdentityAndPackSafety(unittest.TestCase):
    def test_pack_mismatch_rejected(self):
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.db"
            design_verify.run_selected({"steps": ["derive"]}, pack="cms", target="t", revision=1, ledger_path=db)
            with self.assertRaisesRegex(ValueError, "pack mismatch"):
                design_verify.run_selected({"steps": ["derive"]}, pack="media", target="t", revision=1, ledger_path=db)

    def test_rerun_with_more_phases_preserves_state_and_appends_new_items(self):
        uh_path = _REPO_ROOT / "modules" / "design_cycle" / "packs" / "unharness.json"
        uh_data = json.loads(uh_path.read_text(encoding="utf-8"))
        with TemporaryDirectory() as tmp:
            db = Path(tmp) / "ledger.db"
            p_derive = Path(tmp) / "uh_derive.json"
            p_full = Path(tmp) / "uh_full.json"

            d1 = json.loads(json.dumps(uh_data))
            d1["plan"] = dict(d1["plan"], profile="Micro", risks=[], add=["derive"])
            p_derive.write_text(json.dumps(d1, ensure_ascii=False), encoding="utf-8")

            d2 = json.loads(json.dumps(uh_data))
            d2["plan"] = dict(d2["plan"], profile="Micro", risks=[], add=["simulate", "incident", "derive"])
            p_full.write_text(json.dumps(d2, ensure_ascii=False), encoding="utf-8")

            first = design_verify.run_selected(
                {"steps": ["derive"]}, input_path=p_derive, target="uh", revision=1, ledger_path=db, proposal_only=False
            )
            self.assertEqual(first["selected_phases"], ["derive"])
            l1 = vr.VerifyLedger.load(db)
            first_id = next(iter(l1.items.keys()))
            l1.hold(first_id, "既存保留")

            second = design_verify.run_selected(
                {"steps": ["simulate", "incident", "derive"]}, input_path=p_full, target="uh", revision=1, ledger_path=db, proposal_only=False
            )
            l2 = vr.VerifyLedger.load(db)
            self.assertEqual(l2.items[first_id]["state"], vr.STATE_HELD)
            self.assertGreater(l2.summary()["total"], first["summary"]["total"])
            self.assertEqual(l2.selected_phases, ["simulate", "incident", "derive"])
            self.assertTrue(any("版変更後に旧証拠を再送する" in item["action"] for item in l2.items.values()))
            self.assertEqual(second["handoff"]["selected_phases"], ["simulate", "incident", "derive"])

    def test_duplicate_id_different_content_rejected(self):
        ledger = vr.VerifyLedger.from_focus(
            model_id="demo",
            target="svc-a",
            revision=1,
            selected_phases=["derive"],
            focus_items=_sample_focus()[:1],
        )
        with self.assertRaisesRegex(ValueError, "content mismatch"):
            ledger.register_focus({
                "id": "demo/v1/focus-01",
                "action": "全く別の操作",
                "observe": "別の観測",
                "expect": "E",
            })

    def test_template_question_change_registers_new_deterministic_id(self):
        data = json.loads(TEMPLATE.read_text(encoding="utf-8"))
        with TemporaryDirectory() as tmp:
            t1 = Path(tmp) / "t1.json"
            t2 = Path(tmp) / "t2.json"
            db = Path(tmp) / "ledger.db"
            t1.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            r1 = design_verify.run_selected({"steps": ["derive"]}, input_path=t1, target="t", revision=1, ledger_path=db)

            data["review"]["questions"][0]["action"] = "変更された操作"
            t2.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            r2 = design_verify.run_selected({"steps": ["derive"]}, input_path=t2, target="t", revision=1, ledger_path=db)
            self.assertEqual(r2["summary"]["total"], r1["summary"]["total"] + 1)


class TestVerifyLedgerLifecycle(unittest.TestCase):
    def test_five_states_blind_tickets_and_passed_counts(self):
        ledger = vr.VerifyLedger.from_focus(
            model_id="demo",
            target="svc-a",
            revision=2,
            selected_phases=["simulate", "incident", "derive"],
            focus_items=_sample_focus(),
            proposal_only=False,
        )
        s0 = ledger.summary()
        self.assertEqual(s0["counts"][vr.STATE_PENDING], 2)
        self.assertEqual(s0["counts"][vr.STATE_EXPECTATION_PENDING], 1)
        self.assertEqual(s0["passed"], 0)

        started = ledger.start("demo/v1/focus-01", run_id="run-101", worker="obs-a")
        self.assertEqual(started["outcome"], "started")
        ticket = started["ticket"]
        self.assertEqual(set(ticket.keys()), {"ticket_id", "target", "revision", "run_id", "action", "observe"})
        for forbidden in ("expect", "expected", "back", "tag", "status", "oracle", "grade", "score", "reason"):
            self.assertNotIn(forbidden, ticket)

        held = ledger.hold("demo/v1/focus-03", "観測機器が一時停止", resume_condition="機器復旧後")
        self.assertEqual(held["outcome"], "held")

        ledger.register_focus({
            "id": "demo/v1/focus-04",
            "action": "境界値入力",
            "expect": "超過時に保留",
            "observe": "応答コード",
        })
        st4 = ledger.start("demo/v1/focus-04", run_id="run-104")
        self.assertEqual(st4["outcome"], "started")
        rc4 = ledger.receive_result(
            "demo/v1/focus-04",
            target="svc-a",
            revision=2,
            run_id="run-104",
            launch_token=st4["launch_token"],
            observation={"code": "hold"},
            passed=None,
        )
        self.assertEqual(rc4["outcome"], "received")

        ledger.register_focus({
            "id": "demo/v1/focus-05",
            "action": "経路切替",
            "expect": "重複なく継続",
            "observe": "処理件数",
        })

        s1 = ledger.summary()
        self.assertEqual(s1["counts"], {
            vr.STATE_EXPECTATION_PENDING: 1,
            vr.STATE_PENDING: 1,
            vr.STATE_RUNNING: 1,
            vr.STATE_RECEIVED: 1,
            vr.STATE_HELD: 1,
        })
        self.assertEqual(s1["passed"], 0)
        self.assertEqual(s1["ungraded_received"], 1)
        # Ungraded received item is counted as unresolved.
        self.assertEqual(s1["unresolved"], 5)

        # Grade focus-04 separately.
        g4 = ledger.grade_result("demo/v1/focus-04", "run-104", passed=True, reason="期待通り保留")
        self.assertEqual(g4["outcome"], "graded")

        rc1 = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=2,
            run_id="run-101",
            launch_token=started["launch_token"],
            observation={"applied_revision": 2, "commits": 1},
            passed=True,
        )
        self.assertEqual(rc1["outcome"], "received")
        s2 = ledger.summary()
        self.assertEqual(s2["passed"], 2)
        self.assertEqual(s2["ungraded_received"], 0)
        self.assertEqual(s2["unresolved"], 3)

        handoff = ledger.handoff()
        self.assertEqual([x["id"] for x in handoff["to_spec"]], ["demo/v1/focus-02"])
        self.assertEqual({x["id"] for x in handoff["to_observe"]}, {"demo/v1/focus-05"})
        self.assertEqual([x["id"] for x in handoff["to_diagnose"]], ["demo/v1/focus-03"])
        self.assertEqual(handoff["to_diagnose"][0]["resume_condition"], "機器復旧後")
        self.assertFalse(handoff["approved"])
        self.assertFalse(handoff["authorized"])

    def test_proposal_only_blocks_launch(self):
        ledger = vr.VerifyLedger.from_focus(
            model_id="demo",
            target="svc-a",
            revision=1,
            selected_phases=["derive"],
            focus_items=_sample_focus(),
            proposal_only=True,
        )
        res = ledger.start("demo/v1/focus-01")
        self.assertEqual(res["outcome"], "proposal_only")
        self.assertEqual(ledger.items["demo/v1/focus-01"]["state"], vr.STATE_PENDING)
        self.assertEqual(ledger.items["demo/v1/focus-01"]["launch_count"], 0)

    def test_run_id_reuse_and_token_mismatch_blocked(self):
        ledger = vr.VerifyLedger.from_focus(
            model_id="demo",
            target="svc-a",
            revision=1,
            selected_phases=["derive"],
            focus_items=_sample_focus()[:1],
            proposal_only=False,
        )
        s1 = ledger.start("demo/v1/focus-01", run_id="r1")
        self.assertEqual(s1["outcome"], "started")
        # Token mismatch rejected without leaking expected token.
        bad_tok = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=1,
            run_id="r1",
            launch_token="wrong-token",
            observation={"ok": True},
            passed=True,
        )
        self.assertEqual(bad_tok["outcome"], "token_mismatch")
        self.assertNotIn("expected", json.dumps(bad_tok))

        # Hold running item -> reopen requires confirmed_stopped=True.
        held = ledger.hold("demo/v1/focus-01", "中断")
        self.assertEqual(held["held_run_id"], "r1")
        self.assertEqual(ledger.handoff()["to_diagnose"][0]["run_id"], "r1")

        # Late result during hold is recorded in late_results (not discarded).
        late = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=1,
            run_id="r1",
            observation={"late": True},
            passed=True,
        )
        self.assertEqual(late["outcome"], "late_recorded")
        self.assertEqual(ledger.summary()["passed"], 0)
        self.assertEqual(len(ledger.handoff()["late_results"]), 1)

        # Reopen blocked without confirmation.
        self.assertEqual(ledger.reopen("demo/v1/focus-01")["outcome"], "stop_confirmation_required")
        self.assertEqual(ledger.reopen("demo/v1/focus-01", confirmed_stopped=True)["outcome"], "reopened")

        # Reusing r1 is permanently rejected.
        self.assertEqual(ledger.start("demo/v1/focus-01", run_id="r1")["outcome"], "run_id_reused")
        # Fresh run_id succeeds and gets a distinct launch_token.
        s2 = ledger.start("demo/v1/focus-01", run_id="r2")
        self.assertEqual(s2["outcome"], "started")
        self.assertNotEqual(s1["launch_token"], s2["launch_token"])

        # Same run_id blocked even across retargets.
        ledger.retarget(
            target="svc-a",
            revision=2,
            new_focus=_sample_focus()[:1],
        )
        self.assertEqual(ledger.start("demo/v1/focus-01", run_id="r1")["outcome"], "run_id_reused")

    def test_duplicate_result_replay_conflict_and_run_mismatch(self):
        ledger = vr.VerifyLedger.from_focus(
            model_id="demo",
            target="svc-a",
            revision=1,
            selected_phases=["derive"],
            focus_items=_sample_focus()[:1],
            proposal_only=False,
        )
        # Cannot receive while pending.
        self.assertEqual(
            ledger.receive_result(
                "demo/v1/focus-01",
                target="svc-a",
                revision=1,
                run_id="run-1",
                observation={"x": 1},
                passed=True,
            )["outcome"],
            "invalid_state",
        )
        s1 = ledger.start("demo/v1/focus-01", run_id="run-1")

        # Empty observation rejected.
        with self.assertRaisesRegex(ValueError, "non-empty"):
            ledger.receive_result(
                "demo/v1/focus-01",
                target="svc-a",
                revision=1,
                run_id="run-1",
                observation={},
                passed=True,
            )

        # Wrong run_id rejected WITHOUT returning expected_run_id.
        bad_run = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=1,
            run_id="run-wrong",
            observation={"x": 1},
            passed=True,
        )
        self.assertEqual(bad_run["outcome"], "run_mismatch")
        self.assertNotIn("expected_run_id", bad_run)
        self.assertEqual(ledger.items["demo/v1/focus-01"]["state"], vr.STATE_RUNNING)

        # Wrong target or wrong revision rejected.
        self.assertEqual(
            ledger.receive_result(
                "demo/v1/focus-01",
                target="other-svc",
                revision=1,
                run_id="run-1",
                observation={"x": 1},
                passed=True,
            )["outcome"],
            "stale",
        )
        self.assertEqual(
            ledger.receive_result(
                "demo/v1/focus-01",
                target="svc-a",
                revision=99,
                run_id="run-1",
                observation={"x": 1},
                passed=True,
            )["outcome"],
            "stale",
        )

        # First valid receipt
        r1 = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=1,
            run_id="run-1",
            launch_token=s1["launch_token"],
            observation={"x": 1},
            passed=True,
        )
        self.assertEqual(r1["outcome"], "received")

        # Exact replay -> idempotent
        r2 = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=1,
            run_id="run-1",
            observation={"x": 1},
            passed=True,
        )
        self.assertEqual(r2["outcome"], "replay")
        self.assertEqual(ledger.summary()["passed"], 1)

        # Conflicting observation only (same passed) -> conflict, excluded from passed, counted unresolved.
        r3 = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=1,
            run_id="run-1",
            observation={"x": 999},
            passed=True,
        )
        self.assertEqual(r3["outcome"], "conflict")
        s_conf = ledger.summary()
        self.assertEqual(s_conf["passed"], 0)
        self.assertEqual(s_conf["conflicts"], 1)
        self.assertEqual(s_conf["unresolved"], 1)
        self.assertEqual(len(ledger.handoff()["conflicts"]), 1)

        # Conflicting passed only (same observation) -> conflict too.
        r4 = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=1,
            run_id="run-1",
            observation={"x": 1},
            passed=False,
        )
        self.assertEqual(r4["outcome"], "conflict")
        self.assertEqual(len(ledger.items["demo/v1/focus-01"]["conflicts"]), 2)

    def test_observation_ticket_rejects_expect_leakage(self):
        ledger = vr.VerifyLedger.from_focus(
            model_id="demo",
            target="svc-a",
            revision=1,
            selected_phases=["derive"],
            focus_items=[{
                "id": "leak-1",
                "action": "操作A",
                "expect": "E",
                "observe": "観測B",
            }],
            proposal_only=False,
        )
        with self.assertRaisesRegex(ValueError, "leaks expected value"):
            ledger.start("leak-1", run_id="run-expect-E")

        ledger.register_focus({
            "id": "leak-2",
            "action": "操作がSECRETを含む",
            "expect": "SECRET",
            "observe": "観測B",
        })
        with self.assertRaisesRegex(ValueError, "leaks expected value"):
            ledger.observation_ticket("leak-2")

        ledger.register_focus({
            "id": "leak-3",
            "action": "操作A",
            "expect": "SECRET",
            "observe": "観測にSECRETを含む",
        })
        with self.assertRaisesRegex(ValueError, "leaks expected value"):
            ledger.observation_ticket("leak-3")

    def test_retarget_rollback_atomic_validation_and_superseded_details(self):
        ledger = vr.VerifyLedger.from_focus(
            model_id="demo",
            target="A",
            revision=5,
            selected_phases=["derive"],
            focus_items=_sample_focus()[:2],
            proposal_only=False,
        )
        ledger.start("demo/v1/focus-01", run_id="run-a5")
        ledger.hold("demo/v1/focus-01", "ログ不足", resume_condition="ログ再取得")

        # Invalid new_focus must NOT mutate target, revision, or items.
        with self.assertRaises(ValueError):
            ledger.retarget(
                target="B",
                revision=1,
                new_focus=[
                    {"id": "ok-1", "action": "a", "expect": "e", "observe": "o"},
                    {"id": "bad-2", "action": "", "expect": "e", "observe": "o"},
                ],
            )
        self.assertEqual(ledger.target, "A")
        self.assertEqual(ledger.revision, 5)
        self.assertIn("demo/v1/focus-01", ledger.items)

        # Valid retarget A:5 -> B:1 -> then A:2 MUST be rejected as rollback.
        ledger.retarget(target="B", revision=1, new_focus=[{"id": "b-1", "action": "a", "expect": "e", "observe": "o"}])
        with self.assertRaisesRegex(ValueError, "rollback"):
            ledger.retarget(target="A", revision=2)

        # Check superseded_unresolved carries all required resume details.
        sup = ledger.handoff()["superseded_unresolved"]
        self.assertEqual(len(sup), 2)
        held_sup = next(x for x in sup if x["id"] == "demo/v1/focus-01")
        self.assertEqual(held_sup["action"], "旧版の再送を行う")
        self.assertEqual(held_sup["observe"], "受け手の版と確定回数")
        self.assertEqual(held_sup["reason"], "ログ不足")
        self.assertEqual(held_sup["resume_condition"], "ログ再取得")
        self.assertEqual(held_sup["run_id"], "run-a5")

    def test_ungraded_item_carried_in_superseded_unresolved(self):
        ledger = vr.VerifyLedger.from_focus(
            model_id="demo",
            target="svc-a",
            revision=1,
            selected_phases=["derive"],
            focus_items=_sample_focus()[:1],
            proposal_only=False,
        )
        ledger.start("demo/v1/focus-01", run_id="r-ungraded")
        ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=1,
            run_id="r-ungraded",
            observation={"v": 1},
            passed=None,
        )
        ledger.retarget(target="svc-a", revision=2)
        self.assertEqual(len(ledger.handoff()["superseded_unresolved"]), 1)

    def test_corrupted_ledger_rejected_on_load(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.json"
            ledger = vr.VerifyLedger.from_focus(
                model_id="demo",
                target="svc-a",
                revision=1,
                selected_phases=["derive"],
                focus_items=_sample_focus()[:1],
                proposal_only=False,
            )
            ledger.save(path)

            # Case 1: state=received with no receipt
            d1 = json.loads(path.read_text(encoding="utf-8"))
            d1["items"]["demo/v1/focus-01"]["state"] = vr.STATE_RECEIVED
            path.write_text(json.dumps(d1), encoding="utf-8")
            with self.assertRaises(ValueError):
                vr.VerifyLedger.load(path)

            # Case 2: state=received with receipt but launch_count=0
            d2 = json.loads(path.read_text(encoding="utf-8"))
            d2["items"]["demo/v1/focus-01"]["state"] = vr.STATE_RECEIVED
            d2["items"]["demo/v1/focus-01"]["receipt"] = {
                "run_id": "r1",
                "target": "svc-a",
                "revision": 1,
                "observation": {"ok": True},
                "passed": True,
                "hash": "abc",
            }
            d2["items"]["demo/v1/focus-01"]["result_hash"] = "abc"
            d2["items"]["demo/v1/focus-01"]["launch_count"] = 0
            path.write_text(json.dumps(d2), encoding="utf-8")
            with self.assertRaises(ValueError):
                vr.VerifyLedger.load(path)

            # Case 3: item revision mismatch
            d3 = json.loads(path.read_text(encoding="utf-8"))
            d3["items"]["demo/v1/focus-01"]["revision"] = 9
            path.write_text(json.dumps(d3), encoding="utf-8")
            with self.assertRaises(ValueError):
                vr.VerifyLedger.load(path)

    def test_atomic_save_failure_preserves_original_and_cleans_tmp(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.json"
            ledger = vr.VerifyLedger.from_focus(
                model_id="demo",
                target="svc-a",
                revision=1,
                selected_phases=["derive"],
                focus_items=_sample_focus()[:1],
                proposal_only=False,
            )
            ledger.save(path)
            orig_text = path.read_text(encoding="utf-8")
            ledger.hold("demo/v1/focus-01", "テスト")
            with patch("os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    ledger.save(path)
            self.assertEqual(path.read_text(encoding="utf-8"), orig_text)
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_restart_preserves_state_stale_items_and_guards(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "verify.json"
            ledger = vr.VerifyLedger.from_focus(
                model_id="demo",
                target="svc-a",
                revision=3,
                selected_phases=["simulate", "derive"],
                focus_items=_sample_focus(),
                proposal_only=False,
            )
            ledger.start("demo/v1/focus-01", run_id="run-01")
            ledger.hold("demo/v1/focus-03", "一時停止")
            ledger.save(path)

            restored = vr.VerifyLedger.load(path)
            self.assertEqual(restored.start("demo/v1/focus-01")["outcome"], "duplicate_launch")
            self.assertIn("run-01", restored.used_run_ids)
            rc = restored.receive_result(
                "demo/v1/focus-01",
                target="svc-a",
                revision=3,
                run_id="run-01",
                observation={"ok": True},
                passed=True,
            )
            self.assertEqual(rc["outcome"], "received")
            restored.retarget(target="svc-a", revision=4, new_focus=[{"id": "v4-1", "action": "a", "expect": "e", "observe": "o"}])
            restored.save(path)

            restored2 = vr.VerifyLedger.load(path)
            self.assertEqual(len(restored2.stale_items), 3)
            self.assertEqual(restored2.max_revision_by_target["svc-a"], 4)
            self.assertEqual(restored2.start("v4-1", run_id="run-01")["outcome"], "run_id_reused")


if __name__ == "__main__":
    unittest.main()
