"""Recorder extensions for the same synthetic trial as the success scorer."""
from copy import deepcopy
import unittest

import supervisor_efficiency as efficiency
from test_supervisor_metrics import example


def observed():
    plan, log = example()
    for change, run in log["changes"].items():
        run.update(usage_complete=True, usage=[
            dict(ref=change + "-runner", unit="runner-ms", amount=6),
            dict(ref=change + "-work", unit="model-input-tokens", amount=30)])
        events = {e["kind"]: e for e in run["events"]}
        failure = events["failed"]
        failure["investigation_started_ms"] = failure["at"] + 1
        review = events["reviewed"]
        review["requested_ms"] = review["at"] - 2
        done = events["completed"]
        done["merged_ms"] = done["at"] - 1
    return plan, log


class Efficiency(unittest.TestCase):
    def test_actuals_and_overlapping_waits_are_separate(self):
        plan, log = observed()
        a, b, c = (log["changes"][key] for key in "ABC")
        a["events"] *= 2
        a["usage"] *= 2
        b["events"].insert(-1, dict(kind="intervention", at=b["events"][-1]["at"], ref="prompt"))
        c["events"].pop()
        before = deepcopy(log)
        report = efficiency.measure(plan, log)
        self.assertEqual(before, log)
        self.assertEqual(report["accepted"], 2)
        self.assertNotIn("autonomous", report)
        self.assertEqual(report["usage"], {
            "runner-ms": dict(total=18, per_accepted=9),
            "model-input-tokens": dict(total=90, per_accepted=45)})
        a_waits = report["waits"]["A"]
        self.assertEqual(a_waits["ci"], [dict(investigation_ms=1, repair_ms=4)])
        self.assertEqual(a_waits["review_ms"], [2])
        self.assertEqual(a_waits["merge_ms"], 2)
        self.assertEqual(a_waits["receipt_ms"], 6)
        self.assertIsNone(report["waits"]["C"]["receipt_ms"])
        self.assertEqual(report["waits"]["C"]["pending_receipt_ms"], 22)

    def test_merge_wait_begins_when_both_check_and_review_exist(self):
        plan, log = observed()
        events = log["changes"]["A"]["events"]
        checked, reviewed, done = events[-4:-1]
        events[-4:-2] = [reviewed | dict(at=checked["at"], requested_ms=checked["at"]),
                         checked | dict(at=reviewed["at"])]
        done["merged_ms"] = reviewed["at"]
        waits = efficiency.measure(plan, log)["waits"]["A"]
        self.assertEqual((waits["review_ms"], waits["merge_ms"]), ([0], 0))
        done["merged_ms"] -= 1
        self.assertIsNone(efficiency.measure(plan, log)["waits"]["A"]["merge_ms"])

    def test_same_version_remains_ready_across_checks_and_early_renewals(self):
        for at in (16, 18):  # Either side of the recorded merge at 17.
            with self.subTest(at=at):
                plan, log = observed()
                events = log["changes"]["A"]["events"]
                checked, reviewed = events[-4:-2]
                reviewed["expires"] = at + 1
                events[-2:-2] = [checked | dict(at=at, ref="check-again"),
                                 reviewed | dict(at=at, ref="renew", requested_ms=15, expires=30)]
                waits = efficiency.measure(plan, log)["waits"]["A"]
                self.assertEqual(waits["merge_ms"], 2)
                self.assertEqual(waits["review_ms"], [2, at - 15])

    def test_revocation_and_expiry_break_readiness_until_renewal(self):
        for revoked, at in ((False, 16), (False, 17), (True, 17)):
            with self.subTest(revoked=revoked, at=at):
                plan, log = observed()
                events = log["changes"]["A"]["events"]
                review, done = events[-3:-1]
                if revoked:
                    events.insert(-2, dict(kind="revoked", at=16, ref="withdraw"))
                else:
                    review["expires"] = 16
                events.insert(-2, review | dict(at=at, ref="renew", requested_ms=16, expires=30))
                waits = efficiency.measure(plan, log)["waits"]["A"]
                self.assertEqual(waits["merge_ms"], 17 - at)
                self.assertEqual(waits["review_ms"], [2, at - 16])
                done["merged_ms"] = at - 1
                self.assertIsNone(efficiency.measure(plan, log)["waits"]["A"]["merge_ms"])

    def test_replacing_either_version_identifier_restarts_the_wait(self):
        for index in (-4, -3):
            for field in ("head", "tree"):
                with self.subTest(index=index, field=field):
                    plan, log = observed()
                    events = log["changes"]["A"]["events"]
                    original = events[index]
                    events[-2:-2] = [original | {field: "e" * 40, "at": 16, "ref": "other"},
                                     original | dict(at=17, ref="restored")]
                    self.assertEqual(efficiency.measure(plan, log)["waits"]["A"]["merge_ms"], 0)

    def test_retry_on_the_same_version_needs_its_own_ready_time(self):
        plan, log = observed()
        events = log["changes"]["A"]["events"]
        repair, checked, reviewed = events[3:6]
        events[2:2] = [checked | dict(at=3, ref="first-check"),
                       reviewed | dict(at=3, ref="first-review", requested_ms=2)]
        for event in events[-4:]:
            event["phase_ref"] = repair["ref"]
        waits = efficiency.measure(plan, log)["waits"]["A"]
        self.assertEqual(waits["merge_ms"], 2)
        self.assertEqual(waits["review_ms"], [1, 2])

    def test_previous_attempt_notifications_do_not_change_waits(self):
        for signal in ("failed", "rejected", "checked", "reviewed", "revoked"):
            with self.subTest(kind=signal):
                plan, log = observed()
                events = log["changes"]["A"]["events"]
                old = dict(head="e" * 40, tree="f" * 40)
                events[2].update(old)
                before = efficiency.measure(plan, log)
                events.insert(-2, events[-3] | old | dict(kind=signal, ref="late", phase_ref=events[1]["ref"], at=17))
                self.assertEqual(efficiency.measure(plan, log), before)

    def test_late_objection_to_delivered_artifact_prevents_acceptance(self):
        for signal in ("failed", "rejected", "revoked"):
            with self.subTest(kind=signal):
                plan, log = observed()
                events = log["changes"]["A"]["events"]
                events.insert(-2, events[-3] | dict(kind=signal, ref="late", phase_ref=events[1]["ref"], at=17))
                report = efficiency.measure(plan, log)
                self.assertEqual(report["accepted"], 2)
                self.assertIsNone(report["waits"]["A"])
                self.assertIsNone(report["usage"])

    def test_missing_measurements_and_invalid_times_remain_unknown(self):
        plan, log = example()
        log["changes"]["A"]["events"][-3]["requested_ms"] = True
        report = efficiency.measure(plan, log)
        self.assertIsNone(report["usage"])
        waits = report["waits"]["A"]
        self.assertIsNone(waits["ci"][0]["investigation_ms"])
        self.assertIsNone(waits["merge_ms"])
        self.assertEqual(waits["review_ms"], [None])
        del log["changes"]["B"]
        self.assertIsNone(efficiency.measure(plan, log)["waits"]["B"])

    def test_no_receipts_missing_charges_and_conflicting_postings(self):
        plan, log = observed()
        for run in log["changes"].values():
            run["events"].pop()
        report = efficiency.measure(plan, log)
        self.assertEqual(report["accepted"], 0)
        self.assertEqual(report["usage"]["runner-ms"], dict(total=18, per_accepted=None))
        run = log["changes"]["A"]
        run["usage_complete"] = False
        self.assertIsNone(efficiency.measure(plan, log)["usage"])
        run["usage_complete"] = True
        run["usage"].append(run["usage"][0] | dict(amount=1))
        report = efficiency.measure(plan, log)
        self.assertIsNone(report["usage"])
        self.assertEqual(report["waits"]["A"]["review_ms"], [2])

    def test_whitespace_in_settlement_ref_or_unit_only_invalidates_usage(self):
        plan, log = observed()
        baseline = efficiency.measure(plan, log)
        self.assertEqual(baseline["accepted"], 3)
        self.assertEqual(baseline["waits"]["A"]["merge_ms"], 2)
        self.assertEqual(baseline["usage"], {
            "runner-ms": dict(total=18, per_accepted=6),
            "model-input-tokens": dict(total=90, per_accepted=30)})
        for field in ("ref", "unit"):
            for left, right in ((" ", ""), ("", "\t")):
                with self.subTest(field=field, left=left, right=right):
                    altered = deepcopy(log)
                    postings = altered["changes"]["A"]["usage"]
                    posting = postings[0]
                    extra = posting | {"ref": "additional-runner"}
                    extra[field] = left + posting[field] + right
                    postings.append(extra)
                    self.assertEqual(efficiency.measure(plan, altered), baseline | {"usage": None})

    def test_invisible_boundary_in_settlement_ref_or_unit_only_invalidates_usage(self):
        plan, log = observed()
        baseline = efficiency.measure(plan, log)
        dedup = deepcopy(log)
        dedup["changes"]["A"]["usage"].append(dict(dedup["changes"]["A"]["usage"][0]))
        self.assertEqual(efficiency.measure(plan, dedup), baseline)
        for field in ("ref", "unit"):
            for char in ("\u200b", "\ufeff"):
                for mode, value in (
                    ("leading", char + log["changes"]["A"]["usage"][0][field]),
                    ("trailing", log["changes"]["A"]["usage"][0][field] + char),
                    ("only", char),
                ):
                    with self.subTest(field=field, code=hex(ord(char)), mode=mode):
                        altered = deepcopy(log)
                        altered["changes"]["A"]["usage"][0][field] = value
                        self.assertEqual(efficiency.measure(plan, altered), baseline | {"usage": None})
                        if mode != "only":
                            appended = deepcopy(log)
                            posting = appended["changes"]["A"]["usage"][0]
                            extra = posting | {"ref": "additional-runner"}
                            extra[field] = value
                            appended["changes"]["A"]["usage"].append(extra)
                            self.assertEqual(efficiency.measure(plan, appended), baseline | {"usage": None})

    def test_reusing_a_settlement_on_another_request_is_ambiguous(self):
        plan, log = observed()
        log["changes"]["B"]["usage"].append(log["changes"]["A"]["usage"][0])
        report = efficiency.measure(plan, log)
        self.assertIsNone(report["usage"])
        self.assertEqual(report["accepted"], 3)

    def test_cumulative_and_child_charges_need_reconciliation(self):
        plan, log = observed()
        usage = log["changes"]["A"]["usage"]
        usage[1].update(scope="cumulative", includes=["child"])
        usage.append(dict(ref="child", unit=usage[1]["unit"], amount=6))
        report = efficiency.measure(plan, log)
        self.assertIsNone(report["usage"])
        self.assertEqual(report["accepted"], 3)
        self.assertEqual(report["waits"]["A"]["merge_ms"], 2)

    def test_review_request_from_before_repair_and_late_investigation(self):
        plan, log = observed()
        events = log["changes"]["A"]["events"]
        events[2]["investigation_started_ms"] = events[3]["at"] + 1
        events[-3]["requested_ms"] = events[3]["at"] - 1
        waits = efficiency.measure(plan, log)["waits"]["A"]
        self.assertEqual(waits["ci"], [dict(investigation_ms=None, repair_ms=4)])
        self.assertEqual(waits["review_ms"], [None])

    def test_deferred_failure_uses_its_original_time_for_ci_waits(self):
        plan, log = observed()
        events = log["changes"]["A"]["events"]
        start, repair, check = events[1], events[3], events[4]
        version = {key: check[key] for key in ("head", "tree")}
        events[4:] = [
            dict(kind="failed", at=8, ref="deferred-job", phase_ref=start["ref"],
                 investigation_started_ms=9, **version),
            dict(kind="failed", at=10, ref="current-job", phase_ref=repair["ref"],
                 investigation_started_ms=11, **version),
            check | dict(phase_ref=repair["ref"]),
            dict(kind="repair_started", at=14, ref="second-repair"),
        ]
        waits = efficiency.measure(plan, log)["waits"]["A"]
        self.assertEqual(waits["ci"], [dict(investigation_ms=1, repair_ms=4),
                                       dict(investigation_ms=1, repair_ms=6)])
        score = efficiency.metrics.measure(plan, log)["changes"]["A"]
        self.assertEqual((score["state"], score["repair_ms"]), ("check", [4, 4]))

    def test_deferred_jobs_exclude_other_versions_and_replays(self):
        plan, log = observed()
        events = log["changes"]["A"]["events"]
        start, repair, check = events[1], events[3], events[4]
        version = {key: check[key] for key in ("head", "tree")}
        phase_ref = start["ref"]
        first = dict(kind="failed", at=8, ref="first-deferred", phase_ref=phase_ref,
                     investigation_started_ms=15, **version)
        second = dict(kind="failed", at=9, ref="second-deferred", phase_ref=phase_ref,
                      investigation_started_ms=14, **version)
        events[4:] = [
            first, second, check | dict(phase_ref=repair["ref"]),
            dict(kind="failed", at=13, ref="unrelated-late", phase_ref=phase_ref,
                 investigation_started_ms=13, head="d" * 40, tree="e" * 40),
            dict(kind="repair_started", at=16, ref="second-repair"),
            deepcopy(second),
        ]
        waits = efficiency.measure(plan, log)["waits"]["A"]
        self.assertEqual(waits["ci"], [dict(investigation_ms=1, repair_ms=4),
                                       dict(investigation_ms=6, repair_ms=8)])
        timelines = {}
        score = efficiency.metrics.measure(plan, log, timelines=timelines)["changes"]["A"]
        self.assertEqual((score["state"], score["repair_ms"]), ("check", [4, 8]))
        self.assertEqual([event["ref"] for event in timelines["A"] if event["kind"] == "failed"],
                         [events[2]["ref"], first["ref"], second["ref"]])

    def test_objections_after_an_approval_survive_until_repair(self):
        cases = (("reviewed", "failed", "failed", [(3, 7)], [2]),
                 ("checked", "rejected", "failed", [(2, 6)], [1]),
                 ("checked", "rejected", "rejected", [], [1, 2]),
                 ("checked", "failed", "rejected", [(6, 7)], [2]))
        for approval, first, second, ci, reviews in cases:
            for explicit in (False, True):
                with self.subTest(approval=approval, first=first, second=second, explicit=explicit):
                    plan, log = observed()
                    events = log["changes"]["A"]["events"]
                    version = {k: events[4][k] for k in ("head", "tree")}
                    if explicit:
                        version["phase_ref"] = events[1]["ref"]
                    def signal(kind, at, **extra):
                        return dict(kind=kind, at=at, ref=f"signal-{at}", **version, **extra)
                    last = signal(second, 6, requested_ms=4, investigation_started_ms=8)
                    events[2:4] = [
                        signal(approval, 4, requested_ms=2, independent=True, expires=30),
                        signal(first, 5, requested_ms=4, investigation_started_ms=11),
                        last, deepcopy(last), dict(kind="repair_started", at=12, ref="retry")]
                    for event, at in zip(events[7:], (14, 15, 18, 24)):
                        event.update(at=at, phase_ref="retry")
                    waits = efficiency.measure(plan, log)["waits"]["A"]
                    self.assertEqual([(x["investigation_ms"], x["repair_ms"]) for x in waits["ci"]], ci)
                    self.assertEqual(waits["review_ms"], reviews + [2])
                    result = efficiency.metrics.measure(plan, log)["changes"]["A"]
                    self.assertEqual((result["state"], result["repair_ms"]), ("autonomous", [7]))

    def test_intervening_objection_does_not_erase_the_disputed_version(self):
        for kind in ("failed", "rejected"):
            for middle in ({}, dict(head="b"*40, tree="c"*40)):
                for withdraw in (False, True):
                    with self.subTest(kind=kind, middle=middle, withdraw=withdraw):
                        plan, log = observed()
                        events = log["changes"]["A"]["events"]
                        version = dict(head="e"*40, tree="f"*40)
                        prefix = [dict(kind="checked", ref="check", at=3, **version)]
                        if withdraw:
                            prefix = [dict(kind="reviewed", ref="review", at=3, independent=True,
                                           expires=20, requested_ms=2, **version),
                                      dict(kind="revoked", ref="withdraw", at=4, **version)]
                        objections = [dict(kind=kind, at=at, ref=f"job-{at}", requested_ms=at-1,
                                           investigation_started_ms=7 if at == 7 else 9, **output)
                                      for at, output in enumerate((version, middle, version), 5)]
                        events[2:] = prefix + objections + [deepcopy(objections[-1]), events[3] | dict(at=10)]
                        waits = efficiency.measure(plan, log)["waits"]["A"]
                        self.assertEqual(waits["ci"], [dict(investigation_ms=2, repair_ms=5)]
                                         if kind == "failed" else [])
                        self.assertEqual(waits["review_ms"], ([1] if withdraw else []) + ([1, 1, 1] if kind == "rejected" else []))

    def test_current_failure_identifies_the_output_even_before_approval(self):
        for old, new in (("failed", "failed"), ("rejected", "failed"),
                         ("failed", "rejected"), ("rejected", "rejected")):
            for late in (False, True):
                with self.subTest(old=old, new=new, late=late):
                    plan, log = observed()
                    events = log["changes"]["A"]["events"]
                    earlier, now = events[1]["ref"], events[3]["ref"]
                    signals = [(old, earlier), (new, now)]
                    if late:
                        signals.reverse()
                    pair = [dict(kind=kind, ref=f"job-{at}", at=at, phase_ref=phase,
                                 head=("e" if phase == earlier else "f")*40,
                                 tree="d"*40, investigation_started_ms=12, requested_ms=7)
                            for at, (kind, phase) in enumerate(signals, 8)]
                    events[4:] = pair + [deepcopy(pair[0]), dict(kind="repair_started", ref="fix", at=14)]
                    waits = efficiency.measure(plan, log)["waits"]["A"]
                    first = next((e["at"] for e in pair if e["kind"] == "failed"), None)
                    self.assertEqual(waits["ci"][1:], [] if first is None else
                                     [dict(investigation_ms=12-first, repair_ms=14-first)])
                    self.assertEqual(waits["review_ms"], [e["at"]-7 for e in pair if e["kind"] == "rejected"])
                    row = efficiency.metrics.measure(plan, log)["changes"]["A"]
                    self.assertEqual(row["repair_ms"], [4, 6 if late else 5])

    def test_later_objections_follow_the_disputed_output_across_attempts(self):
        for old_head, old_tree, same in (("a", "e", True), ("e", "a", True), ("e", "f", False)):
            with self.subTest(head=old_head, tree=old_tree):
                plan, log = observed()
                events = log["changes"]["A"]["events"]
                previous = events[1]["ref"]
                current = dict(phase_ref=events[3]["ref"], head="a"*40, tree="a"*40)
                late = dict(phase_ref=previous, head=old_head*40, tree=old_tree*40)
                events[4:] = [dict(kind="checked", ref="current", at=8, **current),
                              dict(kind="failed", ref="first", at=9, investigation_started_ms=13, **current),
                              dict(kind="failed", ref="late", at=10, investigation_started_ms=11, **late),
                              dict(kind="rejected", ref="late-review", at=12, requested_ms=2, **late),
                              dict(kind="repair_started", ref="repair", at=14)]
                waits = efficiency.measure(plan, log)["waits"]["A"]
                self.assertEqual(waits["ci"][-1], dict(investigation_ms=2 if same else 4, repair_ms=5))
                self.assertEqual(waits["review_ms"], [None] if same else [])

    def test_withdrawal_removes_approval_without_losing_current_failures(self):
        for order in ("withdraw", "withdraw-extra", "pending", "restore", "recommit", "recommit-ci"):
            with self.subTest(order=order):
                plan, log = observed()
                events = log["changes"]["A"]["events"]
                def signal(kind, at, head="e", tree="e", **extra):
                    return dict(kind=kind, at=at, head=head*40, tree=tree*40,
                                ref=f"event-{at}", phase_ref=events[1]["ref"], **extra)
                review = signal("reviewed", 3, independent=True, expires=40)
                first = signal("checked", 3)
                failure = signal("failed", 5, investigation_started_ms=5)
                sequence = [review, signal("revoked", 4), failure]
                if order == "withdraw-extra":
                    sequence.append(dict(kind="failed", at=6, ref="job"))
                if order == "restore":
                    sequence = [first, signal("reviewed", 4, "f", "f", independent=True, expires=40),
                                failure, signal("revoked", 6, "f", "f"), signal("failed", 7)]
                if order.startswith("recommit"):
                    kind = "failed" if order == "recommit-ci" else "rejected"
                    sequence = [first, signal(kind, 4, head="f"), failure]
                retry = events[3] | dict(at=10)
                events[2:] = sequence + ([] if order == "pending" else [retry, *events[4:]])
                waits = efficiency.measure(plan, log)["waits"]["A"]
                delay = int(order == "recommit-ci")
                self.assertEqual(waits["ci"], [dict(investigation_ms=delay,
                                 repair_ms=None if order == "pending" else 5 + delay)])
                row = efficiency.metrics.measure(plan, log)["changes"]["A"]
                self.assertEqual(row["state"], "repair" if order == "pending" else "autonomous")

    def test_deferred_verdict_uses_the_request_boundary_at_the_original_time(self):
        plan, log = observed()
        events = log["changes"]["A"]["events"]
        other = dict(head="e" * 40, tree="f" * 40)
        events[2:] = [events[4] | other | dict(at=3, ref="old-check"),
                      events[5] | dict(at=4, requested_ms=3),
                      dict(kind="rejected", at=6, requested_ms=3, ref="old-rejection", **other),
                      dict(kind="revoked", at=7, ref="withdraw"),
                      events[4] | other | dict(at=8),
                      dict(kind="repair_started", at=12, ref="retry")]
        self.assertEqual(efficiency.measure(plan, log)["waits"]["A"]["review_ms"], [1, 3])

    def test_every_deferred_verdict_is_timed_once_when_its_version_returns(self):
        cases = (("failed", "rejected", [4]), ("rejected", "failed", [3]),
                 ("rejected", "rejected", [3, 4]))
        for first, second, expected in cases:
            with self.subTest(first=first, second=second):
                plan, log = observed()
                events = log["changes"]["A"]["events"]
                check = events[4]
                prior = dict(head="e" * 40, tree="f" * 40)
                objections = [dict(kind=kind, ref=f"prior-{at}", at=at, requested_ms=2, **prior)
                              for at, kind in enumerate((first, second), 5)]
                events[2:] = [check | prior | dict(at=3, ref="prior-check"), check | dict(at=4),
                              *objections,
                              check | prior | dict(at=7, ref="restore"), deepcopy(objections[-1]),
                              dict(kind="repair_started", at=8, ref="repair")]
                waits = efficiency.measure(plan, log)["waits"]["A"]
                self.assertEqual(waits["review_ms"], expected)
                self.assertEqual([item["repair_ms"] for item in waits["ci"]],
                                 [8 - e["at"] for e in objections if e["kind"] == "failed"])
                self.assertEqual(efficiency.metrics.measure(plan, log)["changes"]["A"]["repair_ms"], [3])

    def test_first_valid_investigation_across_jobs_before_one_repair(self):
        for first, second, delay in ((6, 5, 2), (None, 4, 1), (6, 3, 3), (8, 7, 4), (True, 8, None)):
            with self.subTest(first=first, second=second):
                plan, log = observed()
                events = log["changes"]["A"]["events"]
                events[2]["investigation_started_ms"] = first
                events.insert(3, dict(kind="failed", at=4, ref="job2", investigation_started_ms=second))
                waits = efficiency.measure(plan, log)["waits"]["A"]
                self.assertEqual(waits["ci"], [dict(investigation_ms=delay, repair_ms=4)])

    def test_open_incident_uses_only_its_own_jobs_through_observation_end(self):
        plan, log = observed()
        events = log["changes"]["A"]["events"]
        events[4:] = [dict(kind="failed", at=9, ref="retry1", investigation_started_ms=101),
                      dict(kind="failed", at=10, ref="retry2", investigation_started_ms=100)]
        waits = efficiency.measure(plan, log)["waits"]["A"]
        self.assertEqual(waits["ci"], [dict(investigation_ms=1, repair_ms=4),
                                       dict(investigation_ms=91, repair_ms=None)])

    def test_rejected_review_and_recheck_are_separate_from_ci_failures(self):
        plan, log = observed()
        events = log["changes"]["A"]["events"]
        events[2] = dict(kind="rejected", ref="verdict", at=3, requested_ms=2)
        waits = efficiency.measure(plan, log)["waits"]["A"]
        self.assertEqual(waits["review_ms"], [1, 2])
        self.assertEqual(waits["ci"], [])

    def test_pending_investigation_is_never_a_repair(self):
        plan, log = observed()
        events = log["changes"]["A"]["events"]
        del events[3:]
        report = efficiency.measure(plan, log)
        self.assertEqual(report["waits"]["A"]["ci"], [dict(investigation_ms=1, repair_ms=None)])
        self.assertEqual(report["usage"]["runner-ms"], dict(total=18, per_accepted=9))
        events[-1]["investigation_started_ms"] = log["through_ms"] + 1
        result = efficiency.measure(plan, log)["waits"]["A"]["ci"][0]
        self.assertIsNone(result["investigation_ms"])

    def test_receipts_survive_missing_activity_with_or_without_intervention(self):
        for assisted in (False, True):
            with self.subTest(assisted=assisted):
                plan, log = observed()
                if assisted:
                    log["changes"]["A"]["events"].append(
                        dict(kind="intervention", at=25, ref="helped"))
                log["windows"] = log["windows"][3:]
                report = efficiency.measure(plan, log)
                self.assertEqual(report["accepted"], 3)
                self.assertEqual(report["usage"]["runner-ms"], dict(total=18, per_accepted=6))
                self.assertEqual(report["observed"]["unknown_ms"], 18)

    def test_empty_windows_preserve_valid_receipts_but_not_pending_or_incomplete(self):
        plan, log = observed()
        log["windows"] = []
        log["changes"]["B"]["events"].pop()
        report = efficiency.measure(plan, log)
        self.assertEqual(report["accepted"], 2)
        self.assertEqual(report["usage"]["runner-ms"], dict(total=18, per_accepted=9))
        self.assertEqual(report["observed"]["unknown_ms"], log["through_ms"])
        self.assertIsNone(report["observed"]["parallel_rate"])
        log["changes"]["C"]["complete"] = False
        report = efficiency.measure(plan, log)
        self.assertEqual(report["accepted"], 1)
        self.assertIsNone(report["usage"])

    def test_duplicate_claims_exclude_every_matching_receipt_despite_missing_activity(self):
        for field in ("head", "tree"):
            for damage in ("none", "wrong-recipient"):
                with self.subTest(field=field, damage=damage):
                    plan, log = observed()
                    log["windows"] = []
                    for key in "AB":
                        for event in log["changes"][key]["events"][-4:]:
                            event[field] = "d" * 40
                    if damage == "wrong-recipient":
                        log["changes"]["B"]["events"][-1]["recipient"] = "someone-else"
                    report = efficiency.measure(plan, log)
                    self.assertEqual(report["accepted"], 1)
                    if damage == "none":
                        self.assertEqual(report["usage"]["runner-ms"],
                                         dict(total=18, per_accepted=18))
                    else:
                        self.assertIsNone(report["usage"])

    def test_zero_ms_receipt_counts_without_activity_and_wrong_version_does_not(self):
        plan, log = observed()
        log["windows"] = []
        a, b, c = (log["changes"][key]["events"] for key in "ABC")
        a[-1]["at"] = a[-2]["at"]
        b[-1]["tree"] = "e" * 40
        c.pop()
        self.assertEqual(efficiency.measure(plan, log)["accepted"], 1)

    def test_null_window_is_invalid(self):
        plan, log = observed()
        log["windows"] = [None]
        with self.assertRaises((TypeError, ValueError)):
            efficiency.measure(plan, log)

    def test_unassigned_wall_time_and_serial_reasons(self):
        plan, log = example()
        log["windows"][1].update(serial_reason="dispatch")
        observed = efficiency.measure(plan, log)["observed"]
        self.assertEqual(observed["serial_ms"], {"dispatch": 8})
        self.assertEqual(observed["unassigned_ms"], 12)
        self.assertEqual(observed["parallel_rate"], 8/18)
        self.assertEqual([observed[k] for k in ("parallel_use", "undecided_ms", "worker_wait_ms")],
                         ["unknown", 60, 0])
        log["windows"].pop(0)
        del log["windows"][0]["serial_reason"]
        observed = efficiency.measure(plan, log)["observed"]
        self.assertEqual(observed["serial_ms"], {"unknown": 8})
        self.assertEqual(observed["unknown_ms"], 2)
        log["windows"] = []
        observed = efficiency.measure(plan, log)["observed"]
        self.assertIsNone(observed["unassigned_ms"])
        self.assertEqual([observed[k] for k in ("parallel_use", "undecided_ms", "worker_wait_ms")],
                         ["unknown", None, None])
        self.assertIsNone(observed["serial_ms"])


if __name__ == "__main__":
    unittest.main()
