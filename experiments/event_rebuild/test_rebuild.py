# Synthetic examples only. No historical timings, review records or real pull requests.
"""Synthetic delivery faults against offline, host-supplied GitHub records."""
from dataclasses import replace
import json
from subprocess import CalledProcessError
import unittest

from rebuild import ROOT, Delivery, Record, Snapshot, rebuild
from inbox import Inbox, Notice

PR = ("example/beta", 7)
OTHER = (PR[0], 8)
RUNS = json.loads((ROOT / "experiments/runtime_history/beta.json").read_text("utf8"))["rows"]


def runs(pr):
    return tuple(r for r in RUNS if r["group"] == f"pr-{pr[1]}")


def source(pr):
    history = runs(pr)
    head = max(history, key=lambda r: r["queued"])["sha"]
    request = Record("request", "q", head, "owner", "judge", 1)
    review = Record("review", "r", head, "judge", "owner", 2, "q", "APPROVED")
    receipt = Record("receipt", "ack", head, "owner", None, 3, "r")
    return Snapshot(pr, head, (request, review, receipt), history)


class Rebuild(unittest.TestCase):
    def setUp(self):
        self.original = source(PR)
        self.events = [Delivery(PR, i, row) for i, row in enumerate(self.original.records)]

    def test_incremental_feed_needs_rebuild_after_gap_reordering_or_edit(self):
        a, b, c = self.events
        changed = replace(b, body=replace(b.body, author="other"))
        for stream in ([a, c], [b, a, c], [a, b, changed]):
            feed = Inbox("test")
            with self.assertRaises(ValueError):
                for event in stream:
                    row = event.body
                    feed.push("test", event.cursor, Notice(row.id, row.at, row.author))
            self.assertFalse(feed.valid)
            self.assertEqual(rebuild([PR], stream, source)[PR].records, self.original.records)

    def test_damaged_deliveries_rebuild_exact_ids_and_ci(self):
        a, b, c = self.events
        old = replace(b, body=replace(b.body, head=runs(PR)[0]["sha"]))
        conflict = replace(b, body=replace(b.body, verdict="CHANGES_REQUESTED"))
        for case, stream in {
            "normal": [a, b, c], "duplicate": [a, a, b, b, c, c],
            "late": [c, b, a, old], "gap": [a, c],
            "conflict": [a, b, conflict, c], "missing-last": [a, b], "silent": [],
        }.items():
            with self.subTest(case=case):
                calls = []

                def read(pr):
                    calls.append(pr)
                    return self.original

                result = rebuild([PR], stream, read, due=[] if stream else [PR])[PR]
                self.assertEqual(calls, [PR])
                self.assertEqual(result.head, self.original.head)
                self.assertEqual(result.records, self.original.records)
                self.assertEqual(result.stage, "received")
                self.assertEqual(result.ci, {r["id"]: r["result"] for r in runs(PR)
                                             if r["sha"] == self.original.head})
                self.assertEqual(len(result.ci), 3)

    def test_repeat_poll_does_not_add_anything(self):
        first = rebuild([PR], self.events, source)
        self.assertEqual(rebuild([PR], reversed(self.events), source), first)
        duplicate = replace(self.original, records=self.original.records * 2, runs=self.original.runs * 2)
        self.assertEqual(rebuild([PR], self.events, lambda _: duplicate), first)

    def test_notification_cannot_expand_watch_scope_or_supply_a_receipt(self):
        fake = replace(self.events[-1], pr=OTHER)
        self.assertEqual(rebuild([PR], [fake], self.fail), {})
        incomplete = replace(self.original, records=self.original.records[:2])
        result = rebuild([PR], self.events, lambda _: incomplete)[PR]
        self.assertEqual((result.stage, result.records), ("reviewed", incomplete.records))

    def test_hold_only_unreadable_pr_then_retry_without_notice(self):
        def read(pr):
            if pr == PR:
                raise TimeoutError
            return source(pr)

        both = rebuild([PR, OTHER], self.events, read, due=[OTHER])
        self.assertEqual(both[PR].stage, "held")
        self.assertEqual(both[PR].records, ())
        self.assertEqual(both[OTHER].stage, "received")
        self.assertEqual(rebuild([PR], [], source, due=[PR])[PR].stage, "received")

    def test_missing_or_inconsistent_source_cannot_borrow_a_receipt(self):
        q, r, ack = self.original.records
        for snapshot in (None, source(OTHER), replace(self.original, complete=False),
                         replace(self.original, runs=runs(OTHER)),
                         replace(self.original, records=(q, r, ack, replace(ack, author="other")))):
            result = rebuild([PR], self.events, lambda _: snapshot)[PR]
            self.assertEqual(result.stage, "held")

    def test_redelivery_cannot_finish_another_revision_or_review(self):
        q, r, ack = self.original.records
        original = replace(self.original, records=(q, r, replace(ack, head=runs(PR)[0]["sha"])))
        result = rebuild([PR], self.events, lambda _: original)[PR]
        self.assertEqual(result.stage, "reviewed")
        self.assertEqual(result.records, (q, r))

    def assert_held(self, snapshot):
        def read(pr):
            if pr == OTHER:
                return source(pr)
            if isinstance(snapshot, Exception):
                raise snapshot
            return snapshot

        views = rebuild([PR, OTHER], self.events, read, due=[OTHER])
        self.assertEqual(views[OTHER].stage, "received")
        self.assertEqual(views[PR].stage, "held")
        self.assertEqual(views[PR].records, ())

    def test_unbound_current_records_must_not_disappear(self):
        q, r, ack = self.original.records
        denial = replace(r, id="deny", verdict="CHANGES_REQUESTED")
        for extra in (replace(denial, author="other"), replace(denial, reply=None),
                      replace(ack, id="second", author="other"), replace(ack, id="second", reply=None)):
            with self.subTest(extra=extra):
                self.assert_held(replace(self.original, records=(q, r, ack, extra)))
            with self.subTest(old=extra):
                old = replace(extra, head=runs(PR)[0]["sha"])
                snapshot = replace(self.original, records=(q, r, ack, old))
                self.assertEqual(rebuild([PR], self.events, lambda _: snapshot)[PR].stage, "received")
        for records in ((denial,), (ack,), (q, denial, replace(ack, reply="deny")),
                        (q, r, replace(ack, reply="prior")), (q, r, replace(ack, author="judge")),
                        (q, r, replace(ack, at=r.at)), (q, r, replace(ack, reply=None))):
            with self.subTest(records=records):
                self.assert_held(replace(self.original, records=records))

    def test_nonterminal_runs_are_held(self):
        run = self.original.runs[-1]
        for value in ("", " ", "in_progress", "queued", "pending", "unknown", None):
            with self.subTest(value=value):
                self.assert_held(replace(self.original, runs=(dict(run, result=value),)))

    def test_same_second_run_with_explicit_conclusion(self):
        run = self.original.runs[-1]
        short = dict(run, jobs=[], started=run["queued"], finished=run["queued"],
                     updated=run["queued"], result="cancelled")
        snapshot = replace(self.original, runs=(short,))
        result = rebuild([PR], self.events, lambda _: snapshot)[PR]
        self.assertEqual(result.ci, {run["id"]: "cancelled"})
        self.assertEqual(result.stage, "received")
        self.assert_held(replace(snapshot, runs=(dict(short, updated="2001-01-01T00:00:00Z"),)))

    def test_reader_exceptions_are_local(self):
        for error in (RuntimeError("offline"), CalledProcessError(1, "fixture")):
            with self.subTest(error=error):
                self.assert_held(error)

    def test_blank_head_is_not_a_pending_review(self):
        self.assert_held(replace(self.original, head="  "))

    def test_changes_requested_then_new_head_reviewed(self):
        q, r, ack = self.original.records
        old_head = runs(PR)[0]["sha"]
        prior = (replace(q, id="q0", head=old_head),
                 replace(r, id="r0", head=old_head, reply="q0", verdict="CHANGES_REQUESTED"))
        before = replace(self.original, head=old_head, records=prior)
        self.assertEqual(rebuild([PR], self.events, lambda _: before)[PR].stage, "changes-requested")
        for current, stage in [((q,), "requested"), ((q, r), "reviewed"), ((q, r, ack), "received")]:
            after = replace(self.original, records=prior + current)
            actual = rebuild([PR], self.events[:1], lambda _: after)[PR]
            self.assertEqual((actual.stage, actual.records), (stage, current))

    def test_all_archived_actions_heads_match_direct_lookup(self):
        for group, head in {(r["group"], r["sha"]) for r in RUNS}:
            pr = (PR[0], int(group.split("-")[1]))
            original = Snapshot(pr, head, (), runs(pr))
            result = rebuild([pr], [], lambda _: original, due=[pr])[pr]
            self.assertEqual(result.ci, {r["id"]: r["result"] for r in runs(pr) if r["sha"] == head})
            self.assertEqual(result.stage, "pending")


if __name__ == "__main__":
    unittest.main()
