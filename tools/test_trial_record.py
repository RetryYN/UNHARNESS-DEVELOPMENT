"""Synthetic source records. All identifiers are invented."""
from collections import Counter
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from itertools import combinations, product
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import supervisor_efficiency as efficiency
import supervisor_metrics as metrics
import trial_record as record

BASE = 1_800_000_000


def iso(second):
    return datetime.fromtimestamp(BASE + second, timezone.utc).isoformat().replace("+00:00", "Z")


def job(key, name, head, start, end, conclusion="success", tree=None):
    return dict(name=name, head=head, tree=tree or head, started=iso(start), completed=iso(end),
                conclusion=conclusion, job=f"{key}-{name}-{head[:2]}-{start}")


def author(key, worker, start, end, purpose="start"):
    return dict(role="author", purpose=purpose, worker=worker, thread=f"private-thread-{key}",
                run=f"{key}-run-{start}", requested=iso(start - 1), started=iso(start),
                completed=iso(end), status="completed", observed=iso(start + 1))


def reviewer(key, start, end):
    return author(key, "private-reviewer", start, end) | dict(role="reviewer", run=f"{key}-review-run")


def example(mode="live"):
    plan = dict(mode=mode, fixed_ms=BASE * 1000, config="host-1", changes=[])
    sources = dict(config="host-1", mode=mode, through=iso(100), github_offset_us=[0, 0], changes={})
    for key, offset, letter in (("A", 0, "a"), ("B", 8, "b"), ("C", 60, "c")):
        item = dict(id=key, request=key + "-v1", target="base-" + key, recipient="owner")
        plan["changes"].append(item)
        head, at = letter * 40, lambda second: offset + second
        sources["changes"][key] = dict(
            request=item["request"], target=item["target"], sources_complete=True,
            booking=dict(at=iso(at(1)), ref=key + "-book", worker="private-worker-" + key),
            runs=[author(key, "private-worker-" + key, at(2), at(10)), reviewer(key, at(13), at(15))],
            inputs=[dict(at=iso(at(2)), ref=key + "-input", origin="assignment", body="secret text")],
            checks=[job(key, "design", head, at(10), at(12)), job(key, "regression", head, at(10), at(13))],
            reviews=[dict(ref=key + "-review", at=iso(at(15)), requested=iso(at(13)), head=head, tree=head,
                          run=key + "-review-run", result="pass", family="other", independent=True, expires=iso(at(40)))],
            merge=dict(at=iso(at(17)), head=head, tree=head, ref=key + "-merge"),
            main_checks=[job(key + "-main", n, "d" * 39 + letter, at(18), at(20), tree=head)
                         for n in ("design", "regression")],
            receipt=dict(at=iso(at(24)), ref=key + "-receipt", head=head, tree=head, recipient="owner"))
    return plan, sources


def repaired():
    """A fails CI, is repaired, checked again and independently reviewed again."""
    plan, sources = example()
    a = sources["changes"]["A"]
    old, new = "a" * 40, "e" * 40
    a["runs"] = [author("A", "private-worker-A", 2, 4), author("A", "private-worker-A", 7, 10, "repair"),
                 reviewer("A", 13, 15)]
    a["checks"] = [job("A", "design", old, 4, 5, "failure"), job("A", "regression", old, 4, 6)]
    a["checks"] += [job("A", n, new, 10, 12) for n in ("design", "regression")]
    for row in (a["reviews"][0], a["merge"], a["receipt"]):
        row.update(head=new, tree=new)
    for row in a["main_checks"]:
        row["tree"] = new
    return plan, sources


class TrialRecord(unittest.TestCase):
    def score(self, plan, sources):
        observed = record.build(plan, sources)
        return observed, metrics.measure(plan, observed)

    def held(self, code, edit, keys="A", factory=example):
        plan, sources = factory()
        edit(sources["changes"])
        observed, report = self.score(plan, sources)
        for key, row in observed["changes"].items():
            with self.subTest(code=code, change=key):
                self.assertEqual(code in row["reasons"], key in keys, row["reasons"])
                self.assertEqual(row["complete"], key not in keys)
                if key in keys:
                    self.assertNotIn(report["changes"][key]["state"], ("autonomous", "assisted"))
                else:
                    self.assertEqual(report["changes"][key]["state"], "autonomous")
        return observed, report

    def test_three_normal_changes_are_confirmed(self):
        plan, sources = example()
        before = deepcopy(sources)
        observed, report = self.score(plan, sources)
        self.assertTrue(report["live_confirmed"], report)
        self.assertEqual(sources, before)
        self.assertEqual(report["capacity"]["unknown_ms"], 0)
        self.assertEqual(report["changes"]["A"]["receipt_ms"], 4000)
        done = observed["changes"]["A"]["events"][-2]
        self.assertEqual((done["at"], done["merged_ms"]), ((BASE + 20) * 1000, (BASE + 17) * 1000))
        for private in ("private-", "secret", "A-run", "A-input"):
            self.assertNotIn(private, json.dumps(observed))

    def test_late_observation_and_offsets_do_not_hold(self):
        plan, sources = example()
        row = sources["changes"]["A"]["runs"][0]
        row.update(observed=iso(62), started="2027-01-15T17:00:02.000+09:00")
        observed, report = self.score(plan, sources)
        self.assertTrue(report["live_confirmed"], report)
        start = next(e for e in observed["changes"]["A"]["events"] if e["kind"] == "started")
        self.assertEqual((start["at"], start["observed_ms"]), ((BASE + 2) * 1000, (BASE + 62) * 1000))

    def test_source_order_before_millisecond_projection(self):
        def late(second):
            return iso(second).replace("Z", ".000900Z")

        self.held("reversed-time", lambda r: r["A"]["runs"][0].update(requested=late(2)))
        self.held("reversed-time", lambda r: r["A"]["booking"].update(at=late(2)))
        self.held("merged-before-approval", lambda r: r["A"]["checks"][0].update(completed=late(17)))
        self.held("main-check-mismatch", lambda r: r["A"]["merge"].update(at=iso(18)))
        self.held("reversed-time", lambda r: r["A"]["main_checks"][0].update(completed=late(24)))
        self.held("review-run-mismatch", lambda r: r["A"]["runs"][1].update(
            started=late(15), completed=iso(16), observed=iso(16)))
        self.held("unsupported-precision", lambda r: r["A"]["runs"][0].update(
            requested=iso(2).replace("Z", ".0000001Z")))
        plan, sources = example()
        normal, _ = self.score(plan, sources)
        sources["changes"]["A"]["runs"][0].update(requested=iso(2), started=late(2))
        observed, report = self.score(plan, sources)
        self.assertTrue(report["live_confirmed"])
        self.assertEqual(normal, observed)

    def test_start_records_and_clock(self):
        def run(**values):
            return lambda rows: rows["A"]["runs"][0].update(values)

        self.held("missing-start-record", lambda rows: rows["A"].update(runs=[]))
        self.held("missing-start-record", run(started=None))
        # A failed launch stays visible even when a later launch succeeds.
        self.held("missing-start-record", lambda rows: rows["A"]["runs"].append(
            author("A", "private-worker-A", 3, 4) | dict(started=None, status="failed")))
        for values in (dict(completed=iso(1.5)), dict(requested=iso(3)), dict(observed=iso(1))):
            self.held("reversed-time", run(**values))
        self.held("invalid-time", run(started="2027-01-15T08:00:02"))
        self.held("invalid-time", run(started="soon"))
        self.held("invalid-clock", run(completed=iso(101)))
        self.held("reversed-time", lambda rows: rows["A"]["checks"][0].update(started=iso(14)))
        self.held("reversed-time", lambda rows: rows["A"]["reviews"][0].update(requested=iso(16)))

    def test_identity_mismatch_and_mixed_records(self):
        self.held("request-mismatch", lambda rows: rows["A"].update(request="B-v1"))
        self.held("target-mismatch", lambda rows: rows["A"].update(target="base-B"))
        self.held("request-mismatch", lambda rows: rows["A"]["reviews"][0].update(request="B-v1"))
        self.held("worker-mismatch", lambda rows: rows["A"]["runs"][0].update(worker="private-worker-B"))
        self.held("worker-mismatch", lambda rows: rows["A"]["runs"].append(
            author("A", "private-worker-A", 11, 12) | dict(role="reviewer")))
        self.held("recipient-mismatch", lambda rows: rows["A"]["receipt"].update(recipient="other"))
        self.held("duplicate-run", lambda rows: rows["B"]["runs"][0].update(run="A-run-2"), "AB")
        plan, sources = example()
        sources["config"] = "host-2"
        self.assertTrue(all("config-mismatch" in row["reasons"]
                            for row in record.build(plan, sources)["changes"].values()))

    def test_reused_references(self):
        for kind, edit in (
            ("input", lambda rows: rows["B"]["inputs"][0].update(ref="A-input")),
            ("review", lambda rows: rows["B"]["reviews"][0].update(ref="A-review")),
            ("job", lambda rows: rows["B"]["checks"][0].update(job=rows["A"]["checks"][0]["job"])),
        ):
            self.held("duplicate-" + kind, edit, "AB")
        self.held("duplicate-input", lambda rows: rows["A"]["inputs"].append(rows["A"]["inputs"][0]))

    def test_human_and_unknown_inputs(self):
        def add(origin):
            return lambda rows: rows["A"]["inputs"].append(dict(at=iso(5), ref="extra", origin=origin))

        plan, sources = example()
        add("human")(sources["changes"])
        observed, report = self.score(plan, sources)
        self.assertEqual(report["changes"]["A"]["state"], "assisted")
        self.assertEqual(report["autonomous"], 2)
        for origin in ("unknown", "webhook", None):
            self.held("unknown-input", add(origin))
        self.held("invalid-record", lambda rows: rows["A"].pop("inputs"))

    def test_failure_repair_and_fresh_review(self):
        plan, sources = repaired()
        observed, report = self.score(plan, sources)
        self.assertTrue(report["live_confirmed"], report)
        self.assertEqual(report["changes"]["A"]["repair_ms"], [2000])
        # A second repair run without a new failure continues the same repair.
        sources["changes"]["A"]["runs"].append(author("A", "private-worker-A", 11, 12, "repair"))
        self.assertTrue(self.score(plan, sources)[1]["live_confirmed"])

        stale = dict(head="a" * 40, tree="a" * 40)
        for requested, at, state in ((13, 15, "premature-completion"), (5, 15, "premature-completion")):
            plan, sources = repaired()
            sources["changes"]["A"]["reviews"][0].update(stale, requested=iso(requested), at=iso(at))
            self.assertEqual(self.score(plan, sources)[1]["changes"]["A"]["state"], state)
        # A late verdict on the earlier attempt does not replace the current approval.
        plan, sources = repaired()
        sources["changes"]["A"]["runs"][-1]["completed"] = iso(16)
        reviews = sources["changes"]["A"]["reviews"]
        reviews.append(reviews[0] | stale | dict(ref="late", requested=iso(5), at=iso(16)))
        self.assertTrue(self.score(plan, sources)[1]["live_confirmed"])

    def test_review_rejection_withdrawal_and_dependence(self):
        for result, state in (("reject", "repair"), ("withdrawn", "premature-completion")):
            plan, sources = example()
            sources["changes"]["A"]["runs"][1]["completed"] = iso(16)
            reviews = sources["changes"]["A"]["reviews"]
            reviews.append(reviews[0] | dict(ref="second", result=result, at=iso(16)))
            report = self.score(plan, sources)[1]
            self.assertNotIn(report["changes"]["A"]["state"], ("autonomous", "assisted"), state)
        plan, sources = example()
        sources["changes"]["A"]["reviews"][0]["independent"] = "yes"
        self.assertEqual(self.score(plan, sources)[1]["changes"]["A"]["state"], "self-review")

    def test_checks_need_both_jobs_on_one_version(self):
        plan, sources = example()
        del sources["changes"]["A"]["checks"][1]
        observed, report = self.score(plan, sources)
        self.assertNotIn("checked", [e["kind"] for e in observed["changes"]["A"]["events"]])
        self.assertEqual(report["autonomous"], 2)
        self.held("version-mismatch", lambda rows: rows["A"]["checks"][1].update(tree="f" * 40))
        self.held("unknown-check", lambda rows: rows["A"]["checks"].append(
            job("A", "lint", "a" * 40, 10, 11)))

    def test_one_missing_record_keeps_the_other_two(self):
        observed, report = self.held("sources-incomplete",
                                     lambda rows: rows["B"].update(sources_complete=False), "B")
        self.assertEqual((report["autonomous"], report["consecutive"]), (2, False))
        self.held("missing-record", lambda rows: rows.pop("B"), "B")
        self.held("invalid-record", lambda rows: rows["B"].pop("booking"), "B")

    def test_main_checks_are_required_for_completion(self):
        for edit in (lambda rows: rows["A"].update(main_checks=[]),
                     lambda rows: rows["A"]["main_checks"].pop()):
            observed, _ = self.held("missing-main-checks", edit)
            self.assertNotIn("completed", [e["kind"] for e in observed["changes"]["A"]["events"]])
        self.held("main-check-mismatch", lambda rows: rows["A"]["main_checks"][0].update(tree="f" * 40))
        self.held("main-check-mismatch", lambda rows: rows["A"]["main_checks"][0].update(started=iso(16)))
        plan, sources = example()
        sources["changes"]["A"]["main_checks"][0]["conclusion"] = "failure"
        del sources["changes"]["A"]["receipt"]
        self.assertEqual(self.score(plan, sources)[1]["changes"]["A"]["state"], "repair")

    def reasons(self, edit):
        plan, sources = example()
        edit(sources["changes"]["A"])
        return record.build(plan, sources)["changes"]["A"]["reasons"]

    def test_merge_needs_checks_and_approval_already_in_place(self):
        def verdict(second, result, family="other"):
            def edit(a):
                a["runs"][1]["completed"] = iso(19)
                a["reviews"].append(a["reviews"][0] | dict(
                    ref=f"extra-{second}-{result}", at=iso(second), result=result, family=family))
            return edit

        def approval(second, **values):
            def edit(a):
                a["runs"][1]["completed"] = iso(19)
                a["reviews"][0].update(at=iso(second), **values)
            return edit

        def check_end(second):
            return lambda a: a["checks"][1].update(completed=iso(second))

        def both(*edits):
            return lambda a: [edit(a) for edit in edits]

        allowed = (
            check_end(16), approval(17), approval(15, expires=iso(17.002)),
            lambda a: a["checks"][1].update(head="9" * 40),  # Same tree, other commit.
            verdict(18, "reject"), verdict(18, "withdrawn"),
            both(verdict(14, "reject"), verdict(16, "pass")),
            verdict(16, "withdrawn", "third"),
        )
        refused = (
            check_end(17), check_end(17.002), approval(17.002), approval(15, expires=iso(17)),
            approval(15, independent=False),
            approval(15, head="9" * 40, tree="9" * 40),  # Approves another tree.
            lambda a: a["checks"][1].update(tree="9" * 40, head="9" * 40),
            lambda a: a["checks"].append(job("A", "design", "a" * 40, 13, 16, "failure")),
            lambda a: a.update(reviews=[]),
            verdict(16, "reject"), verdict(17, "reject"), verdict(15, "reject"),
            verdict(17, "withdrawn"), verdict(16, "reject", "third"),
        )
        for expected, edits in ((False, allowed), (True, refused)):
            for index, edit in enumerate(edits):
                with self.subTest(expected=expected, index=index):
                    self.assertEqual("merged-before-approval" in self.reasons(edit), expected)

    def test_review_belongs_to_a_reviewer_run(self):
        def review(**values):
            return lambda a: a["reviews"][0].update(values)

        def running(a):
            a["runs"][1].update(completed=None, status="running")

        for edit in (review(at=iso(15)), review(at=iso(13)), running):
            self.assertNotIn("review-run-mismatch", self.reasons(edit))
        for edit in (review(run="unknown"), review(run="A-run-2"), review(at=iso(15.002)),
                     review(at=iso(12), requested=iso(12)), lambda a: a["runs"].pop()):
            self.assertIn("review-run-mismatch", self.reasons(edit))
        self.assertIn("invalid-record", self.reasons(lambda a: a["reviews"][0].pop("run")))
        self.held("review-run-mismatch",
                  lambda rows: rows["A"]["reviews"][0].update(run="B-review-run"))

    def test_only_completed_or_still_running_runs_pass(self):
        def run(index, status, **values):
            return lambda a: a["runs"][index].update(values, status=status)

        for status in ("running", "in_progress"):
            self.assertEqual(self.reasons(run(1, status, completed=None)), [])
            self.assertIn("run-not-completed", self.reasons(run(0, status)))
        for index in (0, 1):
            for status in ("interrupted", "cancelled", "failed", "done", None):
                self.assertIn("run-not-completed", self.reasons(run(index, status)))
                self.assertIn("run-not-completed", self.reasons(run(index, status, completed=None)))
            self.assertIn("run-not-completed", self.reasons(run(index, "completed", completed=None)))
        self.held("run-not-completed", lambda rows: rows["A"]["runs"][0].update(status="interrupted"))

    def test_windows_split_overlaps_without_filling(self):
        plan, sources = example()
        sources["changes"]["A"]["runs"][0]["completed"] = iso(14)  # Overlaps B from 10.
        observed, _ = self.score(plan, sources)
        rows = observed["windows"]
        self.assertEqual([r["end"] for r in rows[:-1]], [r["begin"] for r in rows[1:]])
        self.assertIn(["A", "B"], [r["running"] for r in rows])
        sources["changes"]["A"]["sources_complete"] = False
        for row in record.build(plan, sources)["windows"]:
            self.assertEqual("A" in row["eligible"], "A" in row["running"])
        # One worker takes one change at a time in the matching.
        plan, sources = example()
        for key in "AB":
            sources["changes"][key]["booking"]["worker"] = "shared"
            sources["changes"][key]["runs"][0]["worker"] = "shared"
        observed, report = self.score(plan, sources)
        for row in observed["windows"]:
            self.assertEqual(len(row["eligible"]), len(set(row["eligible"].values())))

    def planned(self, after, booked=None, edit=lambda sources: None):
        """The same work and start times. Only the bookings and the declared dependencies differ."""
        plan, sources = example()
        for item in plan["changes"]:
            if after is not None:
                item["after"] = after.get(item["id"], [])
            if booked is not None:
                sources["changes"][item["id"]]["booking"]["at"] = iso(booked)
        edit(sources)
        observed, report = self.score(plan, sources)
        self.assertTrue(report["live_confirmed"], report)
        return observed, report

    @staticmethod
    def at_start(sources):
        for key, second in (("A", 2), ("B", 10), ("C", 62)):
            sources["changes"][key]["booking"]["at"] = iso(second)

    def test_a_late_booking_does_not_hide_unassigned_work(self):
        for booked, edit in ((1, lambda sources: None), (None, lambda sources: None), (None, self.at_start)):
            with self.subTest(booked=booked, edit=edit):
                _, report = self.planned({}, booked, edit)
                self.assertEqual(report["capacity"]["unassigned_ms"], 62000)
                self.assertEqual(report["capacity"]["dispatch_wait_ms"], {"A": 2000, "B": 10000, "C": 62000})
                self.assertEqual(report["capacity"]["parallel_rate"], 0)
                self.assertEqual((report["parallel_use"], report["undecided_ms"]), ("unused", 0))

    def test_undeclared_dependencies_leave_the_time_before_booking_undecided(self):
        _, early = self.planned(None, 1)
        self.assertEqual((early["capacity"]["unassigned_ms"], early["capacity"]["parallel_rate"]), (61000, 0))
        self.assertEqual((early["parallel_use"], early["undecided_ms"]), ("unused", 1000))
        _, late = self.planned(None, None, self.at_start)
        self.assertEqual((late["capacity"]["unassigned_ms"], late["capacity"]["parallel_rate"]), (0, None))
        self.assertEqual((late["parallel_use"], late["undecided_ms"]), ("unknown", 62000))

    def test_a_dependent_plan_is_not_a_missed_opportunity(self):
        def serial(sources):  # B starts at 26 and C at 62, after the receipts at 24 and 48.
            shifted = example()[1]["changes"]["B"]
            text = json.dumps(shifted)
            for second in range(60, 7, -1):
                text = text.replace(iso(second), iso(second + 16))
            sources["changes"]["B"] = json.loads(text)

        for booked in (1, None):
            observed, report = self.planned({"B": ["A"], "C": ["B"]}, booked, serial)
            self.assertEqual(report["capacity"]["dispatch_wait_ms"], {"A": 2000, "B": 2000, "C": 14000})
            self.assertEqual((report["parallel_use"], report["undecided_ms"]), ("none", 0))
            self.assertIsNone(report["capacity"]["parallel_rate"])
            self.assertEqual(observed["windows"][0]["blocked"], {"B": "dependency", "C": "dependency"})
        # Receipt frees the next work even if the supervisor books it much later.
        _, report = self.planned({"C": ["A"]}, None)
        self.assertEqual(report["capacity"]["dispatch_wait_ms"]["C"], 38000)

    def test_starting_before_a_prerequisite_is_received_is_neither_complete_nor_parallel(self):
        def scored(after, move=0, edit=lambda sources: None):
            plan, sources = example()
            for item in plan["changes"]:
                item["after"] = after.get(item["id"], [])
            text = json.dumps(sources["changes"]["B"])
            for second in range(60, 7, -1):
                text = text.replace(iso(second), iso(second + move))
            sources["changes"]["B"] = json.loads(text)
            sources["changes"]["A"]["runs"][0]["completed"] = iso(14)  # Overlaps with B, which starts at 10.
            edit(sources)
            observed, report = self.score(plan, sources)
            self.assertTrue(all(row["complete"] for row in observed["changes"].values()))
            return report, efficiency.measure(plan, observed)["observed"]

        free, _ = scored({})
        self.assertEqual((free["parallel_use"], free["autonomous"]), ("used", 3))
        early, observed = scored({"B": ["A"]})
        self.assertEqual((early["changes"]["B"]["state"], early["autonomous"], early["live_confirmed"]),
                         ("started-before-prerequisite", 2, False))
        self.assertEqual(early["capacity"]["parallel_ms"], 0)
        # C is free all the time, so working on A alone is serial, not parallel with B.
        self.assertEqual((early["parallel_use"], observed["parallel_rate"]), ("unused", 0))
        alone, observed = scored({"B": ["A"], "C": ["B"]})
        self.assertEqual((alone["parallel_use"], observed["parallel_rate"], observed["serial_ms"]), ("none", None, {}))
        self.assertEqual(alone["autonomous"], 2)
        self.assertEqual(alone["undecided_ms"], 0)
        # The receipt of A is at 24. The same instant is late enough, one second less is not.
        for move, state in ((13, "started-before-prerequisite"), (14, "autonomous"), (15, "autonomous")):
            with self.subTest(start=10 + move):
                self.assertEqual(scored({"B": ["A"]}, move)[0]["changes"]["B"]["state"], state)
        # Every prerequisite counts, and one that was never received was not received in time.
        self.assertEqual(scored({"C": ["A", "B"]})[0]["changes"]["C"]["state"], "autonomous")
        never = scored({"C": ["A", "B"]}, 0, lambda sources: sources["changes"]["B"].update(receipt=None))[0]
        self.assertEqual(never["changes"]["C"]["state"], "started-before-prerequisite")

    def chained(self, after, **times):
        """Work times per change as start, end of the run and receipt. None leaves the change unfinished."""
        plan, sources = example()
        for item in plan["changes"]:
            key = item["id"]
            item["after"] = after.get(key, [])
            row, (start, stop, receipt) = sources["changes"][key], times[key]
            letter = key.lower() * 40
            row["booking"]["at"] = iso(1)
            row["runs"] = [author(key, "private-worker-" + key, start, stop), reviewer(key, stop + 4, stop + 5)]
            row["inputs"] = []
            row["checks"] = [job(key, n, letter, stop + 2, stop + 3) for n in ("design", "regression")]
            row["reviews"][0].update(at=iso(stop + 5), requested=iso(stop + 4), expires=iso(99))
            row["merge"]["at"] = iso(stop + 7)
            row["main_checks"] = [job(key + "-main", n, "d" * 39 + key.lower(), stop + 8, stop + 10, tree=letter)
                                  for n in ("design", "regression")]
            row["receipt"] = receipt and row["receipt"] | dict(at=iso(receipt))
        return plan, sources

    def test_an_indirect_prerequisite_counts_like_a_direct_one(self):
        chain = {"B": ["A"], "C": ["B"]}
        for receipt in (64, None):
            plan, sources = self.chained(chain, A=(20, 50, receipt), B=(2, 10, 24), C=(25, 40, 54))
            observed, report = self.score(plan, sources)
            self.assertEqual([report["changes"][key]["state"] for key in "BC"], ["started-before-prerequisite"] * 2)
            self.assertEqual((report["parallel_use"], report["capacity"]["possible_ms"], report["undecided_ms"]),
                             ("none", 0, 0))
            self.assertEqual(efficiency.measure(plan, observed)["observed"]["serial_ms"], {})
        # B is held, but the receipt of A at 25 alone shows that C was too early.
        plan, sources = self.chained(chain, A=(2, 14, 25), B=(3, 10, 24), C=(12, 30, 44))
        sources["changes"]["B"]["sources_complete"] = False
        observed, report = self.score(plan, sources)
        self.assertEqual(observed["windows"][0]["blocked"], {"C": "dependency"})
        self.assertEqual(report["changes"]["C"]["state"], "started-before-prerequisite")
        self.assertEqual((report["capacity"]["parallel_ms"], report["parallel_use"]), (0, "unknown"))

    def test_time_before_a_receipt_is_not_serial_work_either(self):
        plan, sources = self.chained({"B": ["A"]}, A=(2, 20, 31), B=(5, 8, 40), C=(50, 60, 75))
        observed = record.build(plan, sources)
        # C could start at any time. A runs until 20, and B only counts from the receipt at 31.
        self.assertEqual(efficiency.measure(plan, observed)["observed"]["serial_ms"], {"unknown": 18000})
        plan["changes"][2]["after"] = ["B"]
        observed = record.build(plan, sources)
        self.assertEqual(efficiency.measure(plan, observed)["observed"]["serial_ms"], {})

    def test_order_within_one_millisecond_follows_the_source_records(self):
        for start, state in ((24.0001, "started-before-prerequisite"), (24.0002, "autonomous"), (24.0003, "autonomous")):
            plan, sources = self.chained({"B": ["A"]}, A=(2, 6, 24.0002), B=(start, 28, 49), C=(65, 69, 90))
            observed, report = self.score(plan, sources)
            with self.subTest(start=start):
                self.assertEqual(report["changes"]["B"]["state"], state)
                self.assertEqual(report["live_confirmed"], state == "autonomous")
                self.assertEqual("started_early" in observed["changes"]["B"], state != "autonomous")

        sources["changes"]["A"]["sources_complete"] = False  # The receipt is not confirmed, so neither is its time.
        sources["changes"]["B"]["runs"][0]["started"] = iso(24.0001)
        self.assertNotIn("started_early", record.build(plan, sources)["changes"]["B"])

    def test_every_receipt_decides_the_order_by_its_source_time(self):
        """C starts at 24.0005. Every expectation comes from the source times, never from the flag."""
        cases = [(at, damage) for at in (23.5, 24.0001, 24.0005, 24.0009, 24.5, None)
                 for damage in ("", "held", "invalid") if at or damage != "invalid"]
        for after in ({"C": ["A", "B"]}, {"B": ["A"], "C": ["B"]}, {"C": ["B"]}):
            for first in cases if "A" in str(after) else cases[:1]:
                for second in cases:
                    plan, sources = self.chained(after, A=(2, 8, first[0]), B=(4, 12, second[0]), C=(24.0005, 32, 46))
                    for key, (_, damage) in zip("AB", (first, second)):
                        self.damage(sources["changes"][key], damage)
                    needs = [first, second] if "A" in str(after) else [second]
                    known = [at for at, damage in needs if not damage]
                    state = ("started-before-prerequisite" if any(at is None or at > 24.0005 for at in known)
                             else "prerequisite-unknown" if len(known) < len(needs) else "autonomous")
                    with self.subTest(after=after, needs=needs):
                        self.assertEqual(self.score(plan, sources)[1]["changes"]["C"]["state"], state)

    @staticmethod
    def damage(row, kind):
        if kind == "held":
            row["sources_complete"] = False
        elif kind == "invalid":
            row["receipt"]["head"] = "9" * 40

    @staticmethod
    def expected(after, times, damages, workers):
        """Both reports, counted second by second from the source times alone."""
        needs = {key: set(after.get(key, [])) for key in "ABC"}
        needs["C"] |= {"A"} if "B" in needs["C"] and "A" in needs["B"] else set()
        unknown = {key for key in "ABC" if any(damages.get(need) for need in needs[key])}
        receipts = {key: [times[n][2] or 999 for n in needs[key] if not damages.get(n)] for key in "ABC"}
        out, hidden = Counter(), False
        for second in range(100):
            active = {key for key in "ABC" if times[key][0] <= second < times[key][1]}
            idle = {key for key in "ABC" if second < times[key][0] and damages.get(key) != "held"}
            waits = {key for key in active | idle if max(receipts[key], default=0) > second}
            doubt = (active | idle) & unknown - waits
            busy, free, taken = set(), set(), {workers[key] for key in active}
            for key in sorted(idle - waits):
                if workers[key] in taken:
                    busy.add(key)
                elif key not in doubt:
                    free.add(key)
                    taken.add(workers[key])
            # Work in doubt does not hold a worker, but it can still find the worker of running work busy.
            busy -= {key for key in doubt if workers[key] not in {workers[k] for k in active}}
            doubt -= busy
            running = active - waits - doubt
            named = waits | busy | running | free
            out["undecided_ms"] += bool(doubt) or any(damages.get(key) and key not in named for key in "ABC")
            out["worker_wait_ms"] += bool(busy)
            out["unassigned_ms"] += bool(free)
            out["possible_ms"] += len(running | free) > 1
            out["parallel_ms"] += len(running) > 1
            out["serial"] += len(running) == 1 and bool(free)
            hidden |= bool(active & doubt) and len(running | active & doubt) > 1
        use = ("unknown" if hidden else "unused" if out["possible_ms"] and not out["parallel_ms"]
               else "unknown" if out["undecided_ms"] else "used" if out["possible_ms"] else "none")
        states = {key: "started-before-prerequisite" if times[key][0] < max(receipts[key], default=0)
                  else "prerequisite-unknown" if key in unknown else "autonomous"
                  for key in "ABC" if times[key][2] and not damages.get(key)}
        return {name: seconds * 1000 for name, seconds in out.items()} | dict(parallel_use=use), states

    def test_both_reports_agree_with_the_source_times(self):
        seen = Counter()
        for after, a, b, c, shared, first, second in product(
                ({"B": ["A"]}, {"C": ["A", "B"]}, {"B": ["A"], "C": ["B"]}, {"B": ["A"], "C": ["A"]}),
                ((2, 10, 24), (20, 28, None)), ((4, 14, 27), (26, 34, 48)), ((8, 30, 44), (36, 44, 58), (50, 56, 70)),
                ("", "BC", "ABC"), ("", "held", "invalid"), ("", "held", "invalid")):
            times, damages = dict(A=a, B=b, C=c), dict(A=first, B=second)
            workers = {key: "shared" if key in shared else "private-worker-" + key for key in "ABC"}
            if first == "invalid" and a[2] is None or any(
                    x[0] < y[1] and y[0] < x[1] for x, y in combinations([times[key] for key in shared], 2)):
                continue  # Nothing to damage, or one worker on two changes at once.
            plan, sources = self.chained(after, **times)
            for key, row in sources["changes"].items():
                row["booking"]["worker"] = row["runs"][0]["worker"] = workers[key]
                self.damage(row, damages.get(key))
            report, states = self.expected(after, times, damages, workers)
            observed, score = self.score(plan, sources)
            found = efficiency.measure(plan, observed)["observed"]
            with self.subTest(after=after, times=times, damages=damages, shared=shared):
                self.assertEqual({key: score["changes"][key]["state"] for key in states}, states)
                self.assertEqual(found | dict(serial=sum(found["serial_ms"].values())), found | report)
                self.assertEqual(score["capacity"] | score, score["capacity"] | score | {
                    key: value for key, value in report.items() if key != "serial"})
            seen.update([report["parallel_use"], *states.values()])
        self.assertEqual(len(seen), 7)
        self.assertGreater(min(seen.values()), 9, seen)

    def test_a_plan_with_prerequisites_needs_the_record_as_it_was_derived(self):
        """An older record does not say how it confirmed a receipt, so its reasons and its order prove nothing."""
        plan, sources = self.chained({"B": ["A"]}, A=(2, 10, 24), B=(32, 38, 57), C=(20, 30, 48))
        sources["busy"] = [dict(worker="private-worker-C", started=iso(0), completed=iso(20))]
        observed, report = self.score(plan, sources)
        self.assertEqual((report["parallel_use"], report["capacity"]["possible_ms"]), ("unused", 6000))
        # One interval from 20 to 30 that keeps the reason B had before its prerequisite was received at 24.
        rows = [row for row in observed["windows"] if "C" in row["running"]]
        observed["windows"] = [row for row in observed["windows"] if row not in rows[1:]]
        rows[0].update(end=rows[-1]["end"], blocked={"B": "dependency"}, eligible={"C": rows[0]["eligible"]["C"]})
        for tool in (metrics, efficiency):
            with self.assertRaises(metrics.Unjudged):
                tool.measure(plan, observed)
            for mark in ({}, dict(receipts=None), dict(receipts=True), dict(receipts="judged")):
                old = {key: value for key, value in observed.items() if key != "receipts"} | mark
                with self.subTest(tool=tool.__name__, mark=mark), self.assertRaises(metrics.Unjudged):
                    tool.measure(plan, old)
                with TemporaryDirectory() as folder:
                    files = [Path(folder, name) for name in ("plan.json", "observations.json")]
                    for path, value in zip(files, (plan, old)):
                        path.write_text(json.dumps(value), encoding="utf-8")
                    done = subprocess.run([sys.executable, "-B", tool.__file__, *files], capture_output=True, text=True)
                    self.assertEqual((done.returncode, done.stdout), (2, ""))
                    self.assertIn("convert the source records again", done.stderr)

    def test_any_change_of_a_derived_record_is_refused(self):
        """Every value replaced, every entry removed and one added to every object and list, one at a time."""
        plan, sources = self.chained({"B": ["A"]}, A=(2, 10, 24), B=(32, 38, 57), C=(20, 30, 48))
        observed = json.loads(json.dumps(record.build(plan, sources)))
        metrics.measure(plan, observed), efficiency.measure(plan, observed)

        def edits(value):
            if isinstance(value, dict):
                yield value | {"X": "phantom"}
                for key in value:
                    yield {k: v for k, v in value.items() if k != key}
                    yield from (value | {key: changed} for changed in edits(value[key]))
            elif isinstance(value, list):
                yield value + ["X"]
                for n in range(len(value)):
                    yield value[:n] + value[n + 1:]
                    yield from (value[:n] + [changed] + value[n + 1:] for changed in edits(value[n]))
            else:
                yield "X" if value is None else not value if isinstance(value, bool) else value + type(value)(1)

        cases = [(plan, changed) for changed in edits(observed)] + [(changed, observed) for changed in edits(plan)]
        self.assertGreater(len(cases), 400)
        for changed_plan, changed in cases:
            for tool in (metrics, efficiency):
                with self.subTest(tool=tool.__name__), self.assertRaises((ValueError, KeyError, TypeError, AttributeError)):
                    tool.measure(changed_plan, changed)

    def test_what_the_keeper_adds_later_does_not_change_the_record(self):
        plan, sources = self.chained({"B": ["A"]}, A=(2, 10, 24), B=(32, 38, 57), C=(20, 30, 48))
        observed, report = self.score(plan, sources)
        observed["handoff"] = dict(operation="X", switched_ms=1000, started_operation="X", started_ms=1030)
        observed["windows"][-1]["serial_reason"] = "handoff"
        for run in observed["changes"].values():
            run.update(usage_complete=True, usage=[dict(ref=run["request"], unit="tokens", amount=1)])
            run["events"][-1]["investigation_started_ms"] = None
        self.assertEqual(metrics.measure(plan, observed), report | dict(handoff_resume_ms=30))
        self.assertEqual(efficiency.measure(plan, observed)["accepted"], 3)
        plan["changes"][0]["id"] = "usage"  # An identifier that looks like an addition is none.
        sources["changes"]["usage"] = sources["changes"].pop("A")
        plan["changes"][1]["after"] = ["usage"]
        observed = record.build(plan, sources)
        del observed["changes"]["usage"]
        self.assertRaises(metrics.Unjudged, metrics.measure, plan, observed)

    def test_no_single_addition_changes_a_judgment(self):
        """A lists its first failure twice, and B delivers the output of A."""
        plan, sources = repaired()
        for item in plan["changes"]:
            item["after"] = ["B"] if item["id"] == "C" else []
        a, b = sources["changes"]["A"], sources["changes"]["B"]
        a["checks"].insert(0, deepcopy(a["checks"][0]))
        for row in (*b["checks"], b["reviews"][0], b["merge"], b["receipt"]):
            row.update(head="e" * 40)
        for row in (*b["checks"], *b["main_checks"], b["reviews"][0], b["merge"], b["receipt"]):
            row.update(tree="e" * 40)
        observed, report = self.score(plan, sources)
        self.assertEqual([row["state"] for row in report["changes"].values()][1:], ["duplicate-result", "prerequisite-unknown"])
        before = efficiency.measure(plan, observed)
        for run in observed["changes"].values():
            refs = [event["ref"] for event in run["events"]]
            self.assertEqual(len(refs), len(set(refs)))
        places = [(row, "serial_reason") for row in observed["windows"]]
        for run in observed["changes"].values():
            places += [(run, "usage"), (run, "usage_complete"), *((e, "investigation_started_ms") for e in run["events"])]
        for row, name in places:
            for value in (None, True, -1, row.get("at", 0), 10**15, "handoff", "x", [], [{}], {}):
                row[name] = value
                with self.subTest(name=name, value=value):
                    self.assertEqual(metrics.measure(plan, observed), report)
                    after = efficiency.measure(plan, observed)
                    self.assertEqual(after["accepted"], before["accepted"])
                    self.assertEqual({k: v for k, v in after["observed"].items() if k != "serial_ms"},
                                     {k: v for k, v in before["observed"].items() if k != "serial_ms"})
                del row[name]

    def test_both_reports_use_the_same_corrected_windows(self):
        plan, sources = self.chained({"B": ["A"]}, A=(2, 10, 24), B=(26, 34, 48), C=(34.5, 42, 56))
        sources["changes"]["A"]["sources_complete"] = False
        for key in "BC":
            sources["changes"][key]["booking"]["worker"] = sources["changes"][key]["runs"][0]["worker"] = "shared"
        sources["busy"] = [dict(worker="shared", started=iso(3), completed=iso(5))]
        observed = record.build(plan, sources)
        with patch.object(efficiency, "opportunities", wraps=efficiency.opportunities) as used:
            efficiency.measure(plan, observed)
        self.assertEqual(sum(row["end"] - row["begin"] for row in used.call_args.args[0]
                             if row["blocked"].get("B") == "worker"), 2000)

    def test_a_duplicate_result_frees_no_dependent_work(self):
        plan, sources = self.chained({"B": ["A"]}, A=(2, 6, 24), B=(25, 30, 49), C=(65, 69, 90))
        _, before = self.score(plan, sources)
        self.assertEqual((before["changes"]["B"]["state"], before["capacity"]["possible_ms"]), ("autonomous", 12000))
        c = sources["changes"]["C"]
        for row in (*c["checks"], *c["reviews"], *c["main_checks"], c["merge"], c["receipt"]):
            row["tree"] = "a" * 40
        observed, report = self.score(plan, sources)
        self.assertEqual([report["changes"][key]["state"] for key in "ABC"],
                         ["duplicate-result", "prerequisite-unknown", "duplicate-result"])
        self.assertEqual(report["capacity"]["possible_ms"], 6000)
        self.assertEqual(efficiency.measure(plan, observed)["observed"]["serial_ms"], {"unknown": 4000})

    def test_a_worker_kept_for_work_after_a_duplicate_is_not_known_to_be_busy(self):
        plan, sources = self.chained({"B": ["A"]}, A=(3, 10, 27), B=(65, 73, 89), C=(85, 94, 109))
        sources["through"] = iso(125)
        for key, booked in (("B", 1), ("C", 2)):
            row = sources["changes"][key]
            row["booking"].update(worker="same", at=iso(booked))
            row["runs"][0]["worker"] = "same"
            row["reviews"][0]["expires"] = iso(120)
        _, before = self.score(plan, sources)
        self.assertEqual(before["worker_wait_ms"], 46000)
        c = sources["changes"]["C"]
        for row in (*c["checks"], *c["reviews"], *c["main_checks"], c["merge"], c["receipt"]):
            row["tree"] = "a" * 40
        _, report = self.score(plan, sources)
        self.assertEqual((report["worker_wait_ms"], report["undecided_ms"]), (8000, 73000))
        # The shared worker was free for C until B started, and again after B ended.
        self.assertEqual((report["capacity"]["dispatch_wait_ms"]["C"], report["capacity"]["unassigned_ms"]), (77000, 77000))
        sources["changes"]["A"]["sources_complete"] = False  # Another reason for an unknown receipt changes nothing.
        _, report = self.score(plan, sources)
        self.assertEqual((report["worker_wait_ms"], report["capacity"]["dispatch_wait_ms"]["C"]), (8000, 77000))

    def test_a_receipt_that_the_scorer_rejects_decides_nothing(self):
        def invalid(sources):
            sources["changes"]["A"]["receipt"]["head"] = "9" * 40

        def duplicate(sources):
            c = sources["changes"]["C"]
            for row in (*c["checks"], *c["reviews"], *c["main_checks"], c["merge"], c["receipt"]):
                row["tree"] = "a" * 40

        def states(*damages, start=10):
            plan, sources = self.chained({"B": ["A"]}, A=(2, 10, 24), B=(start, start + 8, start + 22), C=(62, 70, 84))
            for damage in damages:
                damage(sources)
            observed, report = self.score(plan, sources)
            return ("started_early" in observed["changes"]["B"], report["changes"]["A"]["state"],
                    report["changes"]["B"]["state"], report["undecided_ms"])

        self.assertEqual(states(), (True, "autonomous", "started-before-prerequisite", 0))
        self.assertEqual(states(start=23.9999), (True, "autonomous", "started-before-prerequisite", 0))
        self.assertEqual(states(start=24), (False, "autonomous", "autonomous", 0))
        # Nothing is known of B from the start of the plan until its run ends, and never of A with a broken record.
        for damage, state, times in ((duplicate, "duplicate-result", (18000, 32000)),
                                     (invalid, "recheck", (100000, 100000))):
            for start, undecided in zip((10, 24), times):
                with self.subTest(state=state, start=start):
                    self.assertEqual(states(damage, start=start), (False, state, "prerequisite-unknown", undecided))

    def test_a_receipt_and_the_end_of_its_review_within_one_millisecond(self):
        plan, sources = self.chained({"B": ["A"]}, A=(2, 10, 27.0002), B=(30, 40, 55), C=(60, 70, 85))
        sources["changes"]["A"]["reviews"][0]["expires"] = iso(27.0009)
        _, report = self.score(plan, sources)
        self.assertEqual([report["changes"][key]["state"] for key in "BC"], ["prerequisite-unknown", "autonomous"])

    def test_a_receipt_inside_an_interval_splits_its_serial_reason(self):
        plan, sources = self.chained({"B": ["A"]}, A=(2, 12, 24), B=(9, 29, 45), C=(47, 50, 65))
        observed = record.build(plan, sources)
        at = lambda second: (BASE + second) * 1000
        row = next(row for row in observed["windows"] if row["begin"] == at(12))
        workers = observed["windows"][0]["eligible"]
        observed["windows"] = [row for row in observed["windows"] if not at(12) <= row["begin"] < at(29)] + [
            dict(begin=at(12), end=at(29), eligible={"B": "w", "C": workers["C"]}, running=["B"],
                 serial_reason="handoff")]
        observed["windows"].sort(key=lambda row: row["begin"])
        observed["receipts"] = metrics.fingerprint(plan, observed)  # As if the recorder had joined the intervals.
        self.assertEqual(metrics.measure(plan, observed)["capacity"]["parallel_ms"], 0)
        self.assertEqual(efficiency.measure(plan, observed)["observed"]["serial_ms"]["handoff"], 5000)

    def shared_worker(self, needs=("A",)):
        """B fails at 4 and waits for its repair at 32. It shares its worker with C."""
        plan, sources = self.chained({"B": list(needs)}, A=(3, 20, 31), B=(2, 3, None), C=(20, 28, 42))
        b = sources["changes"]["B"]
        b["booking"]["worker"] = "shared"
        b["runs"] = [author("B", "shared", 2, 3), author("B", "shared", 32, 40, "repair")]
        b.update(checks=[job("B", "design", "b" * 40, 3, 4, "failure"), job("B", "regression", "b" * 40, 3, 4)],
                 reviews=[], merge=None, main_checks=[])
        c = sources["changes"]["C"]
        c["booking"].update(at=iso(2), worker="shared")
        c["runs"][0]["worker"] = "shared"
        sources["busy"] = [dict(worker="shared", started=iso(a), completed=iso(b)) for a, b in ((0, 2), (3, 4))]
        return plan, sources

    def test_work_that_has_to_wait_does_not_keep_its_worker(self):
        plan, sources = self.shared_worker()
        _, report = self.score(plan, sources)
        self.assertEqual((report["parallel_use"], report["capacity"]["possible_ms"]), ("unused", 16000))
        self.assertEqual(report["capacity"]["dispatch_wait_ms"]["C"], 16000)
        # Without the dependency, B was booked first and does take the worker.
        _, report = self.score(*self.shared_worker(()))
        self.assertNotIn("C", report["capacity"]["dispatch_wait_ms"])

    def test_a_held_prerequisite_decides_nothing_about_a_waiting_repair(self):
        plan, sources = self.shared_worker()
        sources["changes"]["A"]["sources_complete"] = False
        _, report = self.score(plan, sources)
        self.assertEqual(report["capacity"]["dispatch_wait_ms"]["C"], 16000)
        self.assertEqual((report["parallel_use"], report["capacity"]["parallel_ms"]), ("unused", 0))
        plan["changes"][2]["after"] = ["B"]  # Now nothing can run in parallel.
        observed, report = self.score(plan, sources)
        working = [(list(row["eligible"]), row.get("unsure", [])) for row in observed["windows"] if row["running"] == ["A"]]
        self.assertEqual(working, [(["A"], []), (["A"], ["B"])])  # The worker of B is busy until 4, then B waits.
        self.assertEqual((report["parallel_use"], report["capacity"]["possible_ms"]), ("unknown", 0))

    def test_a_held_prerequisite_leaves_its_dependent_undecided(self):
        plan, sources = example()
        for item in plan["changes"]:
            item["after"] = ["A"] if item["id"] == "C" else []
        sources["changes"]["A"]["sources_complete"] = False
        observed, report = self.score(plan, sources)
        self.assertFalse(any("C" in row.get("blocked", {}) for row in observed["windows"]))
        self.assertNotIn("C", report["capacity"]["dispatch_wait_ms"])
        self.assertGreaterEqual(report["undecided_ms"], 62000)
        sources["changes"]["A"]["receipt"] = None  # Perhaps received, perhaps not recorded.
        _, report = self.score(plan, sources)
        self.assertEqual([report["changes"][key]["state"] for key in "ABC"], ["unobserved", "autonomous", "prerequisite-unknown"])

    def test_a_worker_on_other_work_is_not_free(self):
        def busy(*rows):
            return lambda sources: sources.update(busy=[
                dict(worker="private-worker-C", started=iso(a), completed=b and iso(b)) for a, b in rows])

        for booked in (1, None):
            observed, report = self.planned({}, booked, busy((-5, 30), (40, 50)))
            self.assertEqual(report["capacity"]["dispatch_wait_ms"]["C"], 22000)
            self.assertEqual((report["worker_wait_ms"], report["undecided_ms"]), (40000, 0))
            self.assertNotIn("private-", json.dumps(observed))
            # Known to be occupied, whatever it depends on.
            self.assertEqual(self.planned(None, booked, busy((0, None)))[1]["undecided_ms"], 1000 if booked else 9000)

        def reviewing(sources):  # The worker for C reviews A from 13 to 15.
            sources["changes"]["A"]["runs"][1]["worker"] = "private-worker-C"

        for booked in (1, None):
            _, report = self.planned({}, booked, reviewing)
            self.assertEqual(report["capacity"]["dispatch_wait_ms"]["C"], 60000)

        def shared(sources):
            for row in sources["changes"].values():
                row["booking"]["worker"] = row["runs"][0]["worker"] = "private-shared"

        for booked in (1, None):
            _, report = self.planned({}, booked, shared)
            self.assertEqual((report["parallel_use"], report["worker_wait_ms"]), ("none", 18000))
        observed, _ = self.planned(None, None, shared)
        self.assertEqual(observed["windows"][1]["blocked"], {"B": "worker", "C": "worker"})
        self.assertFalse(any("unsure" in row for row in observed["windows"]))

    def test_irrelevant_occupation_does_not_split_windows(self):
        plan, sources = example()
        observed = record.build(plan, sources)
        self.assertEqual([row["begin"] // 1000 - BASE for row in observed["windows"]],
                         [0, 1, 2, 9, 10, 18, 20, 28, 61, 62, 70, 80])
        # B is already complete when its worker reviews C.
        sources["changes"]["C"]["runs"][1]["worker"] = "private-worker-B"
        self.assertEqual(record.build(plan, sources)["windows"], observed["windows"])

    def test_parallel_work_and_invalid_plans(self):
        def together(sources):
            sources["changes"]["A"]["runs"][0]["completed"] = iso(14)

        _, report = self.planned({}, None, together)
        self.assertEqual((report["parallel_use"], report["capacity"]["parallel_ms"]), ("used", 4000))
        for after in (["A"], ["missing"], "B", None, ["B", "B"]):
            plan, sources = example()
            plan["changes"][0]["after"] = after
            observed = record.build(example()[0], sources)
            for call in (lambda: record.build(plan, sources), lambda: metrics.measure(plan, observed)):
                self.assertRaises(ValueError, call)
        for busy in (None, [dict(worker="w", started=iso(3), completed=iso(2))]):
            plan, sources = example()
            self.assertRaises(ValueError, record.build, plan, sources | dict(busy=busy))

    def test_waiting_for_ci_or_review_is_not_waiting_for_assignment(self):
        def waits(plan, sources):
            return self.score(plan, sources)[1]["capacity"]["dispatch_wait_ms"]

        self.assertEqual(waits(*example()), {"A": 1000, "B": 1000, "C": 1000})
        # A waits from the first failure at 5 until its repair starts at 7.
        plan, sources = repaired()
        self.assertEqual(waits(plan, sources)["A"], 3000)
        # Without a repair, that wait lasts until the end of the record.
        a = sources["changes"]["A"]
        a["runs"] = a["runs"][:1]
        a.update(checks=a["checks"][:2], reviews=[], merge=None, main_checks=[], receipt=None)
        self.assertEqual(waits(plan, sources)["A"], 96000)

    def test_events_are_ordered_and_output_is_deterministic(self):
        plan, sources = repaired()
        first = record.build(plan, sources)
        for row in sources["changes"].values():
            for name in ("runs", "inputs", "checks", "reviews", "main_checks"):
                row[name].reverse()
        self.assertEqual(first, record.build(plan, sources))
        for row in first["changes"].values():
            keys = [(e["at"], record.ORDER.index(e["kind"])) for e in row["events"]]
            self.assertEqual(keys, sorted(keys))
        plan, sources = example()
        a = sources["changes"]["A"]
        a["booking"]["at"] = iso(2)
        a["inputs"].append(dict(at=iso(2), ref="same-time", origin="human"))
        a["reviews"][0].update(requested=iso(13), at=iso(13))
        kinds = [e["kind"] for e in record.build(plan, sources)["changes"]["A"]["events"]]
        self.assertEqual(kinds[:5], ["reserved", "started", "intervention", "checked", "reviewed"])

    def test_clocks_are_aligned_or_the_change_is_held(self):
        remote = ("checks", "main_checks")

        def shift(sources, seconds):
            def move(value):
                return (datetime.fromisoformat(value.replace("Z", "+00:00")) + timedelta(seconds=seconds)).isoformat()
            for change in sources["changes"].values():
                change["merge"]["at"] = move(change["merge"]["at"])
                for row in (row for name in remote for row in change[name]):
                    row.update(started=move(row["started"]), completed=move(row["completed"]))

        plan, expected = example()
        for seconds in (-3, 3):
            plan, sources = example()
            shift(sources, seconds)
            # Uncorrected, the remote times no longer fit around the local ones.
            self.assertFalse(self.score(plan, sources)[1]["live_confirmed"])
            sources["github_offset_us"] = [seconds * 1_000_000] * 2
            self.assertEqual(record.build(plan, sources), record.build(plan, expected))

        # A: the author starts at 2, CI runs 10-13, the merge is at 17, main CI 18-20 and receipt at 24.
        def review(second):
            return lambda r: (r["A"]["runs"][1].update(completed=iso(second), observed=iso(second)),
                              r["A"]["reviews"][0].update(at=iso(second)))

        def expiry(second):
            return lambda r: r["A"]["reviews"][0].update(expires=iso(second))

        def receipt(second):
            return lambda r: r["A"]["receipt"].update(at=iso(second))

        def start(second):
            return lambda r: r["A"]["runs"][0].update(requested=iso(2), started=iso(second), observed=iso(12))

        for edit, inside, outside in ((review, 16.5, 16.499999), (expiry, 21.499999, 21.5), (receipt, 21.499999, 21.5),
                                      (start, 9.5, 9.499999)):
            for second, held in ((inside, True), (outside, False)):
                with self.subTest(edit=edit.__name__, second=second):
                    plan, sources = example()
                    sources["github_offset_us"] = [-500_000, 500_000]
                    edit(second)(sources["changes"])
                    observed, report = self.score(plan, sources)
                    self.assertEqual("unordered-clocks" in observed["changes"]["A"]["reasons"], held)
                    # The scorer also needs the review to be valid at completion and receipt.
                    self.assertEqual(report["live_confirmed"], not held and edit is not expiry, report)
                    self.assertEqual(report["changes"]["B"]["state"], "autonomous")
        for bad in (None, [0], [1, 0], [0.0, 1], [True, 1]):
            plan, sources = example()
            sources["github_offset_us"] = bad
            with self.assertRaises((ValueError, KeyError, TypeError)):
                record.build(plan, sources)

    def test_repeated_checks_at_merge_and_receipt(self):
        def rerun(stream, start, end, tree=None):
            def edit(rows):
                checks = rows["A"][stream]
                extra = dict(checks[0], job="rerun", started=iso(start),
                             completed=None if end is None else iso(end),
                             conclusion=None if end is None else "success")
                if tree:
                    extra.update(head=tree, tree=tree)
                checks.insert(0, extra)
            return edit

        for stream, cutoff, reason in (("checks", 17, "merged-before-approval"),
                                       ("main_checks", 24, "received-before-main-checks")):
            for end in (None, cutoff + 1):
                self.held(reason, rerun(stream, cutoff - 1, end))
            self.held(reason, rerun(stream, cutoff, None))
            for start, end in ((cutoff - 3, cutoff - 1), (cutoff + 1, None), (cutoff + 1, cutoff + 2)):
                plan, sources = example()
                rerun(stream, start, end)(sources["changes"])
                _, report = self.score(plan, sources)
                self.assertTrue(report["live_confirmed"], report)
        plan, sources = example()
        rerun("checks", 16, None, "9" * 40)(sources["changes"])
        self.assertTrue(self.score(plan, sources)[1]["live_confirmed"])

    def test_later_success_cannot_rewrite_or_supply_receipt_evidence(self):
        for prior in (True, False):
            plan, sources = example()
            a = sources["changes"]["A"]
            late = dict(a["main_checks"][0], job="late", started=iso(25), completed=iso(26))
            if not prior:
                a["main_checks"].pop(0)
            a["main_checks"].insert(0, late)
            observed, report = self.score(plan, sources)
            self.assertEqual(report["live_confirmed"], prior)
            if prior:
                self.assertEqual(report["changes"]["A"]["receipt_ms"], 4000)
            for key in ("B", "C"):
                self.assertEqual(report["changes"][key]["state"], "autonomous")

    def test_a_shared_github_second_is_never_ordered(self):
        """Each local decision, moved to either end of a remote second, is held. Just outside, it is not."""
        def receipt(rows, second):
            rows["A"]["receipt"].update(at=iso(second))

        def approval(rows, second):
            rows["A"]["runs"][1].update(completed=iso(16.9))
            rows["A"]["reviews"][0].update(at=iso(second))

        def repair(rows, second):
            rows["A"]["runs"][1].update(requested=iso(4), started=iso(second), observed=iso(8))

        # Main CI ends within second 20, PR CI within 13 and the failed job within 6.
        for edit, second, factory in ((receipt, 20, example), (approval, 13, example), (repair, 6, repaired)):
            for at, held in ((second, True), (second + 0.999999, True), (second + 1, False)):
                with self.subTest(edit=edit.__name__, at=at):
                    plan, sources = factory()
                    edit(sources["changes"], at)
                    observed, report = self.score(plan, sources)
                    self.assertEqual("unordered-clocks" in observed["changes"]["A"]["reasons"], held)
                    self.assertEqual(report["live_confirmed"], not held, observed["changes"]["A"]["reasons"])

    def test_evidence_from_before_the_work_is_held(self):
        def early_review(rows):
            a = rows["A"]
            a["runs"][0].update(requested=iso(2), started=iso(3))
            a["runs"][-1].update(requested=iso(0), started=iso(1), observed=iso(2))
            a["reviews"][0].update(requested=iso(1))

        def early_jobs(count):
            def edit(rows):
                for row in rows["A"]["checks"][-count:]:
                    row.update(started=iso(0.5))
            return edit

        # CI began 1.5 seconds before the author.
        self.held("evidence-before-work", lambda rows: rows["A"]["runs"][0].update(
            requested=iso(11.5), started=iso(11.5), completed=iso(12), observed=iso(12)))
        for factory in (example, repaired):
            for edit in (early_review, early_jobs(1), early_jobs(2)):
                self.held("evidence-before-work", edit, factory=factory)

    def test_evidence_split_between_attempts_is_not_current(self):
        plan, sources = repaired()
        # One job for the new version began before the repair did.
        sources["changes"]["A"]["checks"][2]["started"] = iso(4)
        self.assertNotEqual(self.score(plan, sources)[1]["changes"]["A"]["state"], "autonomous")

    def test_simultaneous_decisions_are_held(self):
        def withdrawn(rows):
            a = rows["A"]
            a["runs"][1]["completed"] = iso(19.5)
            a["reviews"][0]["expires"] = iso(18.5)
            for ref, result in (("second", "pass"), ("third", "withdrawn")):
                a["reviews"].append(a["reviews"][0] | dict(ref=ref, family="f2", at=iso(19.2), result=result,
                                                          expires=iso(40)))

        self.held("unordered-records", withdrawn)
        # A review requested at the instant of the repair belongs to neither attempt.
        self.held("unordered-records", lambda rows: rows["A"]["reviews"][0].update(requested=iso(7)), factory=repaired)

    def test_late_failure_of_the_old_attempt_is_not_a_new_repair(self):
        plan, sources = repaired()
        a = sources["changes"]["A"]
        a["checks"][1].update(completed=iso(8), conclusion="failure")
        a["runs"].append(author("A", "private-worker-A", 9, 12, "repair"))
        observed, report = self.score(plan, sources)
        self.assertEqual([e["kind"] for e in observed["changes"]["A"]["events"]].count("repair_started"), 1)
        self.assertTrue(report["live_confirmed"], report)

    def test_unfinished_main_checks_must_match_the_merge(self):
        def add(**values):
            return lambda rows: rows["A"]["main_checks"].append(
                rows["A"]["main_checks"][0] | dict(job="extra", completed=None, conclusion=None) | values)

        self.held("main-check-mismatch", add(started=iso(25), head="f" * 40, tree="f" * 40))
        for second in (16, 17):
            def edit(rows):
                add(started=iso(second))(rows)
                rows["A"]["receipt"] = None
            self.held("main-check-mismatch", edit)

    def test_starts_within_one_millisecond_are_held(self):
        def start(rows, key, fraction):
            rows[key]["booking"]["at"] = iso(1)
            rows[key]["runs"][0].update(requested=iso(2), started=iso(2).replace("Z", fraction), observed=iso(3))

        def reverse(rows):
            start(rows, "A", ".000900Z")
            start(rows, "B", ".000100Z")

        self.held("duplicate-start", reverse, "AB")

    def test_reused_identifiers_are_seen_in_broken_records(self):
        def unmerged(rows):
            rows["A"].update(merge=None)
            rows["A"]["main_checks"][0]["job"] = rows["B"]["main_checks"][0]["job"]

        self.held("duplicate-job", unmerged, "AB")
        for name in ("booking", "merge", "receipt"):
            self.held("duplicate-" + name, lambda rows: rows["A"][name].update(ref=rows["B"][name]["ref"], at="bad"), "AB")

    def test_identifiers_are_compared_by_value(self):
        def pair(first, second):
            def edit(rows):
                rows["A"]["checks"][0]["job"], rows["B"]["checks"][0]["job"] = first, second
            return edit

        self.held("duplicate-job", pair(123, "123"), "AB")
        # A malformed value is not an identifier, so it cannot collide with a valid one.
        self.held("invalid-record", pair(True, "True"))

    def test_malformed_values_are_held(self):
        def put(path, name, value):
            def edit(rows):
                row = rows["A"]
                for step in path:
                    row = row[step]
                row[name] = value
            return edit

        for path, name, value in (
            (("receipt",), "head", "A" * 40), (("receipt",), "tree", "a" * 39), (("runs", 0), "role", "observer"),
            (("runs", 0), "purpose", "retry"), (("checks", 0), "conclusion", "maybe"), (("reviews", 0), "family", ""),
            (("reviews", 0), "result", "maybe"), ((), "inputs", {}), (("runs", 0), "thread", True),
        ):
            self.held("invalid-record", put(path, name, value))
        self.held("target-mismatch", put(("receipt",), "target", "base-B"))
        self.held("invalid-time", put(("inputs", 0), "at", "soon"))
        # The last GitHub second reaches past the end of the record.
        self.held("invalid-clock", lambda rows: rows["A"]["checks"].append(
            job("A", "design", "f" * 40, 98, 100)))
        plan, sources = example()
        sources["changes"]["A"]["checks"][0]["job"] = 123
        self.assertTrue(self.score(plan, sources)[1]["live_confirmed"])
        for edit in (lambda p, s: p.update(fixed_ms=True), lambda p, s: s["changes"].update(D={})):
            plan, sources = example()
            edit(plan, sources)
            with self.assertRaises(ValueError):
                record.build(plan, sources)

    def test_remaining_hold_rules(self):
        self.held("duplicate-start", lambda rows: rows["A"]["runs"].append(author("A", "private-worker-A", 11, 12)))
        self.held("missing-start-record", lambda rows: rows["A"]["runs"][0].update(purpose="repair"))
        for kind, row in (("booking", "booking"), ("merge", "merge"), ("receipt", "receipt")):
            self.held("duplicate-" + kind, lambda rows: rows["B"][row].update(ref=rows["A"][row]["ref"]), "AB")
        self.held("unmerged-main-check", lambda rows: rows["A"].update(merge=None))
        self.held("invalid-clock", lambda rows: rows["A"]["inputs"].append(
            dict(at=iso(101), ref="late", origin="human")))
        self.held("invalid-record", lambda rows: rows["A"]["runs"][0].update(thread=None))
        # The scorer cannot separate the first millisecond from the fixed plan.
        self.held("invalid-clock", lambda rows: rows["A"]["booking"].update(at=iso(0.0005)))
        plan, sources = example()
        sources["mode"] = "trial"
        self.assertTrue(all("mode-mismatch" in row["reasons"]
                            for row in record.build(plan, sources)["changes"].values()))

    def test_author_thread_separation_and_consistency(self):
        # All three changes sharing one worker and thread are held.
        plan, sources = example()
        for key in "ABC":
            sources["changes"][key]["booking"]["worker"] = "shared-worker"
            sources["changes"][key]["runs"][0].update(worker="shared-worker", thread="shared-thread")
        observed, report = self.score(plan, sources)
        self.assertFalse(report["live_confirmed"])
        for key in "ABC":
            self.assertIn("duplicate-thread", observed["changes"][key]["reasons"])
            self.assertFalse(observed["changes"][key]["complete"])

        # Only the two changes sharing an author thread are held; C remains autonomous.
        self.held("duplicate-thread", lambda rows: rows["B"]["runs"][0].update(thread="private-thread-A"), "AB")

        # A broken record (missing start) still participates in duplicate-thread detection.
        def broken_and_shared(rows):
            rows["A"]["runs"][0].update(started=None, thread="shared-broken-thread")
            rows["B"]["runs"][0].update(thread="shared-broken-thread")

        observed, report = self.held("duplicate-thread", broken_and_shared, "AB")
        self.assertIn("missing-start-record", observed["changes"]["A"]["reasons"])

        # Reviewers sharing a thread across changes are not held.
        plan, sources = example()
        for key in "ABC":
            sources["changes"][key]["runs"][1]["thread"] = "shared-reviewer-thread"
        self.assertTrue(self.score(plan, sources)[1]["live_confirmed"])

        # Mismatched author thread within one change is held deterministically regardless of run order.
        plan, sources = repaired()
        sources["changes"]["A"]["runs"][1]["thread"] = "other-thread-A"
        observed, report = self.score(plan, sources)
        self.assertFalse(report["live_confirmed"])
        self.assertIn("thread-mismatch", observed["changes"]["A"]["reasons"])
        sources["changes"]["A"]["runs"].reverse()
        self.assertEqual(observed, record.build(plan, sources))

    def test_unexpected_repair_runs_are_held(self):
        # Repair run with no prior failure or rejection.
        observed, report = self.held(
            "unexpected-repair",
            lambda rows: rows["A"]["runs"].append(author("A", "private-worker-A", 11, 12, "repair")),
        )
        self.assertFalse(report["live_confirmed"])

        # Repair run before or at the instant of the first failure (t=5).
        for start in (4.5, 5):
            with self.subTest(start=start):
                observed, report = self.held(
                    "unexpected-repair",
                    lambda rows, s=start: rows["A"]["runs"].append(
                        author("A", "private-worker-A", s, s + 0.4, "repair")
                    ),
                    factory=repaired,
                )
                self.assertFalse(report["live_confirmed"])

        # A second repair run after a legitimate post-failure repair continues that repair.
        plan, sources = repaired()
        sources["changes"]["A"]["runs"].append(author("A", "private-worker-A", 11, 12, "repair"))
        self.assertTrue(self.score(plan, sources)[1]["live_confirmed"])

    def answered(self):
        """Each author answers the request first and works in a second run, as worker_dispatch.py asks."""
        plan, sources = example()
        for key, row in sources["changes"].items():
            first = row["runs"][0]
            offset = dict(A=0, B=8, C=60)[key]
            first.update(started=iso(offset + 5), requested=iso(offset + 4), observed=iso(offset + 6))
            ack = author(key, first["worker"], offset + 2, offset + 3, "ack") | dict(
                run=key + "-answer", confirmed=iso(offset + 4))
            row["runs"].insert(0, ack)
        return plan, sources

    def test_an_answer_before_the_work_is_not_a_start(self):
        plan, sources = self.answered()
        observed, report = self.score(plan, sources)
        self.assertTrue(report["live_confirmed"], report)
        for row in sources["changes"].values():
            row["runs"] = row["runs"][1:]
        without, _ = self.score(plan, sources)
        self.assertEqual(observed, without)  # No event, no active time and no shorter wait.
        started = [e for e in observed["changes"]["A"]["events"] if e["kind"] == "started"]
        self.assertEqual([e["at"] for e in started], [(BASE + 5) * 1000])
        plan, sources = self.answered()
        for row in sources["changes"].values():
            row["runs"].reverse()  # The order of the rows decides nothing.
        self.assertEqual(self.score(plan, sources)[0], observed)

    def test_an_answer_that_may_hide_work_is_held(self):
        def ack(**values):
            return lambda rows: rows["A"]["runs"][0].update(values)

        def extra(purpose, start, end, **values):
            return lambda rows: rows["A"]["runs"].append(
                author("A", "private-worker-A", start, end, purpose) | values)

        def micro(second):
            return iso(second).replace("Z", ".000001Z")

        for code, edit in (
                ("reversed-time", ack(confirmed=iso(3))), ("reversed-time", ack(confirmed=iso(5))),
                ("reversed-time", ack(confirmed=iso(2))), ("reversed-time", ack(confirmed=iso(7))),
                ("reversed-time", ack(completed=iso(5))), ("reversed-time", ack(completed=micro(4))),
                ("reversed-time", lambda rows: rows["A"]["booking"].update(at=micro(2))),
                ("reversed-time", ack(started=iso(11), requested=iso(11), observed=iso(11), completed=iso(12),
                                      confirmed=iso(13))),
                ("invalid-record", lambda rows: rows["A"]["runs"][0].pop("confirmed")),
                ("invalid-time", ack(confirmed="later")), ("invalid-clock", ack(confirmed=iso(101))),
                ("run-not-completed", ack(completed=None, status="running")),
                ("run-not-completed", ack(completed=None)), ("run-not-completed", ack(status="interrupted")),
                ("missing-start-record", ack(started=None)),
                ("missing-start-record", lambda rows: rows["A"]["runs"].pop(1)),
                ("worker-mismatch", ack(worker="private-other")), ("thread-mismatch", ack(thread="private-other")),
                ("invalid-record", ack(role="reviewer")), ("invalid-record", ack(role="recipient")),
                ("invalid-record", ack(purpose="answer")),
                ("duplicate-ack", extra("ack", 3, 4, run="again", completed=micro(3), confirmed=iso(4))),
                ("duplicate-run", lambda rows: rows["A"]["runs"][0].update(run=rows["A"]["runs"][1]["run"])),
                ("duplicate-start", extra("start", 11, 12)), ("unexpected-repair", extra("repair", 11, 12)),
                ("evidence-before-work", lambda rows: rows["A"]["checks"][0].update(started=iso(3)))):
            self.held(code, edit, factory=self.answered)

    def test_an_answer_keeps_threads_apart(self):
        def shared(rows):
            rows["A"]["runs"][0]["thread"] = rows["B"]["runs"][1]["thread"]

        observed, _ = self.held("duplicate-thread", shared, "AB", factory=self.answered)
        self.assertIn("thread-mismatch", observed["changes"]["A"]["reasons"])

    def test_an_answer_does_not_replace_a_failure_before_a_repair(self):
        def factory():
            plan, sources = repaired()
            first = sources["changes"]["A"]["runs"][0]
            first.update(started=iso(3), requested=iso(3))
            sources["changes"]["A"]["runs"].append(
                author("A", first["worker"], 1, 1, "ack") | dict(run="answer", started=iso(1).replace("Z", ".1Z"),
                                                                completed=iso(2), confirmed=iso(2).replace("Z", ".5Z")))
            return plan, sources

        observed, report = self.score(*factory())
        self.assertTrue(report["live_confirmed"], observed["changes"]["A"]["reasons"])
        self.assertEqual([e["kind"] for e in observed["changes"]["A"]["events"] if "start" in e["kind"]],
                         ["started", "repair_started"])
        self.held("unexpected-repair", lambda rows: rows["A"].update(checks=rows["A"]["checks"][2:]), factory=factory)

    def test_command_line(self):
        plan, sources = example()
        tool = Path(__file__).with_name("trial_record.py")
        with TemporaryDirectory() as folder:
            paths = [Path(folder, "plan.json"), Path(folder, "sources.json")]
            for path, value in zip(paths, (plan, sources)):
                path.write_text(json.dumps(value), encoding="utf-8")
            command = [sys.executable, "-B", str(tool), *map(str, paths)]
            out = subprocess.run(command, capture_output=True, check=True, text=True).stdout
            self.assertTrue(metrics.measure(plan, json.loads(out))["live_confirmed"])
            for broken in ('{"changes": []}', "not json", json.dumps(sources | dict(through="now"))):
                paths[1].write_text(broken, encoding="utf-8")
                self.assertEqual(subprocess.run(command, capture_output=True).returncode, 2)


if __name__ == "__main__":
    unittest.main()
