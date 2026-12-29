"""Regression examples for the isolated projection, with invented timestamps."""
import unittest
from review import ROOT, compile_plan, delta, read, review, revision, sample


class Replay(unittest.TestCase):
    def setUp(self):
        self.config = read(ROOT / "docs/design/examples/local.json")
        self.plan = compile_plan(self.config)
        self.snap = sample(self.plan)
        self.rows = self.snap["attempts"]

    def run_review(self):
        return review(self.plan, self.snap)

    def test_parallel_waits_and_redelivery(self):
        report = self.run_review()
        self.assertEqual(report["repeated_rows"], 1)
        states = report["states"]
        self.assertEqual(states["observe"]["ready_wait_s"], 8)
        self.assertEqual(states["test"]["handoff_s"], 6)
        self.assertEqual(states["test"]["attempts"], 1)
        self.assertEqual(states["judge"]["waiting_for"], ["test", "observe"])
        self.assertIsNone(report["target_received_s"])

    def test_closed_target_and_order_independence(self):
        self.rows.pop()
        self.rows[-1]["received"] = 12
        self.rows.extend(dict(self.rows[0], step=k, start=t, delivered=t+1, received=t+2)
                         for t, k in [(8, "observe"), (12, "judge"), (14, "feedback")])
        report = self.run_review()
        self.assertEqual(report["target_received_s"], 16)
        self.rows.reverse()
        self.assertEqual(report, self.run_review())

    def test_hold_does_not_block_sibling(self):
        self.snap["holds"] = {"observe": "機材貸出中"}
        states = self.run_review()["states"]
        self.assertEqual(states["observe"]["state"], "held")
        self.assertEqual(states["test"]["state"], "awaiting_receipt")

    def test_missing_not_unstarted(self):
        self.snap["covered"].remove("observe")
        self.assertEqual(self.run_review()["states"]["observe"]["state"], "unknown")

    def test_same_step_overlapping_attempts(self):
        self.rows.append(dict(self.rows[-1], id="2", start=9))
        self.assertEqual(self.run_review()["states"]["test"]["state"], "overlap")

    def test_sequential_repeats_require_disambiguation(self):
        self.rows.append(dict(self.rows[-1], id="2", start=10, delivered=11, received=12))
        self.assertEqual(self.run_review()["states"]["test"]["state"], "multiple_attempts")

    def test_conflicting_receipts(self):
        self.rows[-1].update(received=12)
        with self.assertRaisesRegex(ValueError, "conflicting"):
            self.run_review()

    def test_bad_time_or_unknown_return(self):
        self.rows.pop()
        self.rows[-1].update(received=9)
        with self.assertRaisesRegex(ValueError, "chronology"):
            self.run_review()
        self.rows[-1].update(received=11, cause="未定義")
        with self.assertRaisesRegex(ValueError, "unmapped"):
            self.run_review()

    def test_new_plan_and_restore(self):
        other = compile_plan(dict(self.config, risks=["permissions"]))
        self.assertEqual(delta(self.plan, other, "feedback"),
                         {"added": ["design", "recovery"], "changed_inputs": ["build", "judge"],
                          "removed": []})
        with self.assertRaisesRegex(ValueError, "wrong plan"):
            review(other, self.snap)
        changed = review(other, dict(self.snap, plan=revision(other), run="b"))
        self.assertEqual(changed["other_run_or_plan"], 6)
        restored = review(self.plan, dict(self.snap, run="c"))
        self.assertEqual(restored["other_run_or_plan"], 6)
        self.assertEqual(restored["states"]["scope"]["state"], "unstarted")

    def test_wrong_version_is_neither_acceptance_nor_return(self):
        self.rows.pop()
        self.rows[-1].update(received=12, delivered_version="v2", received_version="v1", cause="実装差")
        report = self.run_review()
        self.assertEqual(report["returns"], [])
        self.assertEqual(report["states"]["test"]["state"], "awaiting_receipt")
        self.assertTrue(report["states"]["test"]["version_mismatch"])
        self.assertEqual(report["states"]["test"]["handoff_s"], 6)
        del self.rows[-1]["cause"]
        self.rows[-1]["received_version"] = "v2"
        self.assertEqual(self.run_review()["states"]["test"]["state"], "received")

    def test_late_receipt_after_restore(self):
        self.rows.pop()
        self.rows[-1].update(received=16)
        fresh = sample(self.plan, run="c")
        fresh["attempts"].append(self.rows[-1])
        result = review(self.plan, fresh)
        self.assertEqual(result["other_run_or_plan"], 1)
        self.assertEqual(result["states"]["test"]["state"], "awaiting_receipt")

    def test_two_recipients_survive_repeated_polls(self):
        self.rows.pop()
        row = self.rows[-1]
        row.update(delivered_version="v2", recipients=["A", "B"], receipts=[])
        self.rows.append(dict(self.rows[0], step="observe", start=8, delivered=9, received=10))
        for t, who, version in [(11, "A", "v2"), (12, "A", "v2"), (13, "B", "v1"), (14, "C", "v2")]:
            self.snap["as_of"] = t
            row["receipts"].append(dict(recipient=who, received_version=version, received=t))
            for _ in range(3):
                states = self.run_review()["states"]
                self.assertEqual(states["test"]["pending_recipients"], ["B"])
                self.assertEqual(states["test"]["state"], "awaiting_receipt")
                self.assertEqual(states["judge"]["waiting_for"], ["test"])
        self.snap["as_of"] = 16
        row["receipts"].extend([dict(recipient="B", received_version="v2", received=15),
                                dict(recipient="A", received_version="v2", received=16)])
        row["receipts"].reverse()
        states = self.run_review()["states"]
        self.assertEqual(states["test"]["pending_recipients"], [])
        self.assertEqual(states["test"]["handoff_s"], 5)
        self.assertEqual(states["judge"]["state"], "unstarted")
        self.assertEqual(states["judge"]["ready_wait_s"], 1)

    def test_aggregate_or_old_receipt_cannot_replace_named_receipts(self):
        self.rows.pop()
        self.rows[-1].update(delivered_version="v2", received_version="v2", received=11,
                             recipients=["A", "B"], receipts=[
                                 dict(recipient="A", received_version="v2", received=11, run="old")])
        states = self.run_review()["states"]
        self.assertEqual(states["test"]["pending_recipients"], ["A", "B"])
        self.assertEqual(states["test"]["state"], "awaiting_receipt")
        self.rows[-1]["recipients"] = []
        with self.assertRaisesRegex(ValueError, "recipients"):
            self.run_review()

    def test_local_completion_target(self):
        self.snap["target"] = "build"
        report = self.run_review()
        self.assertEqual(report["target_received_s"], 8)
        self.assertEqual(report["outside_target"], 2)
        self.assertNotIn("judge", report["states"])

    def test_return_survives_target_switch_and_recovery(self):
        for row in self.rows[-2:]:
            row.update(received=11, cause="実装差")
        full = self.run_review()
        self.rows.reverse()
        for target in ("build", "observe", "test", "build"):
            narrowed = review(self.plan, dict(self.snap, target=target))
            self.assertEqual(narrowed["states"]["build"], full["states"]["build"])
            self.assertEqual(narrowed["states"]["build"]["state"], "rework")
            self.assertEqual(narrowed["returns"], full["returns"])
            self.assertEqual(len(narrowed["returns"]), 1)
            self.assertIsNone(narrowed["target_received_s"])
        earlier = review(self.plan, dict(self.snap, target="red"))
        self.assertEqual(earlier["returns"], [])
        self.assertEqual(earlier["target_received_s"], 6)
        self.rows.append(dict(self.rows[-1], step="build", id="2", start=12, delivered=13, received=14))
        repaired = review(self.plan, dict(self.snap, target="build"))
        self.assertEqual(repaired["target_received_s"], 14)
        self.assertNotIn("test", repaired["states"])

    def test_cross_scope_return_requires_matching_delivery_and_run(self):
        self.snap["target"] = "build"
        self.rows.pop()
        row = self.rows[-1]
        row.update(cause="実装差", delivered_version="v2", recipients=["A", "B"], receipts=[
            dict(recipient="A", received_version="v2", received=11),
            dict(recipient="B", received_version="v1", received=12)])
        self.assertEqual(self.run_review()["target_received_s"], 8)
        row["receipts"].append(dict(recipient="B", received_version="v2", received=13))
        for field in ("run", "plan"):
            original = row[field]
            row[field] = "old"
            self.assertEqual(self.run_review()["target_received_s"], 8)
            row[field] = original
        result = self.run_review()
        self.assertEqual(result["returns"][0]["at_s"], 13)
        self.assertIsNone(result["target_received_s"])

    def test_early_start_does_not_count(self):
        self.rows.pop()
        self.rows[-1].update(start=7, received=11)
        self.assertEqual(self.run_review()["states"]["test"]["state"], "stale_or_early")

    def test_early_return_cannot_reset_a_later_receipt(self):
        self.rows.pop()
        self.rows[-1].update(start=5, delivered=6, received=11, cause="実装差")
        for target in ("feedback", "build"):
            report = review(self.plan, dict(self.snap, target=target))
            self.assertEqual(report["states"]["build"]["state"], "received")
            self.assertEqual(report["returns"], [])
            self.assertEqual(report["excluded_returns"][0]["reason"], "before_receipt")

    def test_old_input_return_cannot_reset_the_repair(self):
        self.rows.pop()
        self.rows[-1].update(received=11, cause="実装差", delivered_version="v1", received_version="v1")
        self.rows.append(dict(self.rows[-1], id="2", start=10, delivered=11, received=16))
        self.rows.append(dict(self.rows[0], step="build", id="2", start=12, delivered=13,
                              received=14, delivered_version="v2", received_version="v2"))
        self.snap["target"] = "build"
        report = self.run_review()
        self.assertEqual(report["target_received_s"], 14)
        self.assertEqual([e["at_s"] for e in report["returns"]], [11])
        self.assertEqual(report["excluded_returns"][0]["reason"], "superseded")
        self.rows.reverse()
        self.assertEqual(report, self.run_review())

    def test_unobserved_return_source_cannot_prove_or_clear_rework(self):
        self.rows.pop()
        self.rows[-1].update(received=11, cause="実装差")
        self.snap["target"] = "build"
        self.snap["covered"].remove("test")
        report = self.run_review()
        self.assertIsNone(report["target_received_s"])
        self.assertEqual(report["states"]["red"]["state"], "received")
        self.assertEqual(report["states"]["build"]["state"], "unknown")
        self.assertEqual(report["returns"], [])
        self.assertEqual(report["excluded_returns"], [])
        self.assertEqual(report["unresolved_returns"][0]["reason"], "coverage")

    def test_cross_scope_return_checks_all_inputs_at_start(self):
        self.rows.pop()
        self.rows[-1].update(received=11)
        self.rows.append(dict(self.rows[0], step="judge", start=12, delivered=13, received=14,
                              cause="実装差"))
        self.snap["target"] = "build"
        self.assertEqual(self.run_review()["target_received_s"], 8)
        self.rows.append(dict(self.rows[0], step="observe", start=8, delivered=9, received=12))
        self.assertEqual(self.run_review()["states"]["build"]["state"], "rework")
        self.rows.append(dict(self.rows[-1], id="2", start=9, delivered=10, received=11))
        report = self.run_review()
        self.assertEqual(report["unresolved_returns"][0]["reason"], "ambiguous_input")
        self.assertEqual(report["states"]["build"]["state"], "unknown")

    def test_late_input_reference_and_current_retry(self):
        self.rows.pop()
        self.rows[-1].update(received=11, cause="実装差")
        self.rows.append(dict(self.rows[0], step="build", id="2", start=12, delivered=13, received=14))
        self.rows.append(dict(self.rows[0], step="test", id="2", start=14, delivered=15, received=16,
                              cause="実装差", input_attempts={"build": "1"}))
        report = self.run_review()
        self.assertEqual(report["excluded_returns"][0]["reason"], "input_mismatch")
        self.assertEqual(report["states"]["build"]["state"], "received")
        self.rows[-1]["input_attempts"]["build"] = "2"
        report = self.run_review()
        self.assertEqual([e["at_s"] for e in report["returns"]], [11, 16])
        self.assertEqual(report["states"]["build"]["state"], "rework")

    def test_simultaneous_returns_and_unrelated_branch(self):
        self.rows.pop()
        self.rows[-1].update(received=11, cause="実装差")
        self.rows.append(dict(self.rows[0], step="observe", start=8, delivered=9, received=11,
                              cause="試行条件の不一致"))
        result = self.run_review()
        self.assertEqual({r["to"] for r in result["returns"]}, {"build", "spec"})
        self.rows.reverse()
        self.assertEqual(result, self.run_review())
        # An observation-only return must not introduce a missing input into the build view.
        self.rows[0].update(cause="原記録不足")
        self.snap.update(target="build")
        self.snap["covered"].remove("observe")
        self.assertEqual(self.run_review()["unresolved_returns"], [])

    def test_bad_or_indirect_input_reference(self):
        self.rows.pop()
        for ref in ({"red": "1"}, {"build": ""}, [], None):
            self.rows[-1].update(cause="実装差", received=11, input_attempts=ref)
            with self.assertRaisesRegex(ValueError, "input references"):
                self.run_review()

    def test_rework_and_recovery(self):
        self.rows.pop()
        self.rows[-1].update(received=11, cause="実装差")
        self.rows.append(dict(self.rows[0], step="observe", start=8, delivered=9, received=10))
        report = self.run_review()
        self.assertEqual(report["returns"][0]["to"], "build")
        self.assertEqual(report["states"]["build"]["state"], "rework")
        self.assertEqual(report["states"]["red"]["state"], "received")
        self.assertEqual(report["states"]["observe"]["state"], "dependency")
        self.rows.append(dict(self.rows[0], step="build", id="2", start=12, delivered=13, received=14))
        self.assertEqual(self.run_review()["states"]["observe"]["state"], "stale_or_early")
        self.rows.extend(dict(self.rows[0], step=k, id="2", start=14, delivered=15, received=16)
                         for k in ("test", "observe"))
        self.assertEqual(self.run_review()["states"]["judge"]["state"], "unstarted")


if __name__ == "__main__":
    unittest.main()
