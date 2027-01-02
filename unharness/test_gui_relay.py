"""Isolated GUI sessions. Synthetic model receipts, real SQLite and contested delivery."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import sqlite3
from dataclasses import replace
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch

from allowance import Ledger, Policy, Reading
from gui_relay import Brief, Peer, Renewal, Session, Supervisor, Transfer
from placement import ReviewPlan, place
from runtime import transaction
from test_placement import option, TASK, WEEK

ACTORS = {"codex": ("openai", "gpt"), "ag": ("gemini", "gemini"), "claude": ("anthropic", "claude")}
BRIEF = Brief("change", "issue-7", "remaining-1", "allowed-diff", "q1", 600, ("base",))


def task_for(op, stage="research", target="tree1"):
    return replace(TASK, operation=op, target=target, purpose="review" if stage == "review" else "work",
                   suite=replace(TASK.suite, stage=stage))


def candidate(actor, task, **kw):
    provider, _ = ACTORS[actor]
    return option(replace(WEEK, source=actor), name=actor+"-model", provider=provider, task=task, **kw)


class Relay(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ledger"
        self.now, self.current = 11, True
        self.host = self.reopen()
        self.ui = {}
        for actor, (_, family) in ACTORS.items():
            c = candidate(actor, TASK)
            w = c.needs[0].window
            self.host.ledger.configure(w, Policy(cap=60, protect=True))
            self.host.ledger.observe(w, Reading(1, 650, 60))
            self.ui[actor] = self.host.bind(Peer(actor, 1), c.route, family, 610)
        self.source = self.ui["codex"]
        self.job = task_for("one")

    def reopen(self, **kw):
        return Supervisor(Ledger(self.path), TASK.tenant, TASK.contract, TASK.project,
                          verify=lambda j: self.current, clock=lambda: self.now, **kw)

    def offer(self, task=None, actor="ag", brief=BRIEF, **kw):
        t = task or self.job
        return self.host.schedule(self.source.peer, brief, t, [candidate(actor, t)], **kw)

    def take(self, actor, task, generation=1):
        session = self.ui[actor]
        notice, = [n for n in session.listen() if n["operation"] == task.operation and n["kind"] == "request"]
        session.ack(notice["seq"])
        first = session.start(task.operation, generation, task.target, BRIEF.question)
        self.assertTrue(first["start"])
        return first["run"]

    def complete(self, actor, task, kind, contributors=None, generation=1, sender="codex"):
        op = task.operation
        run = self.take(actor, task, generation)
        dest, source = self.ui[actor], self.ui[sender]
        evidence = "proof-"+op
        for _ in range(2):
            self.assertEqual(dest.report(op, generation, run, kind, evidence), "submitted")
        with self.assertRaises(ValueError):
            source.receive(op, generation, run, evidence)
        final = dict(run=run, evidence=evidence, observed=(actor, ACTORS[actor][1]),
                     actuals={replace(WEEK, source=actor): 2}, target=task.target,
                     decision=kind, blind=True, contributors=contributors)
        self.assertEqual(self.host.confirm(op, generation, **final), "confirmed")
        self.assertEqual(source.receive(op, generation, run, evidence), kind)
        self.assertEqual(self.host.confirm(op, generation, **final), "received")
        return run

    def test_expiry_while_waiting_to_bind_keeps_the_current_peer(self):
        import runtime

        waiting = Event()
        lock = runtime.lock_step

        def traced(db, *args, **kwargs):
            db.set_trace_callback(lambda sql: waiting.set() if sql == "BEGIN IMMEDIATE" else None)
            return lock(db, *args, **kwargs)

        peer = Peer("ag", 2)
        route = candidate("ag", TASK).route
        with ThreadPoolExecutor(1) as pool:
            with transaction(self.path), patch.object(runtime, "lock_step", traced):
                pending = pool.submit(self.host.bind, peer, route, "gemini", 20)
                self.assertTrue(waiting.wait(5))
                self.now = 20
            with self.assertRaisesRegex(ValueError, "unknown identity or lease"):
                pending.result(timeout=5)
        self.assertEqual(self.ui["ag"].listen(), [])
        self.host.bind(peer, route, "gemini", 610)

    def test_six_directions_including_response_and_host_receipt(self):
        for i, (sender, dest) in enumerate(permutations(ACTORS, 2)):
            t = task_for("op"+str(i))
            b = replace(BRIEF, remaining=t.operation)
            self.host.schedule(self.ui[sender].peer, b, t, [candidate(dest, t)], defer=True)
            self.assertFalse(self.ui[dest].active())
            with self.assertRaises(ValueError):
                self.ui[dest].send(t.operation, 1)
            for _ in range(2):
                self.assertEqual(self.ui[sender].send(t.operation, 1), "offered")
            self.complete(dest, t, "done", sender=sender)
        for ui in self.ui.values():
            receipts = ui.listen()
            self.assertEqual([r["kind"] for r in receipts], ["received", "received"])
            for receipt in receipts:
                ui.ack(receipt["seq"])
            self.assertFalse(ui.listen() or ui.active())
        with transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*),sum(actual) FROM portions").fetchone()[:], (6, 12))

    def test_simultaneous_requests_progress_and_reconnect(self):
        ui = self.ui["ag"]
        with ThreadPoolExecutor(3) as pool:
            wake = pool.submit(ui.listen, 3)
            a, b = (pool.submit(self.offer, task_for(k), "ag", replace(BRIEF, remaining=k))
                    for k in ("a", "b"))
            self.assertEqual([a.result()["state"], b.result()["state"]], ["reserved", "reserved"])
            self.assertTrue(wake.result())
        reopened = Session(self.reopen(), ui.peer)
        self.assertEqual({x["operation"] for x in reopened.listen()}, {"a", "b"})
        for op in ("a", "b"):
            run = self.take("ag", task_for(op))
            for k in range(12):
                ui.report(op, 1, run, "progress", "p"+str(k))
            ui.report(op, 1, run, "done", "diff-"+op)
        batch = self.source.listen()
        self.assertEqual(len(batch), 4)
        self.assertEqual([m["item"] for m in batch if m["kind"] == "progress"], ["p11", "p11"])
        self.assertEqual(len([m for m in batch if m["kind"] == "result"]), 2)

    def test_concurrent_offer_start_and_lost_response(self):
        with ThreadPoolExecutor(6) as pool:
            offers = list(pool.map(lambda _: self.offer()["state"], range(6)))
            self.assertEqual(offers.count("reserved"), 1)
            ui = self.ui["ag"]
            ui.ack(ui.listen()[0]["seq"])
            runs = list(pool.map(lambda _: ui.start("one", 1, "tree1", "q1"), range(6)))
        self.assertEqual(sum(r["start"] for r in runs), 1)
        self.assertEqual(len({r["run"] for r in runs}), 1)
        self.host = self.reopen()
        with self.assertRaises(ValueError):
            self.offer(actor="claude", switch=Transfer(1, "limit", "claim", "left"))
        self.assertEqual(self.host.status("one")["windows"][0]["reserved"], 3)
        self.assertIsNone(self.host.status("one")["windows"][0]["actual"])
        self.assertEqual(self.offer(task_for("alias"))["reason"], "same-subject")
        self.assertEqual(self.offer(task_for("two"), "claude", replace(BRIEF, remaining="other"))["state"],
                         "reserved")
        self.complete("claude", task_for("two"), "done")

    def booking_rows(self):
        with transaction(self.path) as db:
            return tuple(db.execute("SELECT count(*) FROM " + table).fetchone()[0]
                         for table in ("gui_jobs", "gui_mail", "portions"))

    def wait_for_gui_lock(self, action, change):
        # The writer still owns the lock when SQLite starts the competing BEGIN.
        entered = Event()
        connect = sqlite3.connect

        def traced(*args, **kwargs):
            db = connect(*args, **kwargs)
            db.set_trace_callback(lambda sql: entered.set() if sql == "BEGIN IMMEDIATE" else None)
            return db

        with ThreadPoolExecutor(1) as pool, closing(connect(self.path)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            with patch("runtime.sqlite3.connect", traced):
                result = pool.submit(action)
                self.assertTrue(entered.wait(5))
                self.assertFalse(result.done())
                change(writer)
                writer.commit()
                return result.result(timeout=5)

    def test_gui_lock_withdrawal(self):
        def revoke(db):
            db.execute("DELETE FROM gui_peers WHERE actor='codex'")

        with self.assertRaisesRegex(ValueError, "inactive connection"):
            self.wait_for_gui_lock(self.offer, revoke)
        self.assertEqual(self.booking_rows(), (0, 0, 0))

    def test_gui_lock_deadline(self):
        with self.assertRaisesRegex(ValueError, "expired request"):
            self.wait_for_gui_lock(self.offer, lambda db: setattr(self, "now", BRIEF.deadline))
        self.assertEqual(self.booking_rows(), (0, 0, 0))

    def test_gui_lock_start_rechecks_authority_and_deadline(self):
        self.offer()
        worker = self.ui["ag"]
        worker.ack(worker.listen()[0]["seq"])

        def start():
            return worker.start("one", 1, "tree1", "q1")

        with self.assertRaisesRegex(ValueError, "changed evidence or authority"):
            self.wait_for_gui_lock(start, lambda db: setattr(self, "current", False))
        self.current = True
        with self.assertRaisesRegex(ValueError, "not ready"):
            self.wait_for_gui_lock(start, lambda db: setattr(self, "now", BRIEF.deadline))
        self.assertEqual(self.host.status("one")["phase"], "acknowledged")
        self.assertNotIn("run", self.host.status("one"))
        with transaction(self.path) as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT actual,settled FROM portions")],
                             [(None, None)])

    def test_gui_lock_second_clock(self):
        self.offer(defer=True)
        worker = self.ui["ag"]
        for attempt in (self.source, worker):
            if attempt is worker:
                self.source.send("one", 1)
                seq = worker.listen()[0]["seq"]
            ticks = iter((11, BRIEF.deadline))
            with patch.object(attempt.host, "clock", lambda: next(ticks, 11)):
                with self.assertRaisesRegex(ValueError, "expired"):
                    if attempt is worker:
                        worker.ack(seq)
                    else:
                        self.source.send("one", 1)
            with transaction(self.path) as db:
                self.assertEqual([r[0] for r in db.execute("SELECT observed FROM gui_start_checks")],
                                 [BRIEF.deadline])
                db.execute("DELETE FROM gui_start_checks")

    def gui_busy(self, action, *, commit):
        # A reader permits BEGIN IMMEDIATE but prevents COMMIT in rollback mode.
        connect = sqlite3.connect
        statements = []

        def immediate(*args, **kwargs):
            kwargs["timeout"] = 0
            db = connect(*args, **kwargs)
            db.set_trace_callback(statements.append)
            return db

        with closing(connect(self.path)) as holder:
            holder.execute("BEGIN" if commit else "BEGIN IMMEDIATE")
            holder.execute("SELECT count(*) FROM gui_jobs").fetchone()
            with patch("runtime.sqlite3.connect", immediate), self.assertRaises(sqlite3.OperationalError) as err:
                action()
            self.assertEqual(err.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
        self.assertEqual(statements.count("BEGIN IMMEDIATE"), 1)
        self.assertEqual(statements.count("COMMIT"), int(commit))

    def assert_unsettled_on_save_error(self, action, phase):
        import gui_relay
        with (patch.object(gui_relay, "settle_in", wraps=gui_relay.settle_in) as settle,
              patch.object(gui_relay, "_save", side_effect=RuntimeError("save failed")),
              self.assertRaises(RuntimeError)):
            action()
        self.assertEqual(settle.call_count, 1)
        self.assertEqual(self.host.status("one")["phase"], phase)
        with transaction(self.path) as db:
            self.assertIsNone(db.execute("SELECT settled FROM portions").fetchone()[0])

    def test_gui_lock_before_booking_and_commit(self):
        import gui_relay
        self.current = False
        with self.assertRaisesRegex(ValueError, "unconfirmed assignment"):
            self.offer()
        self.current = True
        self.assertEqual(self.booking_rows(), (0, 0, 0))
        for commit in (False, True):
            with self.subTest(commit=commit), patch.object(gui_relay, "place_in", wraps=gui_relay.place_in) as place:
                self.gui_busy(self.offer, commit=commit)
                self.assertEqual(place.call_count, int(commit))
                self.assertEqual(self.booking_rows(), (0, 0, 0))
        self.offer()
        self.offer()
        self.assertEqual(self.booking_rows(), (1, 1, 1))
        self.assertNotIn("run", self.host.status("one"))
        worker = self.ui["ag"]
        worker.ack(worker.listen()[0]["seq"])
        for commit in (False, True):
            with self.subTest(start_commit=commit), patch.object(gui_relay, "_save", wraps=gui_relay._save) as save:
                self.gui_busy(lambda: worker.start("one", 1, "tree1", "q1"), commit=commit)
                self.assertEqual(save.call_count, int(commit))
            self.assertEqual(self.host.status("one")["phase"], "acknowledged")
            self.assertNotIn("run", self.host.status("one"))
        self.assertTrue(worker.start("one", 1, "tree1", "q1")["start"])

    def test_gui_lock_switch_and_expiry_rollback(self):
        import gui_relay
        self.offer()
        before = self.host.status("one")
        switch = Transfer(1, "limit", "no-start", "next-part", ("checkpoint",))
        for action in (lambda: self.offer(actor="claude", switch=switch),
                       lambda: self.host.expire("one", 1, unused_proof="unused")):
            for commit in (False, True):
                with patch.object(gui_relay, "settle_in", wraps=gui_relay.settle_in) as settle:
                    self.gui_busy(action, commit=commit)
                    self.assertEqual(settle.call_count, int(commit))
                self.assertEqual(self.booking_rows(), (1, 1, 1))
                self.assertEqual(self.host.status("one")["booking"], before["booking"])
                self.assertEqual(self.host.status("one")["phase"], "offered")
                with transaction(self.path) as db:
                    self.assertIsNone(db.execute("SELECT settled FROM portions").fetchone()[0])
            self.assert_unsettled_on_save_error(action, "offered")
            self.now = BRIEF.deadline
        for _ in range(2):
            self.assertEqual(self.host.expire("one", 1, unused_proof="unused"), "expired")
        with transaction(self.path) as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT actual,settled FROM portions")],
                             [(0, BRIEF.deadline)])

    def test_gui_lock_stop_rollback(self):
        import gui_relay
        receipt = self.partial()

        def stop():
            return self.host.record_stop("one", 1, **receipt)

        for commit in (False, True):
            with patch.object(gui_relay, "settle_in", wraps=gui_relay.settle_in) as settle:
                self.gui_busy(stop, commit=commit)
                self.assertEqual(settle.call_count, int(commit))
            self.assertEqual(self.host.status("one")["phase"], "started")
            with transaction(self.path) as db:
                self.assertIsNone(db.execute("SELECT settled FROM portions").fetchone()[0])
        self.assert_unsettled_on_save_error(stop, "started")
        for _ in range(2):
            self.assertEqual(stop(), "stopped")
        with transaction(self.path) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT actual FROM portions")], [1])

    def test_gui_lock_confirmation_rollback(self):
        import gui_relay
        self.offer()
        run = self.take("ag", self.job)
        self.ui["ag"].report("one", 1, run, "done", "proof")

        def confirm():
            return self.host.confirm("one", 1, target=self.job.target, run=run, evidence="proof",
                                     actuals={replace(WEEK, source="ag"): 2}, decision="done",
                                     observed=("ag", "gemini"))

        for commit in (False, True):
            with patch.object(gui_relay, "settle_in", wraps=gui_relay.settle_in) as settle:
                self.gui_busy(confirm, commit=commit)
                self.assertEqual(settle.call_count, int(commit))
            self.assertEqual(self.host.status("one")["phase"], "submitted")
            with transaction(self.path) as db:
                self.assertIsNone(db.execute("SELECT settled FROM portions").fetchone()[0])
        self.assert_unsettled_on_save_error(confirm, "submitted")
        for _ in range(2):
            self.assertEqual(confirm(), "confirmed")
        with transaction(self.path) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT actual FROM portions")], [2])
            self.assertEqual(db.execute("SELECT count(*) FROM gui_mail WHERE kind='decision'").fetchone()[0], 1)

    def test_block_handoff_refresh_same_tick_and_old_reply(self):
        self.offer()
        ag = self.ui["ag"]
        old = ag.listen()[0]["seq"]
        ag.ack(old)
        self.host.ledger.observe(replace(WEEK, source="ag"), Reading(11, 650, 0, blocked=True))
        with self.assertRaisesRegex(ValueError, "^not ready$"):
            ag.start("one", 1, "tree1", "q1")
        change = Transfer(1, "limit", "no-start", "next-part", ("checkpoint",))
        self.assertEqual(self.offer(actor="claude", switch=change)["generation"], 2)
        for callback in (lambda: ag.ack(old), lambda: ag.start("one", 1, "tree1", "q1"),
                         lambda: ag.report("one", 1, "fake", "done", "fake"),
                         lambda: self.offer(actor="claude", switch=change)):
            with self.assertRaises(ValueError):
                callback()
        card = self.ui["claude"].view("one", 2)
        self.assertEqual(card["brief"]["remaining"], "next-part")
        self.assertEqual(card["brief"]["evidence"], ["base", "checkpoint"])
        self.assertEqual(card["windows"][0]["available"], 57)
        self.complete("claude", self.job, "done", generation=2)
        with transaction(self.path) as db:
            self.assertEqual(sorted(r[0] for r in db.execute("SELECT actual FROM portions")), [0, 2])

    def test_failed_switch_rolls_back_even_if_no_other_candidate(self):
        self.offer()
        with self.assertRaises(ValueError):
            self.offer(switch=Transfer(1, "stopped", "safe", "rest"))
        self.assertEqual(self.host.status("one")["generation"], 1)
        self.assertIsNone(self.host.status("one")["windows"][0]["actual"])
        self.assertEqual(len(self.ui["ag"].listen()), 1)

    def crash_transfer(self, task, others, **kw):
        """ag の接続だけが次の世代へ進んだ直後に、ag を含む候補へ移す。ag は実績が速く、順位では先頭。"""
        self.host.schedule(self.source.peer, BRIEF, task, [candidate("ag", task)], **kw)
        self.ui["ag"] = self.host.bind(Peer("ag", 2), candidate("ag", TASK).route, "gemini", 610)
        return self.host.schedule(self.source.peer, BRIEF, task, [candidate("ag", task, elapsed=10), *(candidate(a, task) for a in others)],
                                  switch=Transfer(1, "limit", "no-start", "rest"), **kw)

    def test_transfer_after_reconnect_prefers_another_actor(self):
        moved = self.crash_transfer(self.job, ["claude"])
        self.assertEqual((moved["actor"], moved["generation"]), ("claude", 2))
        self.complete("claude", self.job, "done", generation=2)

    def test_transfer_after_reconnect_keeps_the_former_actor_when_nobody_else_can_take_it(self):
        authors = (("claude", "claude"),)
        for name, others, blocked, stage, kw in (
                ("sole", [], False, "research", {}), ("sender", ["codex"], False, "research", {}),
                ("limit", ["claude"], True, "research", {}),
                ("author", ["claude"], False, "review", dict(contributors=authors))):
            with self.subTest(name):
                self.setUp()
                if blocked:
                    self.host.ledger.observe(replace(WEEK, source="claude"), Reading(11, 650, 0, blocked=True))
                moved = self.crash_transfer(task_for("one", stage), others, **kw)
                self.assertEqual((moved["actor"], moved["generation"]), ("ag", 2))

    def test_transfer_after_reconnect_still_rejects_a_conflicting_route(self):
        with self.assertRaisesRegex(ValueError, "conflicting route"):
            self.crash_transfer(self.job, ["ag", "claude"])
        self.assertEqual(self.host.status("one")["generation"], 1)

    def partial(self):
        self.offer()
        run = self.take("ag", self.job)
        self.ui["ag"].report("one", 1, run, "progress", "partial")
        return dict(target="tree1", run=run, observed=("ag", "gemini"), reason="limit",
                    evidence="signed-stop", checkpoint="partial-v2", remaining="untouched",
                    contributors=(("child", "other"),), actuals={replace(WEEK, source="ag"): 1},
                    terminated=True, children_terminated=True, edits_saved=True)

    def test_lost_session_or_incomplete_stop_cannot_trigger_restart(self):
        receipt = self.partial()
        for invalid in (dict(target="other"), dict(observed=("ag", "claude")), dict(run="other"),
                        dict(terminated=False), dict(children_terminated=None), dict(edits_saved=1),
                        dict(contributors=None), dict(actuals={}), dict(actuals={WEEK: 1}),
                        dict(remaining=BRIEF.remaining), dict(evidence=""), dict(reason="timeout")):
            with self.assertRaises(ValueError):
                self.host.record_stop("one", 1, **(receipt | invalid))
        self.current = False
        with self.assertRaises(ValueError):
            self.host.record_stop("one", 1, **receipt)
        self.current = True
        status = self.host.status("one")
        self.assertEqual(status["phase"], "started")
        self.assertIsNone(status["windows"][0]["actual"])
        self.assertEqual([n["kind"] for n in self.source.listen()], ["progress"])
        self.ui["ag"].report("one", 1, receipt["run"], "done", "full")
        with self.assertRaises(ValueError):
            self.host.record_stop("one", 1, **receipt)

    def test_stopped_handoff_preserves_original_acceptance_reference(self):
        stop = self.partial()
        self.host.record_stop("one", 1, **stop)
        self.host = self.reopen()
        task = task_for("next", target=stop["checkpoint"])
        brief = replace(BRIEF, previous="one", remaining=stop["remaining"])
        with self.assertRaisesRegex(ValueError, "changed handoff reference"):
            self.offer(task, "claude", replace(brief, reference="issue-8"))
        self.assertIsNone(self.source.view("one", 1)["successor"])
        self.assertFalse(self.ui["claude"].listen())
        self.assertEqual(self.offer(task, "claude", brief)["state"], "reserved")
        notice, = self.ui["claude"].listen()
        self.assertEqual(notice["item"], BRIEF.reference)
        self.assertEqual(self.ui["claude"].view("next", 1)["brief"]["reference"], BRIEF.reference)

    def legacy_successor(self):
        from dataclasses import asdict
        from gui_relay import _encode, _load, _save
        stop = self.partial()
        self.host.record_stop("one", 1, **stop)
        task = task_for("next", target=stop["checkpoint"])
        brief = replace(BRIEF, previous="one", remaining=stop["remaining"], deadline=20)
        self.offer(task, "claude", brief, defer=True)
        # 旧版が通知前に保存できた、親と参照の異なる予約を再現する。
        legacy = replace(brief, reference="issue-8")
        with transaction(self.path) as db:
            child = _load(db, self.host.scope, task.operation)
            child["brief"]["reference"] = legacy.reference
            child["fixed"] = _encode([self.source.peer.actor, asdict(legacy), asdict(task)])
            _save(db, self.host.scope, child)
        self.host = self.reopen()
        self.source.send(task.operation, 1)
        return task, legacy

    def test_legacy_successor_cannot_switch_but_can_expire_and_recover(self):
        task, legacy = self.legacy_successor()
        with self.assertRaisesRegex(ValueError, "changed handoff reference"):
            self.offer(task, "ag", legacy, switch=Transfer(1, "limit", "unused", legacy.remaining))
        self.assertFalse(self.ui["ag"].listen())
        self.assertIsNone(self.host.status("next")["windows"][0]["actual"])
        self.now = 20
        self.host.expire("next", 1, unused_proof="unused")
        fresh = replace(task, operation="fresh")
        brief = replace(legacy, reference=BRIEF.reference, deadline=BRIEF.deadline)
        self.assertEqual(self.offer(fresh, "ag", brief)["state"], "reserved")
        self.assertEqual(self.offer(fresh, "ag", brief)["state"], "existing")
        self.assertEqual(self.ui["ag"].listen()[0]["item"], BRIEF.reference)
        self.complete("ag", fresh, "done")
        with transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*),sum(actual) FROM portions").fetchone()[:], (3, 3))

    def stop_claude(self, task, checkpoint, remaining, generation=1):
        run = self.take("claude", task, generation)
        self.host.record_stop(task.operation, generation, run=run, target=task.target, observed=("claude", "claude"),
                              evidence="stop-" + task.operation, checkpoint=checkpoint, remaining=remaining,
                              reason="limit", contributors=(), actuals={replace(WEEK, source="claude"): 1},
                              terminated=True, children_terminated=True, edits_saved=True)

    def stopped_legacy_successor(self):
        task, legacy = self.legacy_successor()
        self.stop_claude(task, "partial-v3", "last")
        return task_for("last", target="partial-v3"), replace(legacy, previous="next", remaining="last")

    def test_second_stop_of_legacy_successor_recovers_original_reference(self):
        tail, legacy = self.stopped_legacy_successor()
        with self.assertRaisesRegex(ValueError, "changed handoff reference"):
            self.offer(tail, "ag", legacy)
        brief = replace(legacy, reference=BRIEF.reference)
        self.assertEqual(self.offer(tail, "ag", brief)["state"], "reserved")
        self.assertEqual(self.ui["ag"].listen()[0]["item"], BRIEF.reference)
        with self.assertRaises(ValueError):
            self.offer(replace(tail, operation="duplicate"), "claude", brief)
        move = Transfer(1, "limit", "unused", brief.remaining)
        self.assertEqual(self.offer(tail, "claude", brief, switch=move)["generation"], 2)
        self.stop_claude(tail, "partial-v4", "final", generation=2)
        end = task_for("end", target="partial-v4")
        self.assertEqual(self.offer(end, "ag", replace(brief, previous="last", remaining="final"))["state"],
                         "reserved")
        self.complete("ag", end, "done")

    def test_received_result_starts_a_new_reference_chain(self):
        self.offer()
        self.complete("ag", self.job, "done")
        task = task_for("new", target="tree2")
        brief = replace(BRIEF, previous="one", reference="issue-8")
        self.offer(task, "claude", brief)
        self.stop_claude(task, "tree3", "rest")
        tail = task_for("again", target="tree3")
        remaining = replace(brief, previous="new", remaining="rest")
        with self.assertRaisesRegex(ValueError, "changed handoff reference"):
            self.offer(tail, "ag", replace(remaining, reference=BRIEF.reference))
        self.assertEqual(self.offer(tail, "ag", remaining)["state"], "reserved")
        notice, = (m for m in self.ui["ag"].listen() if m["operation"] == tail.operation)
        self.assertEqual(notice["item"], brief.reference)

    def test_inconsistent_stopped_ancestry_never_reassigns(self):
        for op, field, value in (("one", "brief.previous", "next"), ("one", "successor", "other"),
                                 ("one", "generation", 2), ("one", "operation", "other"),
                                 ("one", "stop.checkpoint", "other"), ("one", "brief.request", "other"),
                                 ("one", "brief.reference", "issue-8"), ("next", "brief.previous", None),
                                 ("one", "phase", "received")):
            with self.subTest(op, field=field):
                self.setUp()
                tail, brief = self.stopped_legacy_successor()
                with transaction(self.path) as db:
                    db.execute("UPDATE gui_jobs SET data=json_set(data, ?, ?) WHERE operation=?",
                               ("$." + field, value, op))
                for ref in (BRIEF.reference, brief.reference):
                    with self.assertRaises(ValueError):
                        self.offer(tail, "ag", replace(brief, reference=ref))
                self.assertIsNone(self.source.view("next", 1)["successor"])
                self.assertFalse(self.ui["ag"].listen())

    def test_sealed_run_preserves_evidence_and_only_remaining_work_survives(self):
        receipt = self.partial()
        worker = self.ui["ag"]
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(lambda _: self.host.record_stop("one", 1, **receipt), range(4))),
                             ["stopped"] * 4)
        self.host = self.reopen()
        for changed in ({"remaining": "extra"}, {"actuals": {replace(WEEK, source="ag"): 0}}):
            with self.assertRaises(ValueError):
                self.host.record_stop("one", 1, **(receipt | changed))
        self.assertFalse(worker.start("one", 1, "tree1", "q1")["start"])
        self.assertFalse(worker.active())
        with self.assertRaises(ValueError):
            worker.report("one", 1, receipt["run"], "done", "late")
        with self.assertRaises(ValueError):
            self.offer(actor="claude", switch=Transfer(1, "limit", "claimed", "untouched"))
        message, = self.source.listen()
        self.assertEqual((message["kind"], message["item"]), ("handoff", "signed-stop"))
        self.source.ack(message["seq"])
        self.assertEqual(self.source.active()[0]["phase"], "stopped")
        tail = task_for("next", target="partial-v2")
        brief = replace(BRIEF, previous="one", remaining="untouched", evidence=("checks",))
        self.assertEqual(self.offer(tail, "claude", replace(brief, previous=None))["reason"], "same-subject")
        for t, b in ((self.job, brief), (replace(tail, target="wrong"), brief),
                     (tail, replace(brief, remaining="everything")), (tail, replace(brief, scope="wider")),
                     (tail, replace(brief, deadline=601))):
            with self.assertRaises(ValueError):
                self.offer(t, "claude", b)
        self.host.revoke(worker.peer)
        self.assertEqual(self.offer(tail, "ag", brief)["state"], "waiting")
        self.assertEqual(self.source.view("one", 1)["windows"][0]["actual"], 1)
        self.assertIsNone(self.source.view("one", 1)["successor"])
        self.assertEqual(self.offer(tail, "claude", brief)["state"], "reserved")
        self.assertEqual(self.source.view("one", 1)["successor"], "next")
        self.assertEqual(self.offer(tail, "claude", brief)["state"], "existing")
        with self.assertRaises(ValueError):
            self.offer(replace(tail, operation="again"), "claude", brief)
        status = self.host.status("next")
        self.assertEqual(status["brief"]["evidence"], ["base", "signed-stop", "checks"])
        self.assertEqual(status["writers"], [["ag", "gemini"], ["child", "other"]])
        self.complete("claude", tail, "done")
        self.assertFalse(self.source.active())
        with transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*),sum(actual) FROM portions").fetchone()[:], (2, 3))

    def test_partial_implementation_needs_reviewer_independent_of_both_authors(self):
        work = task_for("edit", "implementation")
        def plan(t, writers, actors):
            review = task_for("review", "review", t.target)
            return ReviewPlan(review, tuple(candidate(a, review) for a in actors), {}, writers)
        self.offer(work, review_plan=plan(work, (), ("codex", "claude")))
        run = self.take("ag", work)
        self.host.record_stop("edit", 1, target=work.target, run=run, observed=("ag", "gemini"),
                              reason="stopped", evidence="process-exit", checkpoint="v2", remaining="tail",
                              contributors=(), actuals={replace(WEEK, source="ag"): 2},
                              terminated=True, children_terminated=True, edits_saved=True)
        t = task_for("finish", "implementation", "v2")
        b = replace(BRIEF, previous="edit", remaining="tail")
        authors = (("ag", "gemini"),)
        with self.assertRaises(ValueError):
            self.offer(t, "claude", b, review_plan=plan(t, (), ("codex",)))
        blocked = self.offer(t, "claude", b, review_plan=plan(t, authors, ("ag", "claude")))
        self.assertEqual(blocked["state"], "waiting")
        self.assertEqual(self.offer(t, "claude", b, review_plan=plan(t, authors, ("codex",)))["state"],
                         "reserved")
        self.complete("claude", t, "done")
        review = task_for("review", "review", "v3")
        with self.assertRaises(ValueError):
            self.offer(review, "ag", replace(BRIEF, previous="finish"), contributors=(("claude", "claude"),))
        for actor, other in (("ag", "claude"), ("claude", "ag")):
            claim = ((other, ACTORS[other][1]),)
            self.assertEqual(self.offer(review, actor, contributors=claim)["state"], "waiting")
        all_authors = authors + (("claude", "claude"),)
        self.host.schedule(self.ui["claude"].peer, replace(BRIEF, previous="finish"), review,
                           [candidate("codex", review)], contributors=all_authors)
        self.complete("codex", review, "pass", all_authors, sender="claude")

    def test_session_generation_and_screen_switch(self):
        self.offer()
        old = self.ui["ag"]
        new = self.host.bind(Peer("ag", 2), candidate("ag", TASK).route, "gemini", 600)
        with self.assertRaises(ValueError):
            old.listen()
        self.assertEqual(new.listen(), [])
        self.offer(switch=Transfer(1, "revoked", "no-start", "rest"))
        self.ui["ag"] = new
        run = self.take("ag", self.job, 2)
        other = Session(self.reopen(), new.peer)
        for ui in (other, new):
            self.assertEqual(ui.view("one", 2)["run"], run)
            self.assertFalse(ui.start("one", 2, "tree1", "q1")["start"])
        self.assertEqual(other.report("one", 2, run, "done", "diff"), "submitted")
        self.host.revoke(new.peer)
        with self.assertRaises(ValueError):
            new.report("one", 2, run, "done", "diff")

    def check_start_boundary(self, boundary):
        ui = self.ui["ag"]
        self.offer()
        ui.ack(ui.listen()[0]["seq"])
        self.now = boundary
        args = ("one", 1, "tree1", "q1")
        with self.assertRaises(ValueError):
            ui.start(*args)
        self.now -= 1
        reopened = Session(self.reopen(), ui.peer)
        with self.assertRaises(ValueError):
            reopened.start(*args)
        return reopened, args

    def check_request_refusal(self, stage, at=600):
        self.offer(defer=True)
        ui = self.ui["ag"]
        args = ("one", 1, "tree1", "q1")
        if stage != "send":
            self.source.send("one", 1)
            seq = ui.listen()[0]["seq"]
            if stage == "start":
                ui.ack(seq)
        self.now = at
        with self.assertRaises(ValueError):
            if stage == "send":
                self.source.send("one", 1)
            elif stage == "ack":
                ui.ack(seq)
            else:
                ui.start(*args)
        self.now = 599
        host = self.reopen()
        worker = Session(host, ui.peer)
        if stage == "send":
            Session(host, self.source.peer).send("one", 1)
            seq = worker.listen()[0]["seq"]
        if stage != "start":
            worker.ack(seq)
        with self.assertRaises(ValueError):
            worker.start(*args)
        other = task_for("two", target="tree2")
        self.offer(other, "claude")
        self.take("claude", other)

    def test_request_refusal_send_610(self):
        self.check_request_refusal("send", 610)

    def test_request_refusal_ack_610(self):
        self.check_request_refusal("ack", 610)

    def test_request_refusal_start_610(self):
        self.check_request_refusal("start", 610)

    def test_request_refusal_send_1000000(self):
        self.check_request_refusal("send", 1000000)

    def test_request_refusal_ack_1000000(self):
        self.check_request_refusal("ack", 1000000)

    def test_request_refusal_start_1000000(self):
        self.check_request_refusal("start", 1000000)

    def check_retry_expiry(self, send, acknowledged):
        self.offer()
        worker = self.ui["ag"]
        seq = worker.listen()[0]["seq"]
        if acknowledged:
            worker.ack(seq)
        retry = (lambda: self.source.send("one", 1)) if send else (lambda: worker.ack(seq))
        self.now = 600
        self.assertEqual(retry(), "acknowledged" if acknowledged else "offered")
        with transaction(self.path) as db:
            self.assertFalse(db.execute("SELECT * FROM gui_start_checks").fetchall())
        self.now = 610
        with self.assertRaisesRegex(ValueError, "inactive connection"):
            retry()
        self.now = 599
        worker = Session(self.reopen(), worker.peer)
        worker.ack(seq)
        with self.assertRaisesRegex(ValueError, "not ready"):
            worker.start("one", 1, "tree1", "q1")

    def test_peer_expiry_is_not_a_transfer(self):
        self.offer()
        worker = self.ui["ag"]
        seq = worker.listen()[0]["seq"]
        worker.ack(seq)
        with transaction(self.path) as db:
            db.execute("UPDATE gui_peers SET expires=200")
        self.assertGreater(self.host.status("one")["expires"], 201)
        for at in (199, 200, 201):
            self.now = at
            for retry in (lambda: self.source.send("one", 1), lambda: worker.ack(seq)):
                if at < 200:
                    retry()
                else:
                    with self.assertRaisesRegex(ValueError, "inactive connection"):
                        retry()
        self.now = 150
        worker = Session(self.reopen(), worker.peer)
        first = worker.start("one", 1, "tree1", "q1")
        self.assertTrue(first["start"])
        again = worker.start("one", 1, "tree1", "q1")
        self.assertFalse(again["start"])
        self.assertEqual(first["run"], again["run"])

    def test_retry_expiry_send_offered(self):
        self.check_retry_expiry(True, False)

    def test_retry_expiry_send_acknowledged(self):
        self.check_retry_expiry(True, True)

    def test_retry_expiry_ack_acknowledged(self):
        self.check_retry_expiry(False, True)

    def test_pre_issue_refusal_is_not_an_expiry(self):
        self.offer(defer=True)
        self.now = 10
        with self.assertRaisesRegex(ValueError, "expired"):
            self.source.send("one", 1)
        self.now = 11
        self.source.send("one", 1)
        ui = self.ui["ag"]
        seq = ui.listen()[0]["seq"]
        self.now = 10
        with self.assertRaisesRegex(ValueError, "expired request"):
            ui.ack(seq)
        with transaction(self.path) as db:
            self.assertFalse(db.execute("SELECT * FROM gui_start_checks").fetchall())
        self.now = 11
        self.take("ag", self.job)

    def test_request_refusal_send(self):
        self.check_request_refusal("send")

    def test_request_refusal_ack(self):
        self.check_request_refusal("ack")

    def test_request_refusal_start(self):
        self.check_request_refusal("start")

    def test_start_after_request_clock_rollback(self):
        self.check_start_boundary(600)
        other = task_for("two", target="tree2")
        self.offer(other, "claude")
        self.take("claude", other)

    def test_start_after_reading_clock_rollback(self):
        w = replace(WEEK, source="ag")
        self.host.ledger.observe(w, Reading(10, 30, 60))
        ui, args = self.check_start_boundary(30)
        self.host.ledger.observe(w, Reading(29, 60, 60))
        first = ui.start(*args)
        self.assertTrue(first["start"])
        self.now = 61
        self.assertEqual(ui.start(*args)["run"], first["run"])

    def test_old_writer_cannot_start_after_rejected_observation(self):
        import sqlite3

        w = replace(WEEK, source="ag")
        self.host.ledger.observe(w, Reading(10, 30, 60))
        ui, args = self.check_start_boundary(30)
        # The old writer saves the job without rechecking the observed boundary.
        with self.assertRaisesRegex(sqlite3.IntegrityError, "start requires recheck"):
            with transaction(self.path) as db:
                db.execute("""UPDATE gui_jobs SET data=json_set(data,'$.phase','started',
                              '$.run','old','$.started',29) WHERE scope=? AND operation='one'""",
                           (self.host.scope,))
        self.host.ledger.observe(w, Reading(29, 60, 60))
        self.assertTrue(ui.start(*args)["start"])
        with transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM gui_start_checks").fetchone()[0], 0)

    def test_start_keeps_largest_rejected_time_and_checks_present(self):
        w = replace(WEEK, source="ag")
        self.host.ledger.observe(w, Reading(10, 30, 60))
        ui, args = self.check_start_boundary(30)
        for at in (50, 31):
            self.now = at
            with self.assertRaises(ValueError):
                ui.start(*args)
        self.host.ledger.observe(w, Reading(20, 45, 60))
        with self.assertRaises(ValueError):
            ui.start(*args)  # Valid at 31, expired at 50.
        self.host.ledger.observe(w, Reading(40, 60, 60))
        with self.assertRaises(ValueError):
            ui.start(*args)  # Fresh at 50, still in the future at 31.
        self.now = 40
        self.assertTrue(ui.start(*args)["start"])

    def test_start_guard_does_not_parse_damaged_json(self):
        import sqlite3

        self.check_start_boundary(600)
        update = "UPDATE gui_jobs SET data=? WHERE operation='one'"
        for data in ('{}', '{"phase":null}', '{"phase":1}', '{"phase":["started"]}', '{"phase":"STARTED"}',
                     '{"phase":"offered"}', '{"phase":"offered","phase":"started"}', '[]', "{phase:'started'}", '{'):
            with self.subTest(data=data):
                for started in ('{"phase":"started"}', '{"phase":"started","phase":"offered"}'):
                    with self.assertRaisesRegex(sqlite3.IntegrityError, "start requires recheck"):
                        with transaction(self.path) as db:
                            db.execute(update, (started,))
                with transaction(self.path) as db:
                    db.execute(update, (data,))
                    self.assertEqual(db.execute("SELECT data FROM gui_jobs WHERE operation='one'").fetchone()[0], data)

    def test_start_guard_ignores_checks_of_other_bookings(self):
        self.check_start_boundary(600)
        started = '{"phase":"started"}'
        for change in ("UPDATE gui_start_checks SET scope='other'",
                       "UPDATE gui_start_checks SET scope=(SELECT scope FROM gui_jobs), booking='other'",
                       "DELETE FROM gui_start_checks"):
            with self.subTest(change), transaction(self.path) as db:
                self.assertEqual(db.execute(change).rowcount, 1)
                db.execute("UPDATE gui_jobs SET data=? WHERE operation='one'", (started,))
                self.assertEqual(db.execute("SELECT data FROM gui_jobs WHERE operation='one'").fetchone()[0], started)

    def test_connection_expires_during_start_preparation(self):
        self.offer()
        ui = self.ui["ag"]
        ui.ack(ui.listen()[0]["seq"])
        with transaction(self.path) as db:
            db.execute("UPDATE gui_peers SET expires=600 WHERE actor='ag'")
        original = ui.host._process

        def advance(*args, **kwargs):
            self.now = 600
            return original(*args, **kwargs)

        args = ("one", 1, "tree1", "q1")
        self.now = 599
        with patch.object(ui.host, "_process", advance), self.assertRaisesRegex(ValueError, "inactive connection"):
            ui.start(*args)
        self.now = 599
        with self.assertRaisesRegex(ValueError, "not ready"):
            ui.start(*args)

    def test_connection_and_request_expire_together(self):
        with transaction(self.path) as db:
            db.execute("UPDATE gui_peers SET expires=600 WHERE actor='ag'")
        self.check_start_boundary(600)

    def test_start_boundary_before_acknowledgement(self):
        self.offer()
        ui = self.ui["ag"]
        seq = ui.listen()[0]["seq"]
        self.now = 600
        with self.assertRaises(ValueError):
            ui.start("one", 1, "tree1", "q1")
        self.now = 599
        ui.ack(seq)
        with self.assertRaises(ValueError):
            ui.start("one", 1, "tree1", "q1")

    def test_start_after_week_clock_rollback(self):
        with transaction(self.path) as db:
            db.execute("UPDATE gui_peers SET expires=800")
        self.host.ledger.observe(replace(WEEK, source="ag"), Reading(10, 700, 60))
        original = self.offer
        self.offer = lambda: original(brief=replace(BRIEF, deadline=750))
        self.check_start_boundary(700)

    def test_unauthorized_stale_and_expired(self):
        self.offer()
        ui = self.ui["ag"]
        msg = ui.listen()[0]
        with self.assertRaises(ValueError):
            self.ui["claude"].ack(msg["seq"])
        with self.assertRaises(ValueError):
            ui.start("one", 1, "tree1", "q1")
        ui.ack(msg["seq"])
        for gen, version, question in ((1, "old", "q1"), (1, "tree1", "old"), (True, "tree1", "q1")):
            with self.assertRaises(ValueError):
                ui.start("one", gen, version, question)
        self.current = False
        with self.assertRaises(ValueError):
            ui.start("one", 1, "tree1", "q1")
        self.current = True
        self.now = 600
        with self.assertRaises(ValueError):
            ui.start("one", 1, "tree1", "q1")

    def test_expired_request_cannot_wake_or_ack_over_other_work(self):
        self.offer(brief=replace(BRIEF, deadline=20))
        ui = self.ui["ag"]
        self.now = 19
        old, = ui.listen()
        self.offer(task_for("two", target="tree2"))
        for at in (20, 21):
            self.now = at
            self.assertEqual([m["operation"] for m in ui.listen(1)], ["two"])
            self.assertEqual([m["operation"] for m in ui.active()], ["two"])
            with self.assertRaisesRegex(ValueError, "expired"):
                ui.ack(old["seq"])
            self.assertEqual(self.host.status("one")["phase"], "offered")
            self.assertEqual(self.host.holds(), [dict(operation="one", generation=1, reason="expired-unsettled")])
        self.complete("ag", task_for("two", target="tree2"), "done")
        self.assertNotIn("run", self.host.status("one"))

    def cross_week(self):
        """Connections and the brief outlive WEEK, which ends at 700."""
        for actor, (_, family) in ACTORS.items():
            self.ui[actor] = self.host.bind(Peer(actor, 2), candidate(actor, TASK).route, family, 890)
        self.source = self.ui["codex"]
        self.host.ledger.observe(replace(WEEK, source="ag"), Reading(2, 700, 60))
        self.now = 690
        self.offer(brief=replace(BRIEF, deadline=780))
        ag = self.ui["ag"]
        ag.ack(ag.listen()[0]["seq"])
        return ag, replace(WEEK, source="ag", start=700, end=1400)

    def test_running_job_in_an_older_ledger_is_held_before_the_supervisor_opens(self):
        ag, following = self.cross_week()
        run = ag.start("one", 1, "tree1", "q1")["run"]
        with transaction(self.path) as db:
            db.execute("DROP TABLE quota_runs")
        ledger = Ledger(self.path)  # First use by the new release, without a Supervisor.
        ledger.configure(following, Policy(protect=True))
        ledger.observe(following, Reading(705, 1300, 4))
        self.assertEqual(ledger.balance(following, 705).available, 1)
        two = task_for("two", target="tree2")
        item = option(following, name="ag-model", provider="gemini", task=two)
        self.assertEqual(place(ledger, two, [item], 705, reserve=True)["state"], "waiting")
        self.now = 706
        self.host = self.reopen()
        self.assertEqual(self.host.ledger.balance(following, 706).available, 1)
        ag.report("one", 1, run, "done", "proof")
        self.host.confirm("one", 1, target="tree1", run=run, evidence="proof", decision="done",
                          actuals={replace(WEEK, source="ag"): 1}, observed=("ag", "gemini"))
        booking = self.host.status("one")["booking"]
        with self.assertRaises(ValueError):
            ledger.close_run(booking, 689, "log", 707)  # before the recorded start
        ledger.close_run(booking, 699, "log", 707)
        self.assertEqual(ledger.balance(following, 707).available, 4)
        self.assertEqual(place(ledger, two, [item], 707, reserve=True)["state"], "reserved")

    def test_clock_fault_at_receipt_is_held_until_the_host_confirms_the_end(self):
        ag, following = self.cross_week()
        self.now = 695  # booked at 690
        run = ag.start("one", 1, "tree1", "q1")["run"]
        ag.report("one", 1, run, "done", "proof")
        final = dict(target="tree1", run=run, evidence="proof", decision="done",
                     actuals={replace(WEEK, source="ag"): 2}, observed=("ag", "gemini"))
        self.now = 692
        self.assertEqual(self.host.confirm("one", 1, **final), "confirmed")
        self.assertEqual(self.host.confirm("one", 1, **final), "confirmed")
        booking, ledger = self.host.status("one")["booking"], self.host.ledger
        ledger.configure(following, Policy(cap=10))
        self.now = 705
        self.assertEqual(ledger.balance(following, 705).unattributed, 2)
        # The old GUI could settle without creating quota_runs, even alongside a newer host.
        with transaction(self.path) as db:
            db.execute("DELETE FROM quota_runs WHERE op=?", (booking,))
            db.execute("UPDATE portions SET reflected=693 WHERE op=?", (booking,))  # before actual start
        reopened = Ledger(self.path)
        self.assertEqual(reopened.balance(replace(WEEK, source="ag"), 699).unreflected, 2)
        balance = reopened.balance(following, 705)
        self.assertEqual((balance.local_left, balance.unreflected, balance.unattributed), (8, 2, 2))
        reopened.close_run(booking, 697, "log", 705)
        reopened.observe(replace(WEEK, source="ag"), Reading(698, 700, 28), reflected=(booking,))
        self.assertEqual(reopened.balance(replace(WEEK, source="ag"), 699).unreflected, 0)
        self.assertEqual(self.host.confirm("one", 1, **final), "confirmed")
        self.assertEqual(ledger.balance(following, 705).local_left, 10)

    def test_unstarted_booking_of_the_old_week_cannot_start(self):
        ag, following = self.cross_week()
        self.host.ledger.configure(following, Policy(protect=True))
        self.now = 705
        self.host.ledger.observe(following, Reading(705, 1300, 60))
        with self.assertRaises(ValueError):
            ag.start("one", 1, "tree1", "q1")
        self.assertNotIn("run", self.host.status("one"))
        self.assertEqual(self.host.ledger.balance(following, 705).available, 60)

    def test_replay_after_commit_before_ack_preserves_one_charge_and_one_receipt(self):
        self.offer(brief=replace(BRIEF, deadline=20))
        run = self.take("ag", self.job)
        self.ui["ag"].report("one", 1, run, "done", "proof")
        self.host.schedule(self.ui["ag"].peer, replace(BRIEF, deadline=20),
                           task_for("two", target="tree2"),
                           [candidate("codex", task_for("two", target="tree2"))])
        self.now = 20
        args = dict(target="tree1", run=run, evidence="proof", actuals={replace(WEEK, source="ag"): 2},
                    decision="done", observed=("ag", "gemini"))
        self.assertEqual(self.host.confirm("one", 1, **args), "confirmed")
        host = self.reopen()
        source = Session(host, self.source.peer)
        self.now += 1
        self.assertEqual(host.confirm("one", 1, **args), "confirmed")
        self.assertEqual([m["kind"] for m in source.listen()], ["result", "decision"])
        for _ in range(2):
            self.assertEqual(source.receive("one", 1, run, "proof"), "done")
        self.assertEqual([m["kind"] for m in self.ui["ag"].listen()], ["received"])
        with transaction(self.path) as db:
            self.assertEqual([tuple(r) for r in db.execute(
                "SELECT actual,settled FROM portions WHERE actual IS NOT NULL")], [(2, 20)])

    def test_unstarted_expiry_needs_host_proof_and_never_releases_a_running_job(self):
        self.offer(brief=replace(BRIEF, deadline=20))
        ui = self.ui["ag"]
        ui.ack(ui.listen()[0]["seq"])
        other = task_for("other", target="tree2")
        self.offer(other, brief=replace(BRIEF, deadline=20))
        self.take("ag", other)
        with self.assertRaises(ValueError):
            self.host.expire("one", 1, unused_proof="no-run")
        self.now = 20
        for op, proof in (("other", "no-run"), ("one", "")):
            with self.assertRaises(ValueError):
                self.host.expire(op, 1, unused_proof=proof)
        self.current = False
        with self.assertRaises(ValueError):
            self.host.expire("one", 1, unused_proof="no-run")
        self.current = True
        for host in (self.host, self.reopen()):
            self.assertEqual(host.expire("one", 1, unused_proof="no-run"), "expired")
            self.now += 1
        with self.assertRaises(ValueError):
            self.host.expire("one", 1, unused_proof="different")
        self.assertEqual(ui.active(), [dict(operation="other", generation=1, phase="started")])
        with transaction(self.path) as db:
            self.assertEqual([tuple(r) for r in db.execute(
                "SELECT actual,settled FROM portions WHERE actual IS NOT NULL")], [(0, 20)])
        self.assertEqual(self.offer(task_for("replacement"))["state"], "reserved")

    def test_inactive_session_and_unexpected_verifier_errors_are_not_empty_mail(self):
        self.offer()
        def broken(job):
            raise ValueError("decoder bug")
        session = Session(Supervisor(self.host.ledger, *self.host.ids, verify=broken,
                                     clock=lambda: self.now), self.ui["ag"].peer)
        for read in (session.listen, session.active):
            with self.assertRaisesRegex(ValueError, "decoder bug"):
                read()
            ticks = iter([11, 610])
            revoked = Session(Supervisor(self.host.ledger, *self.host.ids, verify=lambda job: True,
                                         clock=lambda: next(ticks, 610)), session.peer)
            with self.assertRaisesRegex(ValueError, "inactive connection"):
                getattr(revoked, read.__name__)()

    def stopped_with_child(self, deadline, *, read):
        self.host.record_stop("one", 1, **self.partial())
        old, = self.source.listen()
        if read:
            self.source.ack(old["seq"])
        tail = task_for("next", target="partial-v2")
        brief = replace(BRIEF, previous="one", remaining="untouched", deadline=deadline)
        self.assertEqual(self.offer(tail, "claude", brief)["state"], "reserved")
        return old, tail, brief

    def test_both_expired_need_new_authority_without_unblocking_the_subject(self):
        _, child, brief = self.stopped_with_child(600, read=True)
        self.now = 600
        self.host = self.reopen()
        self.host.expire("next", 1, unused_proof="unused-next")
        new = replace(child, operation="renew")
        with self.assertRaisesRegex(ValueError, "expired request"):
            self.offer(new, "claude", brief)
        with self.assertRaises(ValueError):
            self.offer(new, "claude", replace(brief, deadline=900))
        alias = replace(brief, deadline=900, previous=None)
        self.assertEqual(self.offer(new, "claude", alias)["reason"], "same-subject")
        self.assertEqual(self.host.holds(), [dict(operation="one", generation=1, reason="renewal-required")])
        watch = Session(self.reopen(), self.source.peer)
        self.assertEqual([m["kind"] for m in watch.listen()], ["renewal-required"])
        self.assertEqual(watch.view("one", 1)["resume"], "renewal-required")

    def test_read_handoff_wakes_again_once_after_successor_expires(self):
        old, _, _ = self.stopped_with_child(20, read=True)
        self.now = 20
        for _ in range(2):
            self.reopen().expire("next", 1, unused_proof="unused-next")
        watch = Session(self.reopen(), self.source.peer)
        self.assertEqual(self.host.holds()[0]["reason"], "handoff")
        self.assertEqual([m["kind"] for m in watch.listen()], ["handoff"])
        fresh, = watch.listen()
        self.assertGreater(fresh["seq"], old["seq"])
        with self.assertRaises(ValueError):
            watch.ack(old["seq"])
        watch.ack(fresh["seq"])
        self.reopen().expire("next", 1, unused_proof="unused-next")
        self.assertFalse(self.source.listen())

    def test_unread_handoff_suppressed_during_and_after_receipt(self):
        old, child, _ = self.stopped_with_child(20, read=False)
        during = self.source.listen()
        self.complete("claude", child, "done")
        watch = Session(self.reopen(), self.source.peer)
        self.assertFalse(watch.active())
        self.assertEqual((during, watch.listen()), ([], []))
        with self.assertRaises(ValueError):
            watch.ack(old["seq"])

    def renewal_case(self):
        _, child, brief = self.stopped_with_child(600, read=False)
        self.now = 600
        self.host.expire("next", 1, unused_proof="unused-next")
        task = replace(child, operation="renew")
        extended = replace(brief, deadline=900, evidence=("new-check",))
        expected = Renewal("codex", task, extended, 1, "signed-stop", ("next", 1, "unused-next"))
        return task, extended, expected

    def test_renewal_requires_verified_new_authority_bound_to_last_expiry(self):
        task, brief, expected = self.renewal_case()
        with self.assertRaisesRegex(ValueError, "renewal-required"):
            self.offer(task, "claude", brief, renewal="grant")
        self.host = self.reopen(verify_renewal=lambda token, context: (token, context) == ("grant", expected))
        for t, b, approval in (
                (task, brief, "untrusted"), (task, replace(brief, remaining="everything"), "grant"),
                (task, replace(brief, scope="more"), "grant"), (task, replace(brief, question="q2"), "grant"),
                (task, replace(brief, deadline=901), "grant"), (replace(task, operation="other"), brief, "grant"),
                (replace(task, target="v3"), brief, "grant"), (task, replace(brief, previous=None), "grant")):
            with self.assertRaises(ValueError):
                self.offer(t, "claude", b, renewal=approval)
        self.assertEqual(self.host.schedule(self.source.peer, brief, task, [], renewal="grant")["state"], "waiting")
        self.assertEqual(self.source.active(), [dict(operation="one", generation=1, phase="stopped",
                                                    resume="renewal-required")])
        self.assertEqual(self.offer(task, "claude", brief, renewal="grant")["state"], "reserved")
        status = self.host.status("renew")
        self.assertEqual(status["brief"]["remaining"], "untouched")
        self.assertEqual(status["brief"]["evidence"], ["base", "signed-stop", "unused-next", "new-check", "grant"])
        self.assertEqual(status["writers"], [["ag", "gemini"], ["child", "other"]])
        self.assertEqual(self.host.status("one")["brief"]["deadline"], 600)
        self.assertEqual(self.host.status("next")["windows"][0]["actual"], 0)
        self.assertFalse(self.source.listen())
        with self.assertRaises(ValueError):
            self.offer(task, "ag", brief, switch=Transfer(1, "limit", "unused", "everything"))
        self.assertEqual(self.offer(task, "ag", brief,
                                    switch=Transfer(1, "limit", "unused", "untouched"))["generation"], 2)
        self.assertEqual(self.host.status("renew")["renewal"], "grant")
        self.complete("ag", task, "done", generation=2)
        self.assertFalse(self.source.active() or self.host.holds())

    def test_two_different_reapprovals_cannot_claim_the_same_stopped_work(self):
        task, brief, expected = self.renewal_case()
        other = replace(task, operation="alternative")
        grants = {"first": expected, "second": replace(expected, task=other)}

        def compete(item):
            token, context = item
            host = self.reopen(verify_renewal=lambda a, b: grants.get(a) == b)
            try:
                outcome = host.schedule(self.source.peer, brief, context.task,
                                        [candidate("claude", context.task)], renewal=token)
                return outcome["state"]
            except ValueError as exc:
                return str(exc)

        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(compete, grants.items()))
        self.assertCountEqual(outcomes, ["reserved", "stale or assigned checkpoint"])
        accepted = list(grants)[outcomes.index("reserved")]
        winner = grants[accepted].task
        self.assertEqual(self.reopen().status("one")["successor"], winner.operation)
        self.assertEqual(self.reopen().status(winner.operation)["renewal"], accepted)
        self.assertEqual([m["operation"] for m in self.ui["claude"].listen()], [winner.operation])
        self.complete("claude", winner, "done")
        with transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*),sum(actual) FROM portions").fetchone()[:], (3, 3))
            self.assertEqual(db.execute("SELECT count(*) FROM gui_renewals").fetchone()[0], 1)

    def test_concurrent_renewal_replay_late_messages_and_single_settlement(self):
        task, brief, expected = self.renewal_case()
        def attempt(_):
            host = self.reopen(verify_renewal=lambda token, context: context == expected)
            return host.schedule(self.source.peer, brief, task, [candidate("claude", task)], renewal="grant")
        with ThreadPoolExecutor(4) as pool:
            self.assertCountEqual([r["state"] for r in pool.map(attempt, range(4))],
                                  ["reserved"] + ["existing"] * 3)
        old = self.ui["claude"]
        with self.assertRaises(ValueError):
            old.start("next", 1, "partial-v2", "q1")
        with self.assertRaises(ValueError):
            self.ui["ag"].report("one", 1, self.host.status("one")["run"], "done", "late")
        self.assertEqual(self.reopen().expire("next", 1, unused_proof="unused-next"), "expired")
        self.assertEqual(self.host.status("one")["successor"], "renew")
        with self.assertRaises(ValueError):
            self.offer(task, "claude", brief, renewal="different")
        self.complete("claude", task, "done")
        self.assertEqual(attempt(0)["phase"], "received")
        self.assertEqual(self.host.status("one")["stop"]["checkpoint"], "partial-v2")
        self.assertFalse(self.source.listen())
        with transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*),sum(actual) FROM portions").fetchone()[:], (3, 3))
            self.assertEqual(db.execute("SELECT count(*) FROM gui_renewals").fetchone()[0], 1)

    def test_second_expiry_cannot_consume_the_old_grant_even_if_lookup_replays(self):
        task, brief, _ = self.renewal_case()
        self.host = self.reopen(verify_renewal=lambda token, context: True)
        limited = replace(candidate("claude", task), approved_until=601)
        self.host.schedule(self.source.peer, brief, task, [limited], renewal="grant")
        self.now = 601
        self.host.expire("renew", 1, unused_proof="second")
        fresh = replace(task, operation="renew2")
        with self.assertRaisesRegex(ValueError, "used renewal"):
            self.offer(fresh, "claude", brief, renewal="grant")
        self.assertEqual(self.offer(fresh, "claude", brief, renewal="next-grant")["state"], "reserved")
        self.assertEqual(self.host.status("renew2")["brief"]["evidence"],
                         ["base", "signed-stop", "unused-next", "new-check", "grant", "second", "next-grant"])
        self.complete("claude", fresh, "done")
        with transaction(self.path) as db:
            self.assertEqual(db.execute("SELECT count(*),sum(actual) FROM portions").fetchone()[:], (4, 3))

    def test_saved_parent_ages_after_ack_without_a_successor(self):
        self.host.record_stop("one", 1, **self.partial())
        old, = self.source.listen()
        self.source.ack(old["seq"])
        self.now = 600
        with self.assertRaises(ValueError):
            self.source.ack(old["seq"])
        new, = Session(self.reopen(), self.source.peer).listen()
        self.assertEqual(new["kind"], "renewal-required")
        self.assertGreater(new["seq"], old["seq"])
        self.source.ack(new["seq"])
        self.assertFalse(self.source.listen())
        self.assertEqual(self.host.holds()[0]["reason"], "renewal-required")

    def test_existing_listener_wakes_as_acknowledged_parent_ages_without_new_write(self):
        self.host.record_stop("one", 1, **self.partial())
        old, = self.source.listen()
        self.source.ack(old["seq"])
        monitor = Session(self.reopen(), self.source.peer)
        entered = Event()
        pending = monitor._pending

        def observed(db):
            batch = pending(db)
            entered.set()
            return batch

        with patch.object(monitor, "_pending", observed), ThreadPoolExecutor(1) as pool:
            waiting = pool.submit(monitor.listen, 3)
            self.assertTrue(entered.wait(2))
            self.now = BRIEF.deadline
            fresh, = waiting.result(timeout=5)
        self.assertEqual((fresh["operation"], fresh["kind"]), ("one", "renewal-required"))
        self.assertGreater(fresh["seq"], old["seq"])
        monitor.ack(fresh["seq"])
        self.assertFalse(self.source.listen())
        # Continue unrelated work even though the first subject still needs approval.
        other = task_for("separate", target="unrelated")
        self.offer(other, "claude", replace(BRIEF, request="new", remaining="other", deadline=609))
        self.complete("claude", other, "done")
        self.assertEqual([row["reason"] for row in self.host.holds()], ["renewal-required"])

    def test_expired_successor_restores_parent_and_lineage(self):
        self.host.record_stop("one", 1, **self.partial())
        tail = task_for("next", target="partial-v2")
        brief = replace(BRIEF, previous="one", remaining="untouched")
        self.offer(tail, "claude", replace(brief, deadline=20))
        self.now = 20
        self.assertEqual(self.host.expire("next", 1, unused_proof="never-started"), "expired")
        self.assertIsNone(self.source.view("one", 1)["successor"])
        fresh = replace(tail, operation="renew")
        self.assertEqual(self.offer(fresh, "claude", replace(brief, previous=None))["reason"], "same-subject")
        self.assertEqual(self.offer(fresh, "claude", brief)["state"], "reserved")
        self.assertEqual(self.source.view("one", 1)["successor"], "renew")
        self.assertEqual(sorted(self.host.status("renew")["writers"]), [["ag", "gemini"], ["child", "other"]])

    def test_late_expiry_cannot_detach_new_owner_or_release_its_reservation(self):
        self.host.record_stop("one", 1, **self.partial())
        tail = task_for("next", target="partial-v2")
        brief = replace(BRIEF, previous="one", remaining="untouched")
        old = replace(candidate("claude", tail), approved_until=20)
        self.host.schedule(self.source.peer, brief, tail, [old])
        self.now = 20
        self.offer(tail, "ag", brief, switch=Transfer(1, "revoked", "unused", "untouched"))
        with self.assertRaisesRegex(ValueError, "superseded assignment"):
            self.reopen().expire("next", 1, unused_proof="late")
        self.assertEqual(self.source.view("one", 1)["successor"], "next")
        self.assertIsNone(self.host.status("next")["windows"][0]["actual"])
        collision = replace(tail, operation="other")
        self.assertEqual(self.offer(collision, "claude", replace(brief, previous=None))["reason"], "same-subject")
        self.complete("ag", tail, "done", generation=2)

    def test_transfer_during_wait_rejects_old_generation_but_keeps_other_work(self):
        # The first poll is empty, then the host changes owner before the next poll.
        self.offer()
        old, new = self.ui["ag"], self.ui["claude"]
        old.ack(old.listen()[0]["seq"])
        marker, resume = Event(), Event()
        def pause(_):
            marker.set()
            self.assertTrue(resume.wait(5))
        with patch("gui_mail.time", monotonic=time.monotonic, sleep=pause), ThreadPoolExecutor(1) as pool:
            pending = pool.submit(old.listen, 5)
            try:
                self.assertTrue(marker.wait(5))
                self.offer(actor="claude", switch=Transfer(1, "limit", "no-start", "rest"))
                self.offer(task_for("unrelated", target="tree2"))
            finally:
                resume.set()
            self.assertEqual([m["operation"] for m in pending.result()], ["unrelated"])
        with self.assertRaisesRegex(ValueError, "superseded assignment"):
            old.view("one", 1)
        self.assertEqual([(m["operation"], m["generation"]) for m in new.listen()], [("one", 2)])
        self.complete("claude", self.job, "done", generation=2)
        self.assertEqual(new.active(), [])

    def test_streak_is_by_subject_not_redelivery(self):
        self.offer()
        hit = self.host.record_attempt
        self.assertEqual(hit("one", 1, "a", "timeout"), "recorded")
        self.assertEqual(hit("one", 1, "a", "timeout"), "existing")
        self.assertEqual(hit("one", 1, "b", "timeout"), "diagnose")
        self.assertEqual(hit("one", 1, "c", None), "recorded")
        self.assertEqual(hit("one", 1, "d", "timeout"), "recorded")
        self.offer(task_for("second", target="tree2"))
        self.assertEqual(hit("second", 1, "e", "timeout"), "recorded")

    def test_change_rejected_corrected_and_received_on_new_version(self):
        authors = (("claude", "claude"),)
        prior, ancestry = None, ()
        for index, verdict in enumerate(("fail", "pass"), 1):
            t = task_for("work"+str(index), "implementation", "base"+str(index))
            review = task_for("check"+str(index), "review", "diff"+str(index))
            estimate = replace(review, target=t.target)
            plan = ReviewPlan(estimate, (candidate("ag", estimate),), {}, ancestry)
            choices = [candidate("ag", t, elapsed=1), candidate("claude", t)]
            result = self.host.schedule(self.source.peer, replace(BRIEF, previous=prior),
                                        t, choices, review_plan=plan)
            self.assertEqual(result["actor"], "claude")
            self.complete("claude", t, "done")
            brief = replace(BRIEF, previous=t.operation, evidence=("tests"+str(index),))
            with self.assertRaises(ValueError):
                self.offer(review, brief=brief, contributors=(("wrong", "gpt"),))
            self.assertEqual(self.offer(review, brief=brief, contributors=authors)["actor"], "ag")
            self.complete("ag", review, verdict, authors)
            prior, ancestry = review.operation, authors
        self.assertEqual(self.host.status("check1")["decision"], "fail")
        self.assertEqual(self.host.status("check2")["decision"], "pass")

    def test_unknown_work_lineage_holds_only_that_review(self):
        self.offer()
        self.take("ag", self.job)
        review = task_for("check", "review")
        blocked = self.offer(review, "claude", contributors=(("codex", "gpt"),))
        self.assertEqual(blocked, {"state": "waiting", "reason": "unconfirmed-authors"})
        self.assertEqual(self.offer(task_for("other", target="other"), "claude")["state"], "reserved")
        # Without a declaration or a recorded handoff there is nothing to prove independence from.
        external = self.offer(task_for("external", "review", "v3"), "claude", replace(BRIEF, request="external"),
                              contributors=())
        self.assertEqual(external["reason"], "unconfirmed-authors")

    def test_all_recorded_paths(self):
        # Forward propagation over a fixed number of rounds is the oracle. The relay
        # instead follows producer links backwards from the requested result.
        import json
        import sqlite3
        from itertools import product
        from gui_relay import _recorded_authors

        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE gui_jobs(scope, data)")
        versions = ("base", "v0", "v1", "v2")
        count = held = 0
        # All five partitions of three jobs up to renaming. Review under every
        # represented request and one unrelated request, with and without a known head.
        partitions = ("000", "001", "010", "011", "012")
        fields = ("checkpoint", "output_head")
        for requests, inputs, outputs, kinds, fault in product(partitions,
                product(versions, repeat=3), (("v0", "v1", "v2"), ("v0", "v1", "v1")),
                product((*fields, "both"), fields, fields),
                ("ok", "started", "submitted", "legacy")):
            jobs, expected = [], []
            for i, (source, output, kind) in enumerate(zip(inputs, outputs, kinds)):
                author = (f"actor{i}", f"family{i}")
                helper = (f"child{i}", f"child-family{i}")
                expected.append({author, helper})
                job = dict(purpose="work", started=1, actor=author[0], family=author[1], writers=[],
                           brief=dict(request=requests[i]), target=source)
                if kind == "both":
                    job.update(phase="stopped", stop=dict(checkpoint=source, contributors=[helper]),
                               output_head=output)
                elif kind == "checkpoint":
                    job.update(phase="stopped", stop=dict(checkpoint=output, contributors=[helper]))
                else:
                    job.update(phase="received", output_head=output, declared=[helper])
                jobs.append(job)
            if fault != "ok":
                expected[0].add(None)
                if fault == "legacy":
                    jobs[0].pop("declared", None)
                    if "stop" in jobs[0]:
                        del jobs[0]["stop"]["contributors"]
                else:
                    jobs[0]["phase"] = fault
            for _ in jobs:
                for i, output in enumerate(outputs):
                    for j, source in enumerate(inputs):
                        # A version receives authors only from a change, never from a read of itself.
                        if (output == source and inputs[i] != source) or requests[i] == requests[j]:
                            expected[j].update(expected[i])
            db.execute("DELETE FROM gui_jobs")
            db.executemany("INSERT INTO gui_jobs VALUES ('local', ?)", [(json.dumps(job),) for job in jobs])
            for request, target in product(sorted(set(requests) | {"external"}), (outputs[-1], "new")):
                want = set()
                for i in range(3):
                    if request == requests[i] or target in (outputs[i], inputs[i]):
                        want.update(expected[i])
                actual = _recorded_authors(db, "local", request, target)
                self.assertEqual(actual, None if None in want else want, (requests, inputs, outputs, kinds, fault, request, target))
                count += 1
                held += None in want
        self.assertEqual(count, 184320)
        self.assertEqual(held, 85032)

    def test_withdrawn_decision_preserves_both_child_declarations(self):
        # A superseded result can have different helpers at confirmation and stop.
        from gui_relay import _load, _save
        self.host.record_stop("one", 1, **self.partial())
        with transaction(self.path) as db:
            job = _load(db, self.host.scope, "one")
            job.update(withdrawn={"report": "done", "decision": "done"}, declared=[["earlier", "claude"]])
            _save(db, self.host.scope, job)
        review = task_for("judge", "review", "partial-v2")
        brief = replace(BRIEF, request="new")
        claim = (("ag", "gemini"),)
        self.assertEqual(self.offer(review, "claude", brief, contributors=claim)["state"], "waiting")
        with transaction(self.path) as db:
            del job["declared"]
            _save(db, self.host.scope, job)
        self.assertEqual(self.offer(review, "claude", brief, contributors=claim),
                         {"state": "waiting", "reason": "unconfirmed-authors"})
        with transaction(self.path) as db:
            job["withdrawn"] = []
            _save(db, self.host.scope, job)
        self.assertEqual(self.offer(review, "claude", brief, contributors=claim),
                         {"state": "waiting", "reason": "unconfirmed-authors"})

    def test_late_work_blocks_send_ack_and_receipt(self):
        authors = (("claude", "claude"),)
        for op in ("deferred", "offered", "approved"):
            self.offer(task_for(op, "review"), brief=replace(BRIEF, remaining=op),
                       contributors=authors, defer=op == "deferred")
        run = self.take("ag", task_for("approved", "review"))
        self.ui["ag"].report("approved", 1, run, "pass", "proof")
        self.host.confirm("approved", 1, run=run, target="tree1", evidence="proof", blind=True,
                          observed=("ag", "gemini"), decision="pass", contributors=authors,
                          actuals={replace(WEEK, source="ag"): 1})
        notice, = [n for n in self.ui["ag"].listen() if n["operation"] == "offered"]
        self.offer()
        self.complete("ag", self.job, "done")
        with self.assertRaisesRegex(ValueError, "reviewer not independent"):
            self.source.receive("approved", 1, run, "proof")
        with self.assertRaisesRegex(ValueError, "reviewer not independent"):
            self.source.send("deferred", 1)
        with self.assertRaisesRegex(ValueError, "reviewer not independent"):
            self.ui["ag"].ack(notice["seq"])
        for op, phase in (("deferred", "prepared"), ("offered", "offered"), ("approved", "confirmed")):
            self.assertEqual(self.host.status(op)["phase"], phase)

    def test_review_rechecks_writers_before_start(self):
        review = task_for("check", "review")
        self.offer(review, contributors=(("claude", "claude"),))
        self.offer()
        self.complete("ag", self.job, "done")
        with self.assertRaisesRegex(ValueError, "reviewer not independent"):
            self.take("ag", review)

    def test_alias_and_intervening_child_cannot_approve(self):
        review = task_for("check", "review")
        authors = (("claude", "claude"),)
        self.ui["ag"] = self.host.bind(Peer("ag", 2), candidate("ag", TASK).route, "Claude", 610)
        self.assertEqual(self.offer(review, contributors=authors)["state"], "waiting")
        self.ui["ag"] = self.host.bind(Peer("ag", 3), candidate("ag", TASK).route, "gemini", 610)
        self.offer(review, contributors=authors)
        run = self.take("ag", review)
        self.ui["ag"].report("check", 1, run, "pass", "reviewed")
        valid = dict(target=review.target, run=run, evidence="reviewed",
                     actuals={replace(WEEK, source="ag"): 2}, decision="pass",
                     observed=("ag", "gemini"), contributors=authors, blind=True)
        for changed in (dict(contributors=authors+(("child", "GEMINI"),)), dict(blind=False),
                        dict(target="old"), dict(run="old"), dict(observed=("ag", "claude")),
                        dict(contributors=None), dict(generation=None)):
            with self.assertRaises(ValueError):
                self.host.confirm("check", **(dict(valid, generation=1) | changed))
        self.assertEqual(self.host.status("check")["phase"], "submitted")
        self.assertIsNone(self.host.status("check")["windows"][0]["actual"])

    def test_handoff_cannot_drop_authors_or_duplicate_remaining_work(self):
        task = task_for("check", "review")
        authors = (("claude", "claude"),)
        self.offer(task, contributors=authors)
        move = Transfer(1, "limit", "proof", "next")
        with self.assertRaises(ValueError):
            self.offer(task, "claude", contributors=(("codex", "gpt"),), switch=move)
        self.assertEqual(self.host.status("check")["generation"], 1)
        self.offer()
        self.offer(actor="claude", switch=move)
        for remaining in ("next", BRIEF.remaining):
            duplicate = self.offer(task_for("alias"), brief=replace(BRIEF, remaining=remaining))
            self.assertEqual(duplicate["reason"], "same-subject")

    def test_switch_to_existing_work_does_not_release_and_stages_are_distinct(self):
        self.offer()
        self.offer(task_for("second"), "claude", replace(BRIEF, remaining="other"))
        move = Transfer(1, "limit", "proof", "other")
        self.assertEqual(self.offer(actor="claude", switch=move)["reason"], "same-subject")
        self.assertIsNone(self.host.status("one")["windows"][0]["actual"])
        self.offer(task_for("testing", "test"))
        for op in ("one", "testing"):
            self.assertEqual(self.host.record_attempt(op, 1, "try", "timeout"), "recorded")

    def test_lost_ack_and_duplicate_claim_after_reopening(self):
        self.offer()
        ui = self.ui["ag"]
        ui.ack(ui.listen()[0]["seq"])
        recovered = Session(self.reopen(), ui.peer)
        self.assertFalse(recovered.listen())
        self.assertEqual(recovered.active(), [dict(operation="one", generation=1, phase="acknowledged")])
        started = recovered.start("one", 1, "tree1", "q1")
        self.assertTrue(started["start"])
        self.assertEqual(ui.active()[0]["phase"], "started")

    def test_inaccessible_evidence_cannot_starve_later_work(self):
        self.offer()
        self.offer(task_for("two", target="tree2"))
        def verify(job):
            if job["operation"] == "one":
                raise FileNotFoundError()
            return True
        session = Session(Supervisor(self.host.ledger, *self.host.ids, verify=verify,
                                     clock=lambda: self.now), Peer("ag", 1))
        self.assertEqual([x["operation"] for x in session.listen()], ["two"])
        self.assertEqual([x["operation"] for x in session.active()], ["two"])
        self.assertEqual(session.host.holds(), [dict(operation="one", generation=1, reason="unverified")])
        self.host.revoke(session.peer)
        self.assertEqual([x["reason"] for x in session.host.holds()], ["unverified", "disconnected"])
        with self.assertRaises(ValueError):
            session.view("one", 1)

    def test_progress_only_does_not_wake_a_waiting_peer(self):
        self.offer()
        run = self.take("ag", self.job)
        ui = self.ui["ag"]
        ui.report("one", 1, run, "progress", "written")
        self.assertEqual(self.source.listen(1), [])
        self.assertEqual(self.source.listen()[0]["item"], "written")
        ui.report("one", 1, run, "done", "done")
        self.assertEqual([r["kind"] for r in self.source.listen(1)], ["progress", "result"])

    def test_recover_running_session_never_reissues_work(self):
        self.offer()
        run = self.take("ag", self.job)
        old = self.ui["ag"]
        self.host.revoke(old.peer)
        new = self.host.bind(Peer("ag", 2), candidate("ag", TASK).route, "gemini", 610)
        self.assertFalse(new.active())
        with self.assertRaises(ValueError):
            self.host.reconnect(new.peer, "one", 1, "unrelated", evidence="observer")
        self.assertEqual(self.host.reconnect(new.peer, "one", 1, run, evidence="observer"), "started")
        self.assertEqual(new.active()[0]["phase"], "started")
        self.assertFalse(new.start("one", 1, "tree1", "q1")["start"])
        with self.assertRaises(ValueError):
            old.report("one", 1, run, "done", "obsolete")
        self.assertEqual(new.report("one", 1, run, "done", "observed"), "submitted")
        self.assertEqual(self.host.status("one")["resumed"], [[1, 2, "observer"]])

    def test_scoped_stdio_binding_disappears_changes_and_recovers(self):
        import json
        from gui_stdio import attach, binding
        self.offer()
        self.offer(task_for("two", target="tree2"))
        config = binding(self.ui["ag"], [("one", 1)])
        path = self.path.with_suffix(".json")
        path.write_text(json.dumps(config), encoding="ascii")
        bound = attach(path)
        bound.host.clock = self.host.clock
        notice, = bound.listen()
        self.assertEqual(notice["operation"], "one")
        with self.assertRaises(ValueError):
            bound.view("two", 1)
        for invalid in ("{", "[]", json.dumps(dict(config, actor="claude")), json.dumps(
                dict(config, grants={"one": dict(config["grants"]["one"], generation=True)}))):
            path.write_text(invalid, encoding="ascii")
            self.assertFalse(bound.listen())
            with self.assertRaises(ValueError):
                bound.ack(notice["seq"])
        path.unlink()
        self.assertFalse(bound.active())
        path.write_text(json.dumps(config), encoding="ascii")
        self.assertEqual(bound.listen(), [notice])
        bound.ack(notice["seq"])
        self.host.revoke(self.ui["ag"].peer)
        with self.assertRaises(ValueError):
            bound.start("one", 1, "tree1", "q1")

    def test_no_disclosure_to_another_project_and_no_implicit_cli(self):
        self.offer()
        other = Supervisor(self.host.ledger, TASK.tenant, TASK.contract, "different",
                           verify=lambda j: True, clock=lambda: self.now)
        outsider = other.bind(Peer("ag", 1), candidate("ag", TASK).route, "gemini", 610)
        self.assertFalse(outsider.listen() or outsider.active())
        with self.assertRaises(ValueError):
            outsider.view("one", 1)
        self.host.revoke(self.ui["ag"].peer)
        self.assertEqual(self.offer()["state"], "existing")
        self.assertNotIn("run", self.host.status("one"))
        self.assertEqual(self.offer(task_for("other", target="tree2"))["state"], "waiting")

    def test_duplicate_progress_ack_never_consumes_other_message(self):
        self.offer()
        run = self.take("ag", self.job)
        worker = self.ui["ag"]
        worker.report("one", 1, run, "progress", "p1")
        original = self.source.listen()[0]["seq"]
        worker.report("one", 1, run, "progress", "p2")
        self.assertGreater(self.source.listen()[0]["seq"], original)
        with self.assertRaises(ValueError):
            self.source.ack(original)
        self.assertEqual([m["item"] for m in self.source.listen()], ["p2"])

    def test_cli_needs_separate_permission_and_unstarted_handoff(self):
        from gui_relay import Auxiliary
        self.ui["claude"] = self.host.bind(Peer("claude", 2), candidate("claude", TASK).route,
                                            "claude", 610, channel="cli")
        self.assertEqual(self.offer(actor="claude")["state"], "waiting")
        self.offer()
        move = Transfer(1, "stopped", "unstarted", "rest")
        approval = Auxiliary("claude", "one", "tree1", BRIEF.scope, "local-check", "approval", 500)
        for denied in (None, replace(approval, actor="ag"), replace(approval, operation="two"),
                       replace(approval, expires=10), replace(approval, authority="other"),
                       replace(approval, reason="")):
            with self.assertRaises(ValueError):
                self.offer(actor="claude", switch=move, auxiliary=denied)
        self.assertEqual(self.host.status("one")["generation"], 1)
        self.offer(actor="claude", switch=move, auxiliary=approval)
        status = self.host.status("one")
        self.assertEqual((status["channel"], status["expires"]), ("cli", 500))
        self.assertEqual(status["auxiliary"]["approval"], "approval")
        self.complete("claude", self.job, "done", generation=2)
        self.assertEqual(self.host.status("one")["windows"][0]["actual"], 2)

    def test_unreceived_edits_and_wrong_execution_version_survive_interrupted_switch(self):
        from hashlib import sha256
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            version, edit = root / "version", root / "unsubmitted"
            version.write_bytes(b"pinned")
            edit.write_bytes(b"original")
            def observe():
                return (version.read_bytes(), sha256(edit.read_bytes()).digest())
            expected = observe()
            self.host = Supervisor(self.host.ledger, *self.host.ids, verify=lambda j: observe() == expected,
                                   clock=lambda: self.now)
            self.offer()
            move = Transfer(1, "limit", "unstarted", "rest")
            edit.write_bytes(b"new and unreceived")
            for runtime in (b"unexpected", b"pinned"):
                version.write_bytes(runtime)
                with self.assertRaises(ValueError):
                    self.offer(actor="claude", switch=move)
                self.assertEqual(self.host.status("one")["generation"], 1)
                self.assertEqual(edit.read_bytes(), b"new and unreceived")
            expected = observe()  # Supervisor verified and preserved the new checkpoint.
            self.assertEqual(self.offer(actor="claude", switch=move)["generation"], 2)
            self.assertEqual(observe(), expected)

    def test_incomplete_feed_orphan_mismatch_and_merge_without_review(self):
        task = task_for("review", "review")
        authors = (("claude", "claude"),)
        self.offer(task, contributors=authors)
        run = self.take("ag", task)
        self.ui["ag"].report("review", 1, run, "pass", "proof")
        facts = dict(target=task.target, run=run, evidence="proof", complete=True, merged=True)
        reconcile = self.host.reconcile
        self.assertEqual(reconcile("missing", 1, **dict(facts, complete=False)), "unknown")
        self.assertEqual(reconcile("missing", 1, **facts), "orphan-receipt")
        self.assertEqual(reconcile("review", 1, **dict(facts, run="other")), "mismatch")
        self.assertEqual(reconcile("review", 1, **facts), "merged-without-pass")
        self.assertEqual(reconcile("review", 1, **dict(facts, merged=False)), "submitted")
        self.assertEqual(self.host.status("review")["phase"], "submitted")
