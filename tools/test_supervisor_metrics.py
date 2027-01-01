"""Synthetic recorder example. References identify events in a private ledger."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import supervisor_metrics as metrics


def example(mode="trial"):
    plan = dict(mode=mode, fixed_ms=0, config="host-1-settings-2-roster-3", changes=[])
    observed = dict(through_ms=100, changes={}, windows=[
        dict(begin=0, end=2, eligible={"A": "w1", "B": "w2"}, running=[]),
        dict(begin=2, end=10, eligible={"A": "w1", "B": "w2"}, running=["A"]),
        dict(begin=10, end=18, eligible={"A": "w1", "B": "w2"}, running=["A", "B"]),
        dict(begin=18, end=26, eligible={"B": "w2"}, running=["B"]),
        dict(begin=26, end=60, eligible={}, running=[]),
        dict(begin=60, end=62, eligible={"C": "w1"}, running=[]),
        dict(begin=62, end=78, eligible={"C": "w1"}, running=["C"]),
        dict(begin=78, end=100, eligible={}, running=[]),
    ])
    for key, offset in zip("ABC", (0, 8, 60)):
        item = dict(id=key, request=key + "-v1", target="base-" + key, recipient="owner")
        plan["changes"].append(item)
        version = dict(head=key.lower()*40, tree=f"{offset + 1:040x}")

        def event(kind, at, **extra):
            return dict(kind=kind, at=offset + at, ref=key + "-" + kind, **extra)

        events = [event("reserved", 1), event("started", 2), event("failed", 3),
                  event("repair_started", 7), event("checked", 12, **version),
                  event("reviewed", 15, **version, independent=True, expires=offset + 28),
                  event("completed", 18, **version), event("received", 24, **version, recipient="owner")]
        observed["changes"][key] = dict(request=item["request"], target=item["target"], config=plan["config"],
                                         mode=mode, complete=True, events=events)
    return plan, observed


class Metrics(unittest.TestCase):
    def test_trial_and_replay(self):
        plan, records = example()
        records["changes"]["A"]["events"] *= 2
        before = deepcopy(records)
        report = metrics.measure(plan, records)
        self.assertEqual(records, before)
        self.assertTrue(report["consecutive"])
        self.assertFalse(report["live_confirmed"])
        self.assertIsNone(report["handoff_resume_ms"])
        self.assertEqual(report["changes"]["A"]["repair_ms"], [4])
        self.assertEqual(report["changes"]["A"]["receipt_ms"], 6)
        self.assertEqual(report["capacity"], dict(unassigned_ms=12, dispatch_wait_ms={"A": 2, "B": 10, "C": 2},
                         unknown_ms=0, possible_ms=18, parallel_ms=8, parallel_rate=8/18))
        self.assertEqual([r["active_ms"] for r in report["changes"].values()], [16, 16, 16])
        self.assertEqual(report["changes"]["A"]["phase_active_ms"], [1, 5])

    def test_only_running_in_each_production_phase_counts(self):
        # A starts at 2, fails at 3, repairs at 7, passes CI at 12 and completes at 18.
        for runs, expected in (
            ([(12, 18)], [0, 0]), ([(7, 12)], [0, 5]), ([(2, 7), (12, 18)], [1, 0]),
            ([(2, 3), (11, 12)], [1, 1]),
        ):
            with self.subTest(runs=runs):
                plan, records = example("live")
                records["windows"] = [
                    dict(begin=i, end=i+1, eligible={"A": "w1", "B": "w2", "C": "w3"},
                         running=["B", "C"] + (["A"] if any(a <= i < b for a, b in runs) else []))
                    for i in range(100)]
                report = metrics.measure(plan, records)
                row = report["changes"]["A"]
                self.assertGreater(row["active_ms"], 0)
                self.assertEqual(row["phase_active_ms"], expected)
                self.assertEqual(report["live_confirmed"], all(expected))
                self.assertEqual((report["autonomous"], report["planned"]), (2 + all(expected), 3))

    def test_repeating_evidence_cannot_count_late_work_in_either_order(self):
        for first in ("checked", "reviewed"):
            for late in (True, False):
                with self.subTest(first=first, late=late):
                    plan, records = example("live")
                    events = records["changes"]["A"]["events"]
                    del events[2:4]  # No repair.
                    early = next(e for e in events if e["kind"] == first)
                    events.insert(2, early | dict(at=10 if late else 11, ref="first"))
                    records["windows"][1]["running"] = []  # A runs from 10 to 18.
                    report = metrics.measure(plan, records)
                    self.assertEqual(report["live_confirmed"], not late)
                    self.assertEqual(report["changes"]["A"]["phase_active_ms"], [0 if late else 1])

    def test_repair_needs_fresh_checks_and_independent_review(self):
        for index in (4, 5):
            plan, records = example("live")
            events = records["changes"]["A"]["events"]
            events.insert(3, events.pop(index) | dict(at=6))
            self.assertEqual(metrics.measure(plan, records)["autonomous"], 2)
        plan, records = example("live")
        events = records["changes"]["A"]["events"]
        events[4], events[5] = events[5] | dict(at=11), events[4]
        self.assertTrue(metrics.measure(plan, records)["live_confirmed"])

    def test_a_second_repair_cannot_cover_an_idle_first_repair(self):
        plan, records = example("live")
        events = records["changes"]["A"]["events"]
        events[4:4] = [dict(kind="rejected", at=8, ref="reject"),
                       dict(kind="repair_started", at=9, ref="fix-again")]
        self.assertTrue(metrics.measure(plan, records)["live_confirmed"])
        records["windows"][1:2] = [
            records["windows"][1] | dict(end=7),
            records["windows"][1] | dict(begin=7, running=[])]
        row = metrics.measure(plan, records)["changes"]["A"]
        self.assertEqual(row["phase_active_ms"], [1, 0, 2])
        self.assertEqual(row["state"], "no-observed-repair")
        del events[5]
        self.assertEqual(metrics.measure(plan, records)["autonomous"], 2)

    def test_recommit_does_not_extend_a_phase_for_the_same_content(self):
        for repair in (False, True):
            for first in ("checked", "reviewed"):
                for changed in ("head", "tree"):
                    with self.subTest(repair=repair, first=first, changed=changed):
                        plan, records = example("live")
                        events = records["changes"]["A"]["events"]
                        early = next(e for e in events if e["kind"] == first)
                        if not repair:
                            del events[2:4]
                        at = 8 if repair else 5
                        events.insert(-4, early | {"at": at, "ref": "earlier", changed: "e"*40})
                        row = records["windows"][1]
                        records["windows"][1:2] = [
                            row | dict(end=at, running=["A"] if repair else []),
                            row | dict(begin=at)]
                        if repair:
                            records["windows"][1:2] = [row | dict(end=3),
                                                        row | dict(begin=3, end=at, running=[])]
                        out = metrics.measure(plan, records)
                        self.assertFalse(out["live_confirmed"])
                        self.assertEqual(out["changes"]["A"]["phase_active_ms"], [1, 0] if repair else [0])

    def test_repair_ignores_prior_phase_signals_not_current_ones(self):
        for signal in ("failed", "rejected", "checked", "reviewed", "revoked"):
            plan, records = example("live")
            events = records["changes"]["A"]["events"]
            old = dict(head="e"*40, tree="f"*40)
            events[2].update(old)
            late = dict(old, kind=signal, at=16, ref="late", independent=True, expires=30)
            events.insert(-2, late)
            self.assertTrue(metrics.measure(plan, records)["live_confirmed"], signal)
            late.update(head=events[-2]["head"], tree=events[-2]["tree"])
            if signal in ("failed", "rejected", "revoked"):
                self.assertFalse(metrics.measure(plan, records)["live_confirmed"], signal)

    def test_late_objection_to_the_delivered_content_survives_a_retry(self):
        for signal in ("rejected", "failed", "revoked"):
            for tagged in (True, False):
                for changed in (None, "head", "tree", "both"):
                    with self.subTest(signal=signal, tagged=tagged, changed=changed):
                        plan, records = example("live")
                        events = records["changes"]["A"]["events"]
                        old = {k: "e"*40 if changed in (k, "both") else events[4][k]
                               for k in ("head", "tree")}
                        events[2].update(old)
                        for event in events[4:]:
                            event["phase_ref"] = events[3]["ref"]
                        late = dict(old, kind=signal, ref="late", at=16)
                        if tagged:
                            late["phase_ref"] = events[1]["ref"]
                        events.insert(-2, late)
                        self.assertEqual(metrics.measure(plan, records)["live_confirmed"], changed == "both")
                        if changed == "both":
                            continue
                        events.remove(late)
                        events.insert(-1, late | dict(at=19))
                        self.assertFalse(metrics.measure(plan, records)["live_confirmed"])

    def test_repair_after_early_or_late_objection_to_same_artifact(self):
        for kind in ("failed", "rejected"):
            for at in (9, 11):
                for tagged in (False, True):
                    for signal in ("checked", "reviewed"):
                        with self.subTest(kind=kind, at=at, tagged=tagged, signal=signal):
                            plan, records = example("live")
                            events = records["changes"]["A"]["events"]
                            old = dict(head="c"*40, tree="d"*40)
                            events[2].update(old)
                            result = dict(old, kind=signal, ref="again", at=10, head="e"*40,
                                          phase_ref=events[3]["ref"], independent=True, expires=30)
                            late = dict(old, kind=kind, ref="late", at=at)
                            if tagged:
                                late["phase_ref"] = events[1]["ref"]
                            final = events[4:]
                            events[4:] = sorted([result, late], key=lambda row: row["at"])
                            waiting = metrics.measure(plan, records)["changes"]["A"]
                            self.assertEqual(waiting["state"], "repair")
                            self.assertEqual(waiting["pending_repair_ms"], 100-at)
                            events.append(dict(kind="repair_started", ref="again-fix", at=11))
                            events.extend(final)
                            report = metrics.measure(plan, records)
                            self.assertTrue(report["live_confirmed"])
                            row = report["changes"]["A"]
                            self.assertEqual(row["repair_ms"], [4, 11-at])
                            self.assertEqual(row["phase_active_ms"], [1, min(10, at)-7, 1])

    def test_late_objection_to_superseded_recheck_does_not_block_delivery(self):
        for kind in ("failed", "rejected", "revoked"):
            for tagged in (False, True):
                plan, records = example("live")
                events = records["changes"]["A"]["events"]
                old = dict(head="e"*40, tree="f"*40)
                events[2].update(old)
                events.insert(4, dict(old, kind="checked", ref="again", at=9, phase_ref=events[3]["ref"]))
                late = dict(old, kind=kind, at=16, ref="late")
                if tagged:
                    late["phase_ref"] = events[1]["ref"]
                events.insert(-2, late)
                self.assertTrue(metrics.measure(plan, records)["live_confirmed"])

    def test_interleaved_obsolete_verdicts_cannot_invalidate_a_replacement(self):
        # Both signals for O can arrive around the first signal for X.
        for kind in ("failed", "rejected", "revoked"):
            for source in (None, 1, 3):
                for first in ("checked", "reviewed"):
                    for order in ("OOXN", "OXON", "OXNO", "OOXXN"):
                        with self.subTest(kind=kind, source=source, first=first, order=order):
                            plan, records = example("live")
                            events = records["changes"]["A"]["events"]
                            old = dict(head="e"*40, tree="f"*40)
                            events[2].update(old)
                            pair = sorted(events[4:6], key=lambda e: e["kind"] != first)
                            signals = {"X": list(pair), "O": [e | old for e in pair],
                                       "N": [dict(old, kind=kind)]}
                            if source:
                                signals["N"][0]["phase_ref"] = events[source]["ref"]
                            stream = order + "X" * (2-order.count("X"))
                            events[4:6] = []
                            for at, side in enumerate(stream, 8):
                                event = signals[side].pop(0)
                                if side != "N":
                                    event["phase_ref"] = events[3]["ref"]
                                events.insert(-2, event | dict(at=at, ref=f"signal-{at}"))
                            self.assertTrue(metrics.measure(plan, records)["live_confirmed"])

    def test_reused_result_needs_phase_on_each_signal_in_both_orders(self):
        for reverse in (False, True):
            for missing in (4, 5, 6, 7):
                for changed in ("head", "tree", None):
                    with self.subTest(reverse=reverse, missing=missing, changed=changed):
                        plan, records = example("live")
                        events = records["changes"]["A"]["events"]
                        events[2].update({k: "e"*40 if k == changed else events[4][k]
                                          for k in ("head", "tree")})
                        if reverse:
                            events[4], events[5] = events[5] | dict(at=12), events[4] | dict(at=15)
                        for event in events[4:]:
                            event["phase_ref"] = events[3]["ref"]
                        self.assertTrue(metrics.measure(plan, records)["live_confirmed"])
                        events[missing].pop("phase_ref")
                        out = metrics.measure(plan, records)
                        self.assertEqual((out["autonomous"], out["planned"]), (2, 3))
                        self.assertFalse(out["live_confirmed"])

    def test_unmatched_legacy_revocation_still_identifies_the_old_output(self):
        for reverse in (False, True):
            for changed in (None, "head", "tree"):
                for missing in (0, 1, 2, 3, None):
                    with self.subTest(reverse=reverse, changed=changed, missing=missing):
                        plan, records = example("live")
                        events = records["changes"]["A"]["events"]
                        if reverse:
                            events[4], events[5] = events[5] | dict(at=12), events[4] | dict(at=15)
                        finals = events[4:]
                        old = {k: "e"*40 if k == changed else finals[0][k] for k in ("head", "tree")}
                        events[2]["at"] = 5
                        events.insert(2, dict(old, kind="revoked", at=3, ref="withdraw"))
                        for final in finals:
                            final["phase_ref"] = "A-repair_started"
                        self.assertTrue(metrics.measure(plan, records)["live_confirmed"])
                        for final in (finals if missing is None else [finals[missing]]):
                            final.pop("phase_ref")
                        out = metrics.measure(plan, records)
                        self.assertEqual((out["autonomous"], out["planned"]), (2, 3))
                        self.assertFalse(out["live_confirmed"])

    def test_late_identification_of_an_earlier_artifact_binds_every_retry(self):
        for kind in ("checked", "reviewed", "rejected", "failed", "revoked"):
            for changed in (None, "head", "tree"):
                for at in ((9, 13, 16, 20) if kind in ("checked", "reviewed", "revoked") else (9,)):
                    for missing in (0, 1, 2, 3):
                        with self.subTest(kind=kind, changed=changed, at=at, missing=missing):
                            plan, records = example("live")
                            events = records["changes"]["A"]["events"]
                            finals = events[4:]
                            old = {k: "e"*40 if k == changed else finals[0][k] for k in ("head", "tree")}
                            events.insert(4, dict(old, kind=kind, ref="old", at=at, phase_ref=events[1]["ref"],
                                                  independent=True, expires=30))
                            phase = events[3]["ref"]
                            if kind in ("failed", "rejected"):
                                phase = "third"
                                events[5:5] = [dict(kind="failed", ref="second", at=10),
                                               dict(kind="repair_started", ref=phase, at=11)]
                            events.sort(key=lambda event: event["at"])
                            for final in finals:
                                final["phase_ref"] = phase
                            # A matching revocation after approval requires a fresh review.
                            if kind == "revoked" and at > 15:
                                self.assertFalse(metrics.measure(plan, records)["live_confirmed"])
                                continue
                            self.assertTrue(metrics.measure(plan, records)["live_confirmed"])
                            finals[missing].pop("phase_ref")
                            self.assertFalse(metrics.measure(plan, records)["live_confirmed"])

    def test_only_known_earlier_attempts_can_be_discarded(self):
        plan, records = example("live")
        events = records["changes"]["A"]["events"]
        late = dict(kind="rejected", at=9, ref="late", phase_ref=events[1]["ref"])
        events.insert(4, late)
        self.assertFalse(metrics.measure(plan, records)["live_confirmed"])
        late.update(head=events[5]["head"], tree=events[5]["tree"])
        self.assertFalse(metrics.measure(plan, records)["live_confirmed"])
        late.update(head="e"*40, tree="f"*40)
        self.assertTrue(metrics.measure(plan, records)["live_confirmed"])
        for ref in ("unknown", events[3]["ref"]):
            late["phase_ref"] = ref
            self.assertFalse(metrics.measure(plan, records)["live_confirmed"])

    def test_retry_on_identical_revision_needs_current_attempt_evidence(self):
        plan, records = example("live")
        events = records["changes"]["A"]["events"]
        events[2].update(head=events[4]["head"], tree=events[4]["tree"])
        self.assertFalse(metrics.measure(plan, records)["live_confirmed"])
        for event in events[4:]:
            event["phase_ref"] = events[3]["ref"]
        self.assertTrue(metrics.measure(plan, records)["live_confirmed"])
        events[-1]["phase_ref"] = events[1]["ref"]
        self.assertFalse(metrics.measure(plan, records)["live_confirmed"])

    def test_previous_check_cannot_shorten_the_wrong_repair(self):
        plan, records = example("live")
        events = records["changes"]["A"]["events"]
        events[4:4] = [dict(kind="checked", head="e"*40, tree="f"*40, at=8, ref="old"),
                       dict(kind="rejected", head="d"*40, tree="c"*40, at=10, ref="rejected"),
                       dict(kind="repair_started", at=11, ref="fix-again")]
        row = records["windows"][1]
        records["windows"][1:2] = [row | dict(end=3), row | dict(begin=3, end=8, running=[]),
                                    row | dict(begin=8)]
        report = metrics.measure(plan, records)
        self.assertEqual(report["changes"]["A"]["phase_active_ms"], [1, 2, 1])
        self.assertTrue(report["live_confirmed"])

    def test_changed_target_and_result_after_completion(self):
        for index in (1, 3, 4, 5, 6, 7):
            plan, records = example("live")
            records["changes"]["A"]["events"][index]["target"] = "base-B"
            self.assertEqual(metrics.measure(plan, records)["autonomous"], 2)
        plan, records = example("live")
        events = records["changes"]["A"]["events"]
        events[-1:-1] = [events[4] | dict(at=19, ref="changed", tree="f"*40),
                         events[4] | dict(at=20, ref="restored")]
        self.assertEqual(metrics.measure(plan, records)["autonomous"], 2)

    def test_assisted_receipt_also_needs_unique_observed_work(self):
        plan, records = example("live")
        a, b, c = (records["changes"][k]["events"] for k in "ABC")
        for events in (a, b):
            events.append(dict(kind="intervention", at=99, ref=events[0]["ref"]+"-help"))
        for event in b[4:-1]:
            event["tree"] = c[-1]["tree"]
        records["windows"][1]["running"] = []
        result = metrics.measure(plan, records)["changes"]
        self.assertEqual(result["A"]["state"], "no-observed-work")
        self.assertEqual(result["B"]["state"], "duplicate-result")
        self.assertEqual(result["B"]["interventions"], 1)
        self.assertEqual(result["C"]["state"], "duplicate-result")

    def test_guidance_example(self):
        plan, records = example("live")
        a, b, c = (records["changes"][key]["events"] for key in "ABC")
        a.insert(-1, dict(kind="decision", at=19, ref="planned"))
        b.insert(-1, dict(kind="intervention", at=29, ref="reminder"))
        c.pop()
        report = metrics.measure(plan, records)
        self.assertEqual(report["rate"], 1/3)
        self.assertFalse(report["consecutive"])
        self.assertEqual(report["changes"]["B"]["interventions"], 1)
        self.assertEqual(report["changes"]["C"]["pending_receipt_ms"], 22)

    def test_booking_and_open_failure(self):
        plan, records = example()
        del records["changes"]["A"]["events"][1:]
        del records["changes"]["B"]["events"][3:]
        del records["changes"]["C"]
        report = metrics.measure(plan, records)
        self.assertEqual(report["autonomous"], 0)
        self.assertEqual(report["changes"]["A"]["state"], "not-started")
        self.assertEqual(report["changes"]["B"]["pending_repair_ms"], 89)
        self.assertEqual(report["changes"]["C"]["state"], "unobserved")

    def test_invalid_evidence_does_not_close_that_change(self):
        for change, event, values in (
            ("A", None, dict(complete=False)), ("B", None, dict(mode="live")),
            ("C", None, dict(config="different")), ("A", None, dict(request="v2")),
            ("A", None, dict(target="old")), ("B", -1, dict(recipient="other")),
            ("C", -1, dict(head="old")), ("A", -4, dict(head="old")),
            ("A", -3, dict(independent=False)), ("A", -3, dict(expires=24)),
            ("A", -1, dict(at=101)), ("A", -1, dict(at=10)), ("A", 1, dict(ref="A-reserved")),
        ):
            with self.subTest(values=values):
                plan, records = example()
                run = records["changes"][change]
                (run if event is None else run["events"][event]).update(values)
                self.assertEqual(metrics.measure(plan, records)["autonomous"], 2)

    def test_revoked_review_duplicate_receipt_and_duplicate_plan(self):
        plan, records = example()
        records["changes"]["A"]["events"].insert(-1, dict(kind="revoked", at=20, ref="revoked"))
        events = records["changes"]["B"]["events"]
        events.append(events[-1] | {"ref": "other"})
        self.assertEqual(metrics.measure(plan, records)["autonomous"], 1)
        plan["changes"][1] = plan["changes"][0]
        with self.assertRaises(ValueError):
            metrics.measure(plan, records)

    def test_a_single_reversed_or_empty_window_is_refused(self):
        for needs in ([], ["A"]):
            for begin, end in ((50, 10), (10, 10)):
                plan, records = example()
                for item, after in zip(plan["changes"], ([], needs, [])):
                    item["after"] = after
                records.update(receipts="judged", windows=[dict(begin=begin, end=end, eligible={"A": "w"}, running=["A"])])
                with self.subTest(needs=needs, begin=begin), self.assertRaisesRegex(ValueError, "invalid windows"):
                    metrics.measure(plan, records)

    def test_windows_exclude_gaps_and_overlap(self):
        plan, records = example()
        records["windows"] = records["windows"][-3:]
        report = metrics.measure(plan, records)
        self.assertFalse(report["consecutive"])
        self.assertIsNone(report["capacity"]["parallel_rate"])
        self.assertEqual(report["capacity"]["unknown_ms"], 60)
        records["windows"] *= 2
        with self.assertRaises(ValueError):
            metrics.measure(plan, records)

    def test_running_work_before_a_receipt_is_no_opportunity(self):
        row = dict(begin=10, end=50, eligible={"A": "w1", "B": "w2", "C": "w3"}, running=["A", "B", "C"])

        def split(after, **received):
            results = {"A": {}, "B": {}, "C": {}} | {key: dict(received_ms=at) for key, at in received.items()}
            return metrics.opportunities([row], after, results, {})

        full = row | dict(blocked={}, unsure={})
        alone = full | dict(eligible={"A": "w1", "C": "w3"}, running=["A", "C"])
        early = alone | dict(blocked={"B": "dependency"})
        self.assertEqual(split({"A": [], "B": []}, A=99), [full])
        for at, expected in ((9, [full]), (10, [full]), (50, [early]), (51, [early]), (None, [early]),
                             *((at, [early | dict(end=at), full | dict(begin=at)]) for at in (11, 30, 49))):
            with self.subTest(at=at):
                self.assertEqual(split({"B": ["A"]}, A=at), expected)
        # Without a valid trace of A, nobody knows. Another receipt still to come settles it.
        self.assertEqual(split({"B": ["A"]}), [alone | dict(unsure={"B": True})])
        self.assertEqual(split({"B": ["A", "C"]}, C=30),
                         [early | dict(end=30), alone | dict(begin=30, unsure={"B": True})])

    def test_idle_work_that_contradicts_the_receipts_is_refused(self):
        results = {"A": dict(received_ms=30), "B": {}, "C": {}, "D": {}}
        for begin, end, needs, name, valid in (
                (10, 30, ["A"], "dependency", True), (10, 31, ["A"], "dependency", False),
                (30, 50, ["A"], "dependency", False), (30, 50, ["A"], "worker", True), (29, 50, ["A"], "worker", False),
                (30, 50, ["A"], "eligible", True), (29, 50, ["A"], "eligible", False), (10, 50, ["D"], "eligible", False),
                (10, 50, ["D"], "worker", True), (10, 50, ["D"], "dependency", False), (10, 30, ["A", "D"], "dependency", True),
                (10, 50, [], "eligible", True), (10, 50, [], "dependency", False),
                (10, 50, ["D"], "unsure", True), (10, 30, ["A"], "unsure", False), (30, 50, ["A"], "unsure", False),
                (30, 50, ["A", "D"], "unsure", True), (29, 50, ["A", "D"], "unsure", False), (10, 50, [], "unsure", False)):
            row = dict(begin=begin, end=end, eligible={"C": "w"}, running=["C"])
            row.update(dict(eligible={"B": "v", "C": "w"}) if name == "eligible" else
                       dict(unsure=["B"]) if name == "unsure" else dict(blocked={"B": name}))
            with self.subTest(begin=begin, end=end, needs=needs, name=name):
                call = lambda: metrics.opportunities([row], {"B": needs, "D": ["A"]}, results, {})
                if valid:
                    self.assertEqual(call(), [dict(blocked={}) | row | dict(unsure=dict.fromkeys(row.get("unsure", ()), False))])
                else:
                    self.assertRaisesRegex(ValueError, "contradicts", call)

    def test_indirect_prerequisites_are_declared_as_well(self):
        plan, _ = example()
        for item, needs in zip(plan["changes"], (["B"], ["C"], [])):
            item["after"] = needs
        self.assertEqual(metrics.prerequisites(plan["changes"]), {"A": ["B", "C"], "B": ["C"], "C": []})
        del plan["changes"][2]["after"]
        self.assertEqual(metrics.prerequisites(plan["changes"]), {"A": ["B", "C"], "B": ["C"]})

    def test_a_broken_record_only_affects_the_work_that_needs_it(self):
        broken = (lambda run: None, lambda run: [], lambda run: 1, lambda run: "", lambda run: run.update(complete=False) or run,
                  lambda run: run["events"][5].update(independent=False) or run,
                  lambda run: run["events"][-1].update(at=999) or run, lambda run: run["events"][-1].update(at=None) or run)
        for n, damage in enumerate(broken):
            plan, records = example()
            for item, needs in zip(plan["changes"], ([], ["A"], [])):
                item["after"] = needs
            records.update(receipts="judged", windows=[
                dict(begin=0, end=10, eligible={}, running=[], blocked={"C": "worker"}, unsure=["B"]),
                dict(begin=10, end=26, eligible={"B": "w2"}, running=["B"], blocked={"C": "worker"}),
                dict(begin=26, end=62, eligible={}, running=[], blocked={"C": "worker"}),
                dict(begin=62, end=78, eligible={"C": "w3"}, running=["C"]), dict(begin=78, end=100, eligible={}, running=[])])
            records["changes"]["A"] = damage(records["changes"]["A"])
            report = metrics.measure(plan, records)
            states = [row["state"] for row in report["changes"].values()]
            with self.subTest(n=n):
                self.assertEqual(states[1:], ["prerequisite-unknown", "autonomous"])
                self.assertNotIn(states[0], ("autonomous", "assisted"))
                self.assertEqual((report["parallel_use"], report["undecided_ms"]), ("unknown", 100))

    def test_an_early_start_needs_a_prerequisite(self):
        plan, records = example()
        for item in plan["changes"]:
            item["after"] = []
        records["changes"]["B"]["started_early"] = True
        self.assertEqual(metrics.measure(plan, records)["autonomous"], 3)

    def test_the_recorder_can_name_idle_work_of_unknown_order(self):
        plan, records = example()
        for item, needs in zip(plan["changes"], ([], [], ["A"])):
            item["after"] = needs
        records["receipts"] = "judged"
        records["changes"]["A"].update(complete=False, events=[])  # A cannot be judged, and C never starts.
        records["changes"]["C"]["events"] = records["changes"]["C"]["events"][:1]
        def rows(**extra):  # B keeps to its own start and completion.
            return [dict(begin=begin, end=end, eligible=dict.fromkeys(running or idle, "w2"), running=running,
                         blocked={"A": "worker"}) | extra
                    for begin, end, idle, running in ((0, 10, ["B"], []), (10, 26, [], ["B"]), (26, 100, [], []))]
        for extra, expected in ((dict(blocked={"A": "worker", "C": "worker"}), ("none", 0)), (dict(unsure=["C"]), ("unknown", 100))):
            with self.subTest(extra=extra):
                report = metrics.measure(plan, records | dict(windows=rows(**extra)))
                self.assertEqual((report["parallel_use"], report["undecided_ms"]), expected)
        for unsure in (["A"], ["B"], ["X"], ["C", "C"], "C", None):
            with self.subTest(unsure=unsure), self.assertRaisesRegex(ValueError, "unsure"):
                metrics.measure(plan, records | dict(windows=rows(unsure=unsure)))

    def test_work_cannot_run_outside_its_own_start_and_completion(self):
        for key, needs in (("A", []), ("B", ["A"])):  # A runs from 2 to 18 and B from 32 to 48.
            for begin, end, valid in ((0, 0, True), (-1, 0, False), (0, 1, False), (-9, -1, False), (16, 20, False)):
                plan, records = example()
                for item, after in zip(plan["changes"], ([], ["A"], [])):
                    item["after"] = after
                for event in records["changes"]["B"]["events"]:
                    event.update({name: event[name] + 22 for name in ("at", "expires") if name in event})
                start = dict(A=2, B=32)[key]
                row = dict(begin=start + begin, end=start + 16 + end, eligible={key: "w"}, running=[key])
                if begin in (-9, 16):  # Entirely before the start, or entirely after the completion.
                    row["end"] = start + (-1 if begin == -9 else end)
                records.update(receipts="judged", windows=[row | dict(begin=max(0, row["begin"]))])
                with self.subTest(key=key, begin=begin, end=end):
                    if valid:
                        self.assertEqual(metrics.measure(plan, records)["changes"][key]["active_ms"], 16)
                    else:
                        self.assertRaisesRegex(ValueError, "before its start or was left after its completion",
                                               metrics.measure, plan, records)

    def test_every_mention_of_work_fits_its_start_and_completion(self):
        """A is complete from 18 on, B waits for A until 24 and has no start, C runs from 62 to 78."""
        mentions = dict(running=lambda key: dict(eligible={key: "w"}, running=[key]), eligible=lambda key: dict(eligible={key: "w"}),
                        worker=lambda key: dict(blocked={key: "worker"}), dependency=lambda key: dict(blocked={key: "dependency"}))
        for key, name, begin, end, valid in (
                ("A", "running", 2, 18, True), ("A", "eligible", 0, 2, True), ("A", "worker", 0, 2, True),
                *(("A", name, 18, 19, False) for name in mentions), *(("A", name, 17, 19, False) for name in mentions),
                ("B", "dependency", 0, 24, True), ("B", "eligible", 24, 100, True), ("B", "worker", 24, 100, True),
                ("B", "running", 24, 30, False), ("B", "running", 0, 24, False),
                ("C", "eligible", 0, 62, True), ("C", "eligible", 78, 100, False), ("C", "worker", 78, 100, False)):
            plan, records = example()
            for item, needs in zip(plan["changes"], ([], ["A"], [])):
                item["after"] = needs
            records["changes"]["B"]["events"] = records["changes"]["B"]["events"][:1]
            row = dict(begin=begin, end=end, eligible={}, running=[]) | mentions[name](key)
            records.update(receipts="judged", windows=[row])
            with self.subTest(key=key, name=name, begin=begin, end=end):
                if valid:
                    self.assertEqual(metrics.measure(plan, records)["changes"]["B"]["state"], "not-started")
                else:
                    self.assertRaisesRegex(ValueError, "completion|contradicts", metrics.measure, plan, records)

    def test_a_held_record_without_a_start_can_still_show_work(self):
        for events, state in (((), "unobserved"), ((2,), "not-started")):  # A failure before any start ends the trace.
            plan, records = example()
            for item, needs in zip(plan["changes"], ([], ["A"], [])):
                item["after"] = needs
            run = records["changes"]["C"]
            run.update(complete=False, events=[run["events"][n] for n in events])
            records.update(receipts="judged", windows=[dict(begin=30, end=40, eligible={"C": "w"}, running=["C"])])
            with self.subTest(state=state):
                self.assertEqual(metrics.measure(plan, records)["changes"]["C"]["state"], state)
                run["complete"] = True
                self.assertRaisesRegex(ValueError, "before its start", metrics.measure, plan, records)

    def test_a_plan_without_prerequisites_ignores_the_unsure_field(self):
        for declared in (False, True):
            plan, records = example("live")
            for item in plan["changes"] if declared else ():
                item["after"] = []
            plain = metrics.measure(plan, records)
            self.assertTrue(plain["consecutive"])
            for unsure in (["C"], ["A"], "anything", None):
                records["windows"][0]["unsure"] = unsure
                with self.subTest(declared=declared, unsure=unsure):
                    self.assertEqual(metrics.measure(plan, records), plain)

    def test_an_assisted_change_out_of_order_is_named_as_well(self):
        results = {"A": dict(state="autonomous", started_ms=1, received_ms=9),
                   **{key: dict(state=key, started_ms=8, received_ms=20) for key in ("assisted", "repair")}}
        metrics.reconcile_order(results, {"A": [], "assisted": ["A"], "repair": ["A"]}, {})
        self.assertEqual([row["state"] for row in results.values()],
                         ["autonomous", "started-before-prerequisite", "repair"])

    def test_unexplained_waiting_is_undecided(self):
        plan, records = example("live")
        # C starts at 62, but the earlier rows do not say why it was not eligible.
        report = metrics.measure(plan, records)
        self.assertTrue(report["live_confirmed"])
        self.assertEqual((report["parallel_use"], report["undecided_ms"]), ("unknown", 60))
        for row in records["windows"][:5]:
            row["blocked"] = {"C": "dependency"}
        report = metrics.measure(plan, records)
        self.assertEqual((report["parallel_use"], report["undecided_ms"]), ("used", 0))
        records["windows"][2]["running"] = ["A"]
        records["windows"][0]["blocked"] = {}
        report = metrics.measure(plan, records)
        self.assertEqual((report["parallel_use"], report["undecided_ms"]), ("unused", 2))
        del records["windows"][-1]  # An unobserved interval may hide parallel work.
        self.assertEqual(metrics.measure(plan, records)["parallel_use"], "unknown")
        for blocked in ({"A": "worker"}, {"C": "idle"}, []):
            records["windows"][0]["blocked"] = blocked
            self.assertRaises(ValueError, metrics.measure, plan, records)

    def test_an_unobserved_change_is_never_proof_of_no_opportunity(self):
        plan, records = example()
        records["windows"] = [dict(begin=0, end=100, eligible={}, running=[],
                                   blocked={"B": "dependency", "C": "dependency"})]
        self.assertEqual(metrics.measure(plan, records)["undecided_ms"], 2)
        records["changes"]["A"]["complete"] = False
        report = metrics.measure(plan, records)
        self.assertEqual((report["parallel_use"], report["undecided_ms"]), ("unknown", 100))

    def test_handoff_is_a_separate_exercise(self):
        plan, records = example("live")
        records["handoff"] = dict(operation="X", switched_ms=1000, started_operation="Y", started_ms=1030)
        self.assertIsNone(metrics.measure(plan, records)["handoff_resume_ms"])
        records["handoff"]["started_operation"] = "X"
        report = metrics.measure(plan, records)
        self.assertEqual(report["handoff_resume_ms"], 30)
        self.assertTrue(report["live_confirmed"])

    def test_command(self):
        with TemporaryDirectory() as tmp:
            files = [Path(tmp) / name for name in ("plan.json", "observations.json")]
            for path, value in zip(files, example()):
                path.write_text(json.dumps(value), encoding="utf-8")
            raw = subprocess.check_output([sys.executable, "-B", metrics.__file__, *files])
            self.assertEqual(json.loads(raw)["autonomous"], 3)

    def test_renaming_one_request_or_backfilling_review_is_not_a_new_success(self):
        plan, records = example("live")
        events = records["changes"]["A"]["events"]
        events[-3], events[-2] = events[-2] | {"at": 15}, events[-3] | {"at": 18}
        self.assertEqual(metrics.measure(plan, records)["autonomous"], 2)
        plan["changes"][1]["request"] = plan["changes"][0]["request"]
        with self.assertRaises(ValueError):
            metrics.measure(plan, records)

    def test_eligible_or_unrelated_work_does_not_prove_execution(self):
        for running in ([], ["someone-else"]):
            plan, records = example("live")
            records["windows"] = [dict(begin=0, end=100, running=running,
                                       eligible={"A": "w1", "B": "w2", "C": "w3", "someone-else": "w4"})]
            report = metrics.measure(plan, records)
            self.assertFalse(report["live_confirmed"])
            self.assertFalse(report["consecutive"])
            self.assertEqual((report["autonomous"], report["planned"], report["rate"]), (0, 3, 0))
            self.assertEqual({r["state"] for r in report["changes"].values()}, {"no-observed-work"})

    def test_only_matching_activity_before_completion_counts(self):
        plan, records = example("live")
        windows = records["windows"]
        windows[0]["running"] = ["A"]  # ends at start
        windows[1]["running"] = []
        windows[2]["running"] = ["B"]
        windows[3]["eligible"]["A"] = "w1"
        windows[3]["running"].append("A")  # starts at completion, before receipt
        report = metrics.measure(plan, records)
        self.assertEqual(report["changes"]["A"]["active_ms"], 0)
        self.assertEqual(report["autonomous"], 2)
        self.assertFalse(report["live_confirmed"])

    def test_distinct_requests_cannot_reuse_a_commit_or_tree(self):
        for field in ("head", "tree"):
            for keys in ("ABC", "BC"):
                with self.subTest(field=field, keys=keys):
                    plan, records = example("live")
                    for key in keys:
                        for event in records["changes"][key]["events"]:
                            if field in event:
                                event[field] = "f"*40
                    report = metrics.measure(plan, records)
                    self.assertFalse(report["live_confirmed"])
                    self.assertFalse(report["consecutive"])
                    self.assertEqual(report["rate"], (3-len(keys))/3)
                    for key in keys:
                        self.assertEqual(report["changes"][key]["state"], "duplicate-result")

    def test_missing_or_inconsistent_outcome_is_not_proof(self):
        for index in range(-4, 0):
            for value in (None, "d"*40, "A"*40, " "):
                with self.subTest(index=index, value=value):
                    plan, records = example("live")
                    event = records["changes"]["A"]["events"][index]
                    if value is None:
                        del event["tree"]
                    else:
                        event["tree"] = value
                    result = metrics.measure(plan, records)
                    self.assertEqual(result["autonomous"], 2)
                    self.assertFalse(result["live_confirmed"])

    def test_damaged_or_missing_receipt_cannot_hide_a_duplicate(self):
        for key, other in (("A", "B"), ("B", "A")):
            for damage in ("recipient", "after", "incomplete", "before", "checked-only"):
                with self.subTest(key=key, damage=damage):
                    plan, records = example("live")
                    run = records["changes"][key]
                    events = run["events"]
                    for name in (key, other):
                        for event in records["changes"][name]["events"][-4:]:
                            event["tree"] = "d"*40
                    if damage == "recipient":
                        events[-1]["recipient"] = "wrong"
                    elif damage == "after":
                        events.append(dict(kind="revoked", at=55, ref="withdraw"))
                    elif damage == "incomplete":
                        del run["complete"]
                    elif damage == "before":
                        del events[-2:]
                    else:
                        del events[-3:]
                    report = metrics.measure(plan, records)
                    self.assertEqual((report["autonomous"], report["planned"]), (1, 3))
                    self.assertEqual(report["changes"][other]["state"], "duplicate-result")
                    self.assertEqual(report["changes"]["C"]["state"], "autonomous")
                    self.assertFalse(report["live_confirmed"])

    def test_superseded_checks_are_not_current_claims(self):
        plan, records = example("live")
        a, b = (records["changes"][k]["events"] for k in "AB")
        a.insert(-4, b[-4] | dict(at=11, ref="superseded"))
        self.assertTrue(metrics.measure(plan, records)["live_confirmed"])
        del a[-4:]
        a.append(dict(kind="failed", at=12, ref="failed-again"))
        self.assertEqual(metrics.measure(plan, records)["autonomous"], 2)

    def test_sequential_work_from_a_shared_base_needs_no_parallel_opportunity(self):
        plan, records = example("live")
        for item in plan["changes"]:
            item["target"] = records["changes"][item["id"]]["target"] = "shared-base"
        records["windows"] = [dict(begin=a, end=b, eligible={k: "w1"}, running=[k])
                              for a, b, k in [(0, 10, "A"), (10, 60, "B"), (60, 100, "C")]]
        report = metrics.measure(plan, records)
        self.assertTrue(report["live_confirmed"])
        self.assertIsNone(report["capacity"]["parallel_rate"])
        self.assertEqual([r["active_ms"] for r in report["changes"].values()], [8, 16, 16])


if __name__ == "__main__":
    unittest.main()
