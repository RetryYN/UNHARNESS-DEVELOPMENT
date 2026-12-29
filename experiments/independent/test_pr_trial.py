"""Cross-check synthetic PR scheduling against the receiver and the frozen group list."""
from collections import Counter
import unittest

import pr_trial as trial


class Queue(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = {width: trial.exercise(width) for width in trial.LIMITS}

    def test_check_missing_from_selector_and_stale_report(self):
        for row in self.rows.values():
            self.assertEqual(row["rejected"], ["selection_gap", "wrong_run"])
            discarded, *others = row["queue"]["drop"]["trials"]
            latest = next(t for t in others if not t["discarded"])
            self.assertNotIn("A", latest["ids"])
            self.assertEqual(trial.evidence(latest, observed=discarded)["status"], "wrong_run")
            replayed = dict(latest, runId="different-attempt")
            self.assertEqual(trial.evidence(latest, observed=replayed)["status"], "wrong_run")

    def test_middle_drop_retries_only_c_with_accepted_a_as_base(self):
        for slots in trial.LIMITS:
            with self.subTest(slots=slots):
                inputs = dict(trial.scenarios(slots, "middle")["drop"], drop="B")
                row, = trial.replay([inputs])
                self.assertEqual(row["accepted"], ["A", "C"])
                current = row["trials"][-1]
                retry = trial.handover(row, slots, inputs)["retry"]
                self.assertEqual((retry["members"], retry["ids"]), (["C"], ["A", "C"]))
                self.assertEqual(retry["base"], row["trials"][0]["tree"])
                self.assertEqual(retry["revision"], current["revision"])
                self.assertNotIn(retry["runId"], {t["runId"] for t in row["trials"]})

    def test_last_drop_cannot_reissue_an_accepted_prefix(self):
        inputs = dict(trial.scenarios(9, "last")["drop"], drop="C")
        row, = trial.replay([inputs])
        self.assertEqual(row["accepted"], ["A", "B"])
        with self.assertRaises(ValueError):
            trial.handover(row, 9, inputs)

    def test_middle_drop_preserves_dependency_and_integration_family(self):
        inputs = dict(trial.scenarios(9, "post-A")["drop"], drop="B", integrators=["claude"])
        a, b, c = inputs["prs"]
        inputs["prs"] = [a, b, dict(c, depends=["A"])]
        row, = trial.replay([inputs])
        result = trial.handover(row, 9, inputs)
        self.assertEqual(result["retry"]["eligible"], ["gemini"])
        self.assertEqual(result["recovery"]["state"], "waiting")
        with self.assertRaisesRegex(ValueError, "failed re-selection"):
            trial.handover(row, 9, dict(inputs, fail=[["A", "C"]]))
        missing = dict(inputs, prs=[a, b, dict(c, depends=["B"])])
        blocked, = trial.replay([missing])
        self.assertEqual(blocked["accepted"], ["A"])
        with self.assertRaisesRegex(ValueError, "no verified successor"):
            trial.handover(blocked, 9, missing)

    def test_self_consistent_single_lane_and_stale_speculation_are_not_valid_plans(self):
        inputs = trial.scenarios(9, "wrong-lane")
        single, = trial.replay([dict(inputs["fixed"], layout=[trial.REQUIRED])])
        with self.assertRaisesRegex(ValueError, "invalid_evidence"):
            trial.compare(single, 9, "fixed")
        row = self.rows[9]["queue"]["drop"]
        ahead = row["trials"][1]
        self.assertTrue(ahead["discarded"])
        bad = dict(ahead, checks=list(reversed(ahead["checks"])))
        with self.assertRaisesRegex(ValueError, "invalid_evidence"):
            trial.compare(dict(row, trials=[row["trials"][0], bad, *row["trials"][2:]]), 9, "drop")

    def test_fallback_rejects_boolean_lanes_and_wrong_proof_even_with_fresh_audit(self):
        row = self.rows[5]
        current = row["retry"]
        first, *rest = current["checks"]
        for change in (dict(lane=False), dict(evidenceId=" "), dict(evidenceId="another-run")):
            changed = dict(current, checks=[dict(first, **change), *rest])
            with self.subTest(change=change), self.assertRaises(ValueError):
                trial.recover(changed, trial.evidence(changed), row["allocation"])

    def test_initial_assignment_is_executed_on_the_planned_lanes(self):
        for slots, run in self.rows.items():
            for name in ("fixed", "split", "serial", "allocation", "combined"):
                row = run["queue"][name]
                result = next(c for c in run["comparisons"] if c["variant"] == name)
                for t, attempt in zip(row["trials"], result["attempts"], strict=True):
                    plan = trial.allocate(trial.REQUIRED, attempt["slots"], split=name in ("split", "combined"))
                    self.assertEqual([(c["lane"], c["name"]) for c in t["checks"]],
                                     [(i, job) for i, lane in enumerate(plan["lanes"]) for job in lane],
                                     (slots, name, t["ids"]))

    def test_initial_proof_rejects_wrong_lane_or_missing_duplicate_or_foreign_id(self):
        row = self.rows[5]["queue"]["fixed"]
        first, *rest = row["trials"]
        checks = first["checks"]
        for bad in ([dict(c, lane=0) for c in checks],
                    *[[dict(checks[0], **change), *checks[1:]] for change in (
                        dict(lane=99), dict(lane=-1), dict(lane=False), dict(lane=0.0),
                        dict(evidenceId=""), dict(evidenceId="  "),
                        dict(evidenceId=checks[1]["evidenceId"]),
                        dict(evidenceId=rest[0]["checks"][0]["evidenceId"]))]):
            with self.subTest(report=bad[0]), self.assertRaises(ValueError):
                trial.compare(dict(row, trials=[dict(first, checks=bad), *rest]), 5, "fixed")

    def test_ledger_contends_at_all_widths(self):
        for width, row in self.rows.items():
            item = row["recovery"]
            self.assertEqual(item["state"], "received")
            self.assertEqual(len(item["start_request_ms"]), width)
            self.assertEqual([item[k] for k in ("starts", "receipts", "charged", "unused")], [1]*4)
            self.assertEqual(item["reservations"], 2)
            self.assertEqual(item["simulated_units"], 2)
            self.assertEqual(len(set(item["actors"])), 2)
            plan = row["allocation"]
            self.assertLessEqual(len(plan["fixed"]), width-2)
            self.assertEqual(Counter(c for lane in plan["fixed"] for c in lane), Counter(trial.REQUIRED))

    def test_no_recovery_on_wrong_target_or_coverage(self):
        row = self.rows[9]
        current = row["retry"]
        proof = trial.evidence(current)
        plan = row["allocation"]
        for stale in (dict(plan, revision="other"), dict(plan, fixed=[["wrong"]]), dict(plan, lookahead=1)):
            with self.assertRaisesRegex(ValueError, "fallback"):
                trial.recover(current, proof, stale)
        for bad in (dict(current, discarded=True), dict(current, runId="old"),
                    dict(current, tree="other"), dict(current, revision="other")):
            with self.assertRaisesRegex(ValueError, "check set"):
                trial.recover(bad, proof, plan)
        only_author = dict(current, eligible=current["writers"])
        self.assertEqual(trial.recover(only_author, proof, plan)["state"], "waiting")

    def test_changed_results_or_proof_cannot_survive_handoff(self):
        row = self.rows[6]
        current = row["retry"]
        plan = row["allocation"]
        proof = trial.evidence(current)
        checks = current["checks"]
        for replacement in ([], [dict(c, result="fail") for c in checks],
                            [dict(c, evidenceId="changed") for c in checks],
                            [dict(c, evidenceId=c["evidenceId"] + "x") for c in checks],
                            [dict(name=c["name"], result=c["result"]) for c in checks]):
            with self.subTest(replacement=replacement), self.assertRaises(ValueError):
                trial.recover(dict(current, checks=replacement), proof, plan)
        with self.assertRaises(ValueError):
            trial.recover(current, proof, dict(plan, fixed=[list(trial.REQUIRED)]))

    def test_retry_needs_an_actual_report_from_every_assigned_lane(self):
        row = self.rows[9]
        current = row["retry"]
        plan = row["allocation"]
        earlier = next(t for t in row["queue"]["drop"]["trials"] if not t["discarded"])
        self.assertEqual(current["revision"], earlier["revision"])
        self.assertNotEqual(current["runId"], earlier["runId"])
        with self.assertRaisesRegex(ValueError, "fallback"):
            trial.recover(earlier, trial.evidence(earlier), plan)
        for lane in range(len(plan["fixed"])):
            for checks in ([c for c in current["checks"] if c["lane"] != lane],
                           [dict(c, result="fail") if c["lane"] == lane else c for c in current["checks"]]):
                changed = dict(current, checks=checks)
                with self.assertRaisesRegex(ValueError, "check set"):
                    trial.recover(changed, trial.evidence(changed), plan)
        unknown = dict(current, eligible=["other", "gemini"])
        self.assertEqual(trial.recover(unknown, trial.evidence(unknown), plan)["reason"], "unknown-family")

    def test_prefetch_must_rebuild_on_drop(self):
        for slots, row in self.rows.items():
            queue = row["queue"]
            lost = queue["drop"]
            self.assertEqual(lost["accepted"], ["B", "C"])
            cost = next(c for c in row["comparisons"] if c["variant"] == "drop")
            lost_runs = sum(t["discarded"] for t in lost["trials"])
            self.assertEqual(cost["discarded_ticks"], lost_runs * sum(trial.TICKS.values()))
            if slots > 5:
                self.assertGreater(lost_runs, 1)
            self.assertEqual([t["revision"] for t in queue["prefetch"]["trials"]],
                             [t["revision"] for t in queue["fixed"]["trials"]])

    def test_keep_defect_and_fee_for_discarded_attempts(self):
        for row in self.rows.values():
            queue = row["queue"]
            # One available reviewer (codex) can still review B from another family.
            self.assertEqual(queue["solo"]["accepted"], ["B"])
            self.assertEqual([t["reviewer"] for t in queue["solo"]["trials"]], [None, "codex", None])
            self.assertEqual(queue["duo"]["accepted"], ["A", "B", "C"])
            self.assertEqual(queue["failure"]["accepted"], ["C"])
            bad = queue["failure"]["trials"][0]
            self.assertEqual((bad["ids"], bad["verdict"]), (["A", "B"], "fail"))
            self.assertEqual(trial.evidence(bad)["status"], "defect")
            self.assertTrue(all(t["discarded"] for t in queue["failure"]["trials"][1:3]))

    def test_exact_checks_and_resource_bounds(self):
        for width, row in self.rows.items():
            self.assertEqual(len(row["comparisons"]), len(row["queue"]))
            for result in row["comparisons"]:
                self.assertEqual(result["runner_ticks"], sum(trial.TICKS.values())*len(result["attempts"]))
                self.assertTrue(all(1 <= t["slots"] <= width-2 for t in result["attempts"]))
                if result["variant"] in {"selection", "combined"}:
                    self.assertEqual(result["full_fallbacks"], 3)
                    self.assertEqual(result["selection"], "all-fell-back")
                self.assertEqual(result["submitted"], len(result["accepted"]) + result["unfinished"])
        for bad in ((), (*trial.REQUIRED[:-1], "wrong"), (*trial.REQUIRED, trial.REQUIRED[0])):
            with self.assertRaises(ValueError):
                trial.allocate(bad, 3, split=True)

    def test_unknown_duration_is_still_assigned(self):
        for split in (False, True):
            plan = trial.allocate(trial.REQUIRED, 3, split=split)
            self.assertEqual(Counter(x for lane in plan["lanes"] for x in lane), Counter(trial.REQUIRED))
        self.assertNotIn("gui_regression", trial.HISTORY)

    def test_retry_keeps_availability_family_list_and_base(self):
        scenario = trial.scenarios(9, "retry")["drop"]
        for constraints in (dict(unavailable=["gemini"]), dict(families=["codex", "claude"]),
                            dict(base="new-head", unavailable=["gemini"], fail=[["A"], ["B", "C"]])):
            with self.subTest(constraints=constraints):
                inputs = dict(scenario, **constraints)
                row, = trial.replay([inputs])
                result = trial.handover(row, 9, inputs)
                self.assertEqual(result["retry"]["eligible"], ["codex"])
                self.assertEqual(result["recovery"]["state"], "waiting")

    def test_retry_cannot_introduce_reviewers_or_discard_a_failed_check(self):
        scenario = trial.scenarios(6, "retry")["drop"]
        row, = trial.replay([dict(scenario, unavailable=["gemini"])])
        with self.assertRaisesRegex(ValueError, "reviewer"):
            trial.handover(row, 6, scenario)
        for changed in (dict(fail=[["A"], ["B"]]), dict(hidden=False)):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "failed re-selection"):
                trial.handover(row, 6, dict(scenario, unavailable=["gemini"], **changed))

    def test_incomplete_count_uses_actual_input_including_deferred(self):
        scenario = trial.scenarios(5, "sizes")["fixed"]
        a, b, c = scenario["prs"]
        inputs = [dict(scenario, prs=[a, b]), dict(scenario, prs=[a, dict(c, depends=["B"])])]
        for row, count in zip(trial.replay(inputs), (0, 1), strict=True):
            result = trial.compare(row, 5, "fixed")
            self.assertEqual((result["submitted"], result["unfinished"]), (2, count))

    def test_duplicate_run_does_not_earn_another_receipt(self):
        row = self.rows[5]["queue"]["fixed"]
        with self.assertRaisesRegex(ValueError, "duplicate"):
            trial.compare(dict(row, trials=[*row["trials"], row["trials"][0]]), 5, "fixed")
