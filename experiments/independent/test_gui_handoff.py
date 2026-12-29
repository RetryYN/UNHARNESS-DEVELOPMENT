"""Adversarial handoffs in a private SQLite ledger and inbox. No GUI or model calls."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import sys
from threading import Barrier
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "unharness"))
from allowance import Reading
from gui_notify import Signal, notify
from gui_relay import Session, Supervisor, Transfer
from runtime import transaction
import test_gui_relay as fixture


class Handoff(unittest.TestCase):
    def setUp(self):
        self.c = c = fixture.Relay()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.old, self.new = c.ui["ag"], c.ui["claude"]
        self.transfer = Transfer(1, "limit", "no-start-1", fixture.BRIEF.remaining)

    def totals(self):
        with transaction(self.c.path) as db:
            return (tuple(db.execute("SELECT count(*),count(settled),sum(actual) FROM portions").fetchone()),
                    db.execute("SELECT count(*) FROM gui_mail WHERE kind='received'").fetchone()[0])

    def finish(self, actor, task, generation, run):
        c = self.c
        dest = Session(c.reopen(), c.ui[actor].peer)
        args = task.operation, generation, run
        self.assertEqual(dest.report(*args, "done", "new-proof"), "submitted")
        receipt = dict(run=run, target=task.target, observed=(actor, fixture.ACTORS[actor][1]),
                       decision="done", actuals={replace(fixture.WEEK, source=actor): 2}, evidence="new-proof")
        self.assertEqual(c.reopen().confirm(*args[:2], **receipt), "confirmed")
        for _ in range(2):
            self.assertEqual(Session(c.reopen(), c.source.peer).receive(*args, "new-proof"), "done")
        self.assertEqual(c.reopen().confirm(*args[:2], **receipt), "received")
        self.assertFalse(dest.start(*args[:2], task.target, fixture.BRIEF.question)["start"])

    def test_late_result_after_started_successor(self):
        # A started run keeps its own operation. Only the saved remainder may move.
        c = self.c
        stop = c.partial()
        self.assertEqual(c.host.record_stop("one", 1, **stop), "stopped")
        next_task = fixture.task_for("next", target=stop["checkpoint"])
        brief = replace(fixture.BRIEF, previous="one", remaining=stop["remaining"])
        self.assertEqual(c.offer(next_task, "claude", brief)["state"], "reserved")
        run = c.take("claude", next_task)
        self.assertNotEqual(run, stop["run"])
        for phase in ("started", "received"):
            before = c.reopen().status("next")
            self.assertEqual(before["phase"], phase)
            counts = self.totals()
            with self.assertRaises(ValueError):
                self.old.report("one", 1, stop["run"], "done", "late")
            with self.assertRaises(ValueError):
                c.source.receive("one", 1, stop["run"], "late")
            with self.assertRaises(ValueError):
                c.source.receive("next", 1, stop["run"], "late")
            self.assertEqual(c.reopen().status("next"), before)
            self.assertEqual(self.totals(), counts)
            if phase == "started":
                self.finish("claude", next_task, 1, run)
        self.assertEqual(c.host.status("one")["phase"], "stopped")
        self.assertEqual(self.totals(), ((2, 2, 3), 1))

    def test_partial_stop_does_not_enable_transfer(self):
        c = self.c
        data = c.partial()
        for field in ("terminated", "children_terminated", "edits_saved"):
            with self.subTest(field=field):
                with self.assertRaisesRegex(ValueError, "unconfirmed stop"):
                    c.reopen().record_stop("one", 1, **(data | {field: None}))
                with self.assertRaisesRegex(ValueError, "reconcile first"):
                    c.offer(actor="claude", switch=self.transfer)
                self.assertEqual(c.reopen().status("one")["phase"], "started")
                self.assertEqual(self.totals(), ((1, 0, None), 0))
                self.assertEqual(self.new.listen(), [])
        self.assertEqual(c.reopen().record_stop("one", 1, **data), "stopped")
        self.assertEqual(self.totals(), ((1, 1, 1), 0))

    def test_changed_scope_blocks_old_work_but_not_independent_request(self):
        c = self.c
        c.offer()
        c.offer(actor="claude", switch=self.transfer)
        # The trusted host has observed a change. GUI delivery is tested separately.
        allowed = {"one": "tree1", "free": "independent"}
        host = Supervisor(c.host.ledger, *c.host.ids,
                          verify=lambda job: allowed.get(job["operation"]) == job["target"],
                          clock=lambda: c.now)
        successor = Session(host, self.new.peer)
        request, = successor.listen()
        successor.ack(request["seq"])
        allowed["one"] = "tree2"
        with self.assertRaises(ValueError):
            successor.start("one", 2, "tree1", "q1")
        with self.assertRaises(ValueError):
            successor.start("one", 2, "tree2", "q1")
        self.assertEqual(host.status("one")["phase"], "acknowledged")
        self.assertEqual(self.totals(), ((2, 1, 0), 0))
        other = fixture.task_for("free", target="independent")
        self.assertEqual(host.schedule(c.source.peer, fixture.BRIEF, other,
                                       [fixture.candidate("claude", other)])["state"], "reserved")
        request, = successor.listen()
        self.assertEqual(request["operation"], "free")
        successor.ack(request["seq"])
        self.assertTrue(successor.start("free", 1, other.target, "q1")["start"])
        self.assertEqual(host.status("one")["phase"], "acknowledged")

    def test_withdrawal_after_start_rejects_submission(self):
        c = self.c
        c.offer()
        c.offer(actor="claude", switch=self.transfer)
        run = c.take("claude", c.job, generation=2)
        c.current = False
        with self.assertRaises(ValueError):
            Session(c.reopen(), self.new.peer).report("one", 2, run, "done", "v1")
        self.assertEqual(c.host.status("one")["phase"], "started")
        self.assertEqual(self.totals(), ((2, 1, 0), 0))

    def test_change_after_submission_is_checked_again_before_receipt(self):
        c = self.c
        c.offer()
        c.offer(actor="claude", switch=self.transfer)
        run = c.take("claude", c.job, generation=2)
        self.assertEqual(self.new.report("one", 2, run, "done", "v1"), "submitted")
        c.current = False
        with self.assertRaisesRegex(ValueError, "changed evidence or authority"):
            c.reopen().confirm("one", 2, run=run, target="tree1", observed=("claude", "claude"),
                               actuals={replace(fixture.WEEK, source="claude"): 2},
                               evidence="v1", decision="done")
        with self.assertRaises(ValueError):
            Session(c.reopen(), c.source.peer).receive("one", 2, run, "v1")
        self.assertEqual(c.host.status("one")["phase"], "submitted")
        self.assertEqual(c.reopen().holds(), [dict(operation="one", generation=2, reason="unverified")])
        self.assertEqual(self.totals(), ((2, 1, 0), 0))

    def test_missing_and_unknown_signal_are_not_stop_evidence(self):
        c = self.c
        c.offer()
        calls = []

        def deliver(batch):
            calls.append(batch)
            if len(calls) == 1:
                return None  # No transport available.
            raise TimeoutError  # It may have been delivered.

        signal = Signal(c.host.scope, self.old.peer.actor, self.old.peer.epoch, 610, deliver)
        for attempt, expected in enumerate(("unavailable", "unknown", "no-new-notices")):
            state = notify(Session(c.reopen(), self.old.peer), signal, approved=True,
                           reconnected=attempt > 0)
            self.assertEqual(state, expected)
            self.assertEqual(c.host.status("one")["phase"], "offered")
            self.assertEqual(self.totals(), ((1, 0, None), 0))
            with transaction(c.path) as db:
                stored, = db.execute("SELECT state FROM gui_signals").fetchall()
                self.assertEqual(stored[0], "unknown" if attempt else "unavailable")
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(self.old.listen()), 1)
        self.assertFalse(self.new.listen())
        c.take("ag", c.job)
        with self.assertRaisesRegex(ValueError, "reconcile first"):
            c.offer(actor="claude", switch=self.transfer)
        self.assertEqual(self.totals(), ((1, 0, None), 0))

    def test_same_notice_wakes_old_and_new_readers(self):
        c = self.c
        c.offer()
        stale, = self.old.listen()
        c.offer(actor="claude", switch=self.transfer)
        current, = self.new.listen()
        with self.assertRaises(ValueError):
            self.old.ack(current["seq"])
        self.assertEqual(self.new.listen(), [current])
        gate = Barrier(5)

        def consume(actor):
            reader = Session(c.reopen(), c.ui[actor].peer)
            gate.wait(timeout=10)
            if actor == "ag":
                for seq in (stale["seq"], current["seq"]):
                    with self.assertRaises(ValueError):
                        reader.ack(seq)
                for generation in (1, 2):
                    with self.assertRaises(ValueError):
                        reader.start("one", generation, "tree1", "q1")
                return None
            reader.ack(current["seq"])
            return reader.start("one", 2, "tree1", "q1")

        with ThreadPoolExecutor(5) as pool:
            results = list(pool.map(consume, ["ag", "claude", "ag", "claude", "claude"]))
        accepted = [r for r in results if r]
        self.assertEqual(len(accepted), 3)
        self.assertEqual(sum(r["start"] for r in accepted), 1)
        run, = {r["run"] for r in accepted}
        for kind in ("done", "pass"):
            with self.assertRaisesRegex(ValueError, "superseded"):
                self.old.report("one", 1, run, kind, "late")
        self.finish("claude", c.job, 2, run)
        self.assertEqual(self.totals(), ((2, 2, 2), 1))

    def test_unobserved_usage_never_restores_the_last_reservation(self):
        c = self.c
        window = replace(fixture.WEEK, source="ag")
        c.host.ledger.observe(window, Reading(c.now, 650, 3))
        data = c.partial()
        self.assertEqual(c.host.ledger.balance(window, c.now).available, 0)
        with self.assertRaisesRegex(ValueError, "missing usage"):
            c.reopen().record_stop("one", 1, **(data | {"actuals": {}}))
        with self.assertRaisesRegex(ValueError, "reconcile first"):
            c.offer(actor="claude", switch=self.transfer)
        self.assertEqual(c.reopen().ledger.balance(window, c.now).available, 0)
        self.assertEqual(c.host.status("one")["phase"], "started")
        self.assertEqual(self.new.listen(), [])
        self.assertEqual(self.totals(), ((1, 0, None), 0))
        for _ in range(2):
            c.reopen().record_stop("one", 1, **data)
        self.assertEqual(self.totals(), ((1, 1, 1), 0))
        self.assertEqual(c.reopen().ledger.balance(window, c.now).available, 2)

    def test_two_unused_transfers_cannot_revive_old_generations(self):
        c = self.c
        c.offer()
        first, = self.old.listen()
        c.offer(actor="claude", switch=self.transfer)
        second, = self.new.listen()
        again = replace(self.transfer, generation=2, unused_proof="no-start-2")
        self.assertEqual(c.offer(actor="ag", switch=again)["generation"], 3)
        self.assertEqual(self.totals(), ((3, 2, 0), 0))
        run = c.take("ag", c.job, generation=3)
        for peer, notice in ((self.old, first), (self.new, second)):
            self.assertEqual(peer.listen(), [])
            with self.assertRaisesRegex(ValueError, "superseded"):
                peer.ack(notice["seq"])
            with self.assertRaisesRegex(ValueError, "superseded"):
                peer.start("one", notice["generation"], "tree1", "q1")
            with self.assertRaisesRegex(ValueError, "superseded"):
                peer.report("one", notice["generation"], run, "done", "old-result")
        self.finish("ag", c.job, 3, run)
        self.assertEqual(self.totals(), ((3, 3, 2), 1))
