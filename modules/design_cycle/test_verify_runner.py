"""Tests for Issue #141: lazy entry, 5-state focus lifecycle, blind tickets, and receipt guards."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parents[1]
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))
if str(_REPO_ROOT / "tools") not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT / "tools"))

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


class TestLazyEntry(unittest.TestCase):
    def test_unselected_plan_never_imports_design_cycle(self):
        script = (
            "import json, sys\n"
            f"sys.path.insert(0, {str(_REPO_ROOT)!r})\n"
            f"sys.path.insert(0, {str(_REPO_ROOT / 'tools')!r})\n"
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
            self.assertEqual(result["selected_phases"], ["simulate", "derive"])
            self.assertTrue(result["loaded_design_cycle"])
            self.assertTrue(ledger_file.is_file())
            self.assertFalse(result["approved"])
            self.assertFalse(result["authorized"])
            summary = result["summary"]
            # Template contains at least one undecided expectation question.
            self.assertGreater(summary["counts"][vr.STATE_EXPECTATION_PENDING], 0)
            self.assertEqual(summary["passed"], 0)
            self.assertGreater(summary["unresolved"], 0)
            # Handoff routes undecided expectations to spec.
            self.assertGreater(len(result["handoff"]["to_spec"]), 0)
            # Blind tickets must not contain answer keys.
            for ticket in result["tickets"]:
                self.assertEqual(set(ticket.keys()), {"ticket_id", "target", "revision", "run_id", "action", "observe"})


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
        # Initially: focus-01 pending, focus-02 expectation_pending, focus-03 pending
        s0 = ledger.summary()
        self.assertEqual(s0["counts"][vr.STATE_PENDING], 2)
        self.assertEqual(s0["counts"][vr.STATE_EXPECTATION_PENDING], 1)
        self.assertEqual(s0["passed"], 0)

        # Start focus-01 -> running; hold focus-03 -> held
        started = ledger.start("demo/v1/focus-01", run_id="run-101", worker="obs-a")
        self.assertEqual(started["outcome"], "started")
        ticket = started["ticket"]
        self.assertEqual(set(ticket.keys()), {"ticket_id", "target", "revision", "run_id", "action", "observe"})
        for forbidden in ("expect", "expected", "back", "tag", "status", "oracle", "grade", "score", "reason"):
            self.assertNotIn(forbidden, ticket)

        held = ledger.hold("demo/v1/focus-03", "観測機器が一時停止", resume_condition="機器復旧後")
        self.assertEqual(held["outcome"], "held")

        # Register a fourth item and receive ungraded observation (passed=None)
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
            observation={"code": "hold"},
            passed=None,
        )
        self.assertEqual(rc4["outcome"], "received")

        # Register a fifth item that stays pending
        ledger.register_focus({
            "id": "demo/v1/focus-05",
            "action": "経路切替",
            "expect": "重複なく継続",
            "observe": "処理件数",
        })

        # Verify all 5 states coexist simultaneously and unexecuted/ungraded are NOT passed.
        s1 = ledger.summary()
        self.assertEqual(s1["counts"], {
            vr.STATE_EXPECTATION_PENDING: 1,  # focus-02
            vr.STATE_PENDING: 1,              # focus-05
            vr.STATE_RUNNING: 1,              # focus-01
            vr.STATE_RECEIVED: 1,             # focus-04 (ungraded)
            vr.STATE_HELD: 1,                 # focus-03
        })
        self.assertEqual(s1["passed"], 0)
        self.assertEqual(s1["ungraded_received"], 1)
        self.assertEqual(s1["unresolved"], 4)

        # Complete focus-01 with passed=True
        rc1 = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=2,
            run_id="run-101",
            observation={"applied_revision": 2, "commits": 1},
            passed=True,
        )
        self.assertEqual(rc1["outcome"], "received")
        s2 = ledger.summary()
        self.assertEqual(s2["passed"], 1)
        self.assertEqual(s2["ungraded_received"], 1)
        self.assertEqual(s2["counts"][vr.STATE_RECEIVED], 2)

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

    def test_double_launch_and_invalid_state_starts_blocked(self):
        ledger = vr.VerifyLedger.from_focus(
            model_id="demo",
            target="svc-a",
            revision=1,
            selected_phases=["derive"],
            focus_items=_sample_focus(),
            proposal_only=False,
        )
        # Expectation pending cannot start
        self.assertEqual(ledger.start("demo/v1/focus-02")["outcome"], "expectation_pending")
        # Resolve expectation -> pending -> can start
        self.assertEqual(ledger.set_expectation("demo/v1/focus-02", "訂正を保留する")["outcome"], "resolved")

        # Start once
        first = ledger.start("demo/v1/focus-01", run_id="run-a")
        self.assertEqual(first["outcome"], "started")
        # Second start blocked
        dup = ledger.start("demo/v1/focus-01", run_id="run-b")
        self.assertEqual(dup["outcome"], "duplicate_launch")
        self.assertEqual(dup["run_id"], "run-a")
        self.assertEqual(ledger.items["demo/v1/focus-01"]["launch_count"], 1)

        # Held cannot start until reopened
        ledger.hold("demo/v1/focus-03", "ネットワーク断")
        self.assertEqual(ledger.start("demo/v1/focus-03")["outcome"], "held")
        ledger.reopen("demo/v1/focus-03")
        self.assertEqual(ledger.start("demo/v1/focus-03", run_id="run-c")["outcome"], "started")

        # Received cannot start again
        ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=1,
            run_id="run-a",
            observation={"ok": True},
            passed=True,
        )
        self.assertEqual(ledger.start("demo/v1/focus-01")["outcome"], "already_received")

    def test_duplicate_result_replay_conflict_and_run_mismatch(self):
        ledger = vr.VerifyLedger.from_focus(
            model_id="demo",
            target="svc-a",
            revision=1,
            selected_phases=["derive"],
            focus_items=_sample_focus()[:1],
            proposal_only=False,
        )
        ledger.start("demo/v1/focus-01", run_id="run-1")

        # Wrong run_id rejected
        bad_run = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=1,
            run_id="run-wrong",
            observation={"x": 1},
            passed=True,
        )
        self.assertEqual(bad_run["outcome"], "run_mismatch")
        self.assertEqual(ledger.items["demo/v1/focus-01"]["state"], vr.STATE_RUNNING)

        # First valid receipt
        r1 = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=1,
            run_id="run-1",
            observation={"x": 1},
            passed=True,
        )
        self.assertEqual(r1["outcome"], "received")

        # Exact replay -> idempotent, no double counting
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
        self.assertEqual(ledger.summary()["counts"][vr.STATE_RECEIVED], 1)

        # Conflicting payload -> rejected without overwriting first receipt
        r3 = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=1,
            run_id="run-1",
            observation={"x": 999},
            passed=False,
        )
        self.assertEqual(r3["outcome"], "conflict")
        self.assertEqual(ledger.summary()["passed"], 1)
        self.assertEqual(ledger.items["demo/v1/focus-01"]["receipt"]["observation"], {"x": 1})
        self.assertEqual(len(ledger.items["demo/v1/focus-01"]["conflicts"]), 1)

    def test_partial_failure_does_not_block_sibling(self):
        ledger = vr.VerifyLedger.from_focus(
            model_id="demo",
            target="svc-a",
            revision=1,
            selected_phases=["derive"],
            focus_items=[_sample_focus()[0], _sample_focus()[2]],
            proposal_only=False,
        )
        ledger.start("demo/v1/focus-01", run_id="r-01")
        ledger.start("demo/v1/focus-03", run_id="r-03")
        # focus-03 partially fails -> held
        ledger.hold("demo/v1/focus-03", "観測ログ欠落", resume_condition="ログ再取得")
        # focus-01 still completes cleanly
        res = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=1,
            run_id="r-01",
            observation={"ok": True},
            passed=True,
        )
        self.assertEqual(res["outcome"], "received")
        summary = ledger.summary()
        self.assertEqual(summary["passed"], 1)
        self.assertEqual(summary["counts"][vr.STATE_HELD], 1)
        self.assertEqual(summary["unresolved"], 1)

    def test_restart_preserves_state_and_guards(self):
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
            self.assertEqual(restored.summary()["counts"], {
                vr.STATE_EXPECTATION_PENDING: 1,
                vr.STATE_PENDING: 0,
                vr.STATE_RUNNING: 1,
                vr.STATE_RECEIVED: 0,
                vr.STATE_HELD: 1,
            })
            # Double launch still blocked after restart
            self.assertEqual(restored.start("demo/v1/focus-01")["outcome"], "duplicate_launch")
            # Receipt for the pre-restart run_id still accepted
            rc = restored.receive_result(
                "demo/v1/focus-01",
                target="svc-a",
                revision=3,
                run_id="run-01",
                observation={"ok": True},
                passed=True,
            )
            self.assertEqual(rc["outcome"], "received")
            restored.save(path)

            # Reload again and resend same result -> replay
            restored2 = vr.VerifyLedger.load(path)
            self.assertEqual(
                restored2.receive_result(
                    "demo/v1/focus-01",
                    target="svc-a",
                    revision=3,
                    run_id="run-01",
                    observation={"ok": True},
                    passed=True,
                )["outcome"],
                "replay",
            )
            self.assertEqual(restored2.summary()["passed"], 1)

    def test_retarget_rejects_old_version_receipts_and_preserves_unresolved(self):
        ledger = vr.VerifyLedger.from_focus(
            model_id="demo",
            target="svc-a",
            revision=1,
            selected_phases=["derive"],
            focus_items=_sample_focus()[:2],
            proposal_only=False,
        )
        ledger.start("demo/v1/focus-01", run_id="run-old")

        with self.assertRaisesRegex(ValueError, "revision must advance"):
            ledger.retarget(target="svc-a", revision=1)

        moved = ledger.retarget(
            target="svc-a",
            revision=2,
            new_focus=[{
                "id": "demo/v2/focus-01",
                "action": "新版で再送",
                "expect": "新版のみ反映",
                "observe": "受け手版",
            }],
        )
        self.assertEqual(moved["archived_count"], 2)
        self.assertEqual(ledger.revision, 2)

        # Late result from revision 1 rejected as stale
        stale_res = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=1,
            run_id="run-old",
            observation={"late": True},
            passed=True,
        )
        self.assertEqual(stale_res["outcome"], "stale")
        # Even if forged with revision=2, old test_id is still rejected as stale
        stale_id = ledger.receive_result(
            "demo/v1/focus-01",
            target="svc-a",
            revision=2,
            run_id="run-old",
            observation={"forged": True},
            passed=True,
        )
        self.assertEqual(stale_id["outcome"], "stale")
        self.assertEqual(ledger.summary()["passed"], 0)

        # Handoff keeps unresolved old-version items visible
        handoff = ledger.handoff()
        self.assertEqual(len(handoff["superseded_unresolved"]), 2)
        # New version test proceeds normally
        self.assertEqual(ledger.start("demo/v2/focus-01", run_id="run-new")["outcome"], "started")
        self.assertEqual(
            ledger.receive_result(
                "demo/v2/focus-01",
                target="svc-a",
                revision=2,
                run_id="run-new",
                observation={"rev": 2},
                passed=True,
            )["outcome"],
            "received",
        )
        self.assertEqual(ledger.summary()["passed"], 1)


if __name__ == "__main__":
    unittest.main()
