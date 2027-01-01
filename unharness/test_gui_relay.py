"""Isolated GUI sessions. Synthetic model receipts, real SQLite and contested delivery."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import permutations
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from unittest.mock import patch

import gui_relay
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

    def test_block_handoff_refresh_same_tick_and_old_reply(self):
        self.offer()
        ag = self.ui["ag"]
        old = ag.listen()[0]["seq"]
        ag.ack(old)
        self.host.ledger.observe(replace(WEEK, source="ag"), Reading(11, 650, 0, blocked=True))
        with self.assertRaises(ValueError):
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


class ExpirySeals(unittest.TestCase):
    """Issue #122: once an unstarted assignment hits an expiry boundary, clock rollback must not revive it."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "ledger"
        self.now, self.current = 11, True
        self.host = Supervisor(Ledger(self.path), TASK.tenant, TASK.contract, TASK.project,
                               verify=lambda j: self.current, clock=lambda: self.now)
        self.ui = {}
        for actor, (_, family) in ACTORS.items():
            c = candidate(actor, TASK)
            w = c.needs[0].window
            self.host.ledger.configure(w, Policy(cap=60, protect=True))
            self.host.ledger.observe(w, Reading(1, 650, 60))
            self.ui[actor] = self.host.bind(Peer(actor, 1), c.route, family, 610)
        self.source = self.ui["codex"]

    def offer_and_ack(self, op, *, actor="ag", brief=BRIEF):
        t = task_for(op)
        self.host.schedule(self.source.peer, brief, t, [candidate(actor, t)])
        notice, = [n for n in self.ui[actor].listen() if n["operation"] == op and n["kind"] == "request"]
        self.ui[actor].ack(notice["seq"])
        return t

    def seal_rows(self):
        with transaction(self.path) as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gui_job_seals'").fetchone()
            if not exists:
                return []
            return db.execute(
                "SELECT operation, generation, kind, subject, min_next FROM gui_job_seals "
                "ORDER BY operation, generation, kind, subject").fetchall()

    def test_window_end_seals_permanently_and_expire_allows_closure_after_rollback(self):
        w_end = WEEK.end  # 700
        # Keep peer lease past w.end and disable protect so only w.end triggers
        c = candidate("ag", TASK)
        w = c.needs[0].window
        self.host.ledger.configure(w, Policy(cap=60, protect=False))
        self.ui["ag"] = self.host.bind(Peer("ag", 2), c.route, "gemini", w_end + 100)
        # 1ms before w.end succeeds
        ok_task = self.offer_and_ack("before-wend", brief=replace(BRIEF, remaining="r1", deadline=w_end + 50))
        self.now = w_end - 1
        started = self.ui["ag"].start(ok_task.operation, 1, ok_task.target, BRIEF.question)
        self.assertTrue(started["start"])

        # At w.end start is refused and sealed; rollback to w.end - 1 still refuses
        self.now = 11
        t = self.offer_and_ack("at-wend", brief=replace(BRIEF, remaining="r2", deadline=w_end + 50))
        self.now = w_end
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        self.now = w_end - 1
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        holds = [h for h in self.host.holds() if h["operation"] == t.operation]
        self.assertEqual(holds, [])
        with self.assertRaisesRegex(ValueError, "not an expired unstarted assignment"):
            self.host.expire(t.operation, 1, unused_proof="unused-wend")

    def test_job_expires_seals_permanently_and_read_only_ops_do_not_write(self):
        deadline = 200
        ok_task = self.offer_and_ack("before-exp", brief=replace(BRIEF, remaining="r1", deadline=deadline))
        self.now = deadline - 1
        self.assertTrue(self.ui["ag"].start(ok_task.operation, 1, ok_task.target, BRIEF.question)["start"])

        self.now = 11
        t = self.offer_and_ack("at-exp", brief=replace(BRIEF, remaining="r2", deadline=deadline))
        # Read-only operations at deadline must not write to gui_job_seals
        self.now = deadline
        self.host.status(t.operation)
        self.host.holds()
        self.ui["ag"].view(t.operation, 1)
        self.ui["ag"].listen()
        self.ui["ag"].active()
        self.assertEqual(self.seal_rows(), [])

        # Start at deadline seals permanently
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        self.now = deadline - 1
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        self.assertFalse(any(a["operation"] == t.operation for a in self.ui["ag"].active()))
        holds = [h for h in self.host.holds() if h["operation"] == t.operation]
        self.assertEqual([h["reason"] for h in holds], ["expired-unsettled"])
        self.assertEqual(self.host.expire(t.operation, 1, unused_proof="unused-exp"), "expired")

    def test_reading_fresh_until_seals_until_new_observation(self):
        w = replace(WEEK, source="ag")
        self.host.ledger.observe(w, Reading(10, 100, 60))
        t = self.offer_and_ack("fresh-op", brief=replace(BRIEF, remaining="rf", deadline=300))
        self.now = 100
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        # Rollback without fresh observation is still refused
        self.now = 99
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        # Low 4: newer checked with the SAME fresh_until=100 stays refused on rollback
        self.host.ledger.observe(w, Reading(11, 100, 60))
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        # Extending fresh_until > 100 unblocks the same reservation
        self.host.ledger.observe(w, Reading(12, 200, 60))
        self.assertTrue(self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)["start"])

    def test_worker_peer_expiry_seals_permanently(self):
        c = candidate("ag", TASK)
        self.ui["ag"] = self.host.bind(Peer("ag", 2), c.route, "gemini", 150)
        t = self.offer_and_ack("peer-op", brief=replace(BRIEF, remaining="rp", deadline=300))
        self.now = 150
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        self.now = 149
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        holds = [h for h in self.host.holds() if h["operation"] == t.operation]
        self.assertEqual(holds, [])
        with self.assertRaisesRegex(ValueError, "not an expired unstarted assignment"):
            self.host.expire(t.operation, 1, unused_proof="unused-peer")

    def test_started_timestamp_uses_actual_time_after_transient_future_failure(self):
        t = self.offer_and_ack("clock-sep", brief=replace(BRIEF, remaining="rc", deadline=400))
        self.now = 250
        self.current = False
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        # Restore true earlier time (still within deadline and unsealed)
        self.current = True
        self.now = 120
        out = self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        self.assertTrue(out["start"])
        self.assertEqual(self.host.status(t.operation)["started"], 120)

    def test_concurrent_start_does_not_outrun_committed_seal(self):
        deadline = 200
        t = self.offer_and_ack("race-op", brief=replace(BRIEF, remaining="rr", deadline=deadline))
        # Simulate B completing _process at T-5, then A committing seal at T, then B entering tx at T-1
        self.now = deadline - 5
        proc_b = self.host._process(t.operation, starting=True)
        # A arrives at deadline and seals
        self.now = deadline
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        # Clock moves back to deadline - 1; B tries to start with its pre-built proc_b
        self.now = deadline - 1
        with patch.object(self.host, "_process", return_value=proc_b):
            with self.assertRaises(ValueError):
                self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)

    def test_split_clock_in_session_start_cannot_start_at_live_expires(self):
        deadline = 200
        t = self.offer_and_ack("split-op", brief=replace(BRIEF, remaining="rs", deadline=deadline))
        # Clock reads deadline - 1 on first call (process check) and deadline on second call (commit)
        calls = [deadline - 1, deadline, deadline, deadline]
        self.host.clock = lambda: calls.pop(0) if calls else deadline
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        self.assertEqual(self.host.status(t.operation)["phase"], "acknowledged")

    def test_running_execution_reconcile_report_confirm_receive_unaffected(self):
        t = self.offer_and_ack("run-ok", brief=replace(BRIEF, remaining="ro", deadline=200))
        run = self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)["run"]
        other = self.offer_and_ack("other-ok", brief=replace(BRIEF, remaining="ro2", deadline=300))
        # Move past first job's deadline; running job can still replay start, report, confirm, receive
        self.now = 250
        self.assertEqual(self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)["run"], run)
        self.assertEqual(self.ui["ag"].report(t.operation, 1, run, "done", "ev-1"), "submitted")
        actuals = {replace(WEEK, source="ag"): 2}
        self.assertEqual(self.host.confirm(t.operation, 1, target=t.target, run=run, evidence="ev-1",
                                           actuals=actuals, decision="done", observed=("ag", "gemini")), "confirmed")
        self.assertEqual(self.source.receive(t.operation, 1, run, "ev-1"), "done")
        # Separate unexpired job still starts normally
        self.assertTrue(self.ui["ag"].start(other.operation, 1, other.target, BRIEF.question)["start"])
        self.assertEqual(self.seal_rows(), [])

    def test_stale_reading_does_not_block_send_or_ack_and_unprotect_unblocks_start(self):
        w = replace(WEEK, source="ag")
        self.host.ledger.observe(w, Reading(10, 100, 60))
        t = task_for("stale-send-ack")
        self.host.schedule(self.source.peer, replace(BRIEF, remaining="rsa", deadline=300),
                           t, [candidate("ag", t)], defer=True)
        # Medium 1: stale reading must not block send or ack on normal clock
        self.now = 100
        self.assertEqual(self.source.send(t.operation, 1), "offered")
        notice, = [n for n in self.ui["ag"].listen() if n["operation"] == t.operation and n["kind"] == "request"]
        self.assertEqual(self.ui["ag"].ack(notice["seq"]), "acknowledged")
        # start refuses while reading is stale and protect=True
        with self.assertRaisesRegex(ValueError, "not ready"):
            self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        # Rollback with protect=True still refuses with clear reason
        self.now = 99
        with self.assertRaisesRegex(ValueError, "stale balance reading"):
            self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)
        # Medium 3: disabling protect unblocks the same reservation without a new reading
        self.host.ledger.configure(w, Policy(cap=60, protect=False))
        self.now = 101
        self.assertTrue(self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)["start"])

    def test_send_epoch_int64_max_refuses_with_value_error_not_overflow(self):
        # Low 7: epoch = 2**63 - 1 must raise ValueError, never OverflowError, and still seal
        max_epoch = 2 ** 63 - 1
        src_c = candidate("codex", TASK)
        self.source = self.host.bind(Peer("codex", max_epoch), src_c.route, "openai", 150)
        t = task_for("max-epoch-send")
        self.host.schedule(self.source.peer, replace(BRIEF, remaining="rme", deadline=300),
                           t, [candidate("ag", t)], defer=True)
        self.now = 150
        with self.assertRaisesRegex(ValueError, "inactive connection"):
            self.source.send(t.operation, 1)
        rows = [tuple(r) for r in self.seal_rows() if r[0] == t.operation]
        self.assertIn(("max-epoch-send", 1, "peer", "codex", 150), rows)

    def test_peer_expiry_same_expires_next_epoch_stays_sealed_on_rollback(self):
        # Low 4: peer seal stores row["expires"]; next epoch with same expires stays refused on rollback
        src_c = candidate("codex", TASK)
        self.source = self.host.bind(Peer("codex", 2), src_c.route, "openai", 150)
        t = task_for("peer-same-exp-send")
        self.host.schedule(self.source.peer, replace(BRIEF, remaining="rpse", deadline=300),
                           t, [candidate("ag", t)], defer=True)
        self.now = 150
        with self.assertRaisesRegex(ValueError, "inactive connection"):
            self.source.send(t.operation, 1)
        self.now = 149
        self.source = self.host.bind(Peer("codex", 3), src_c.route, "openai", 150)
        with self.assertRaisesRegex(ValueError, "inactive connection"):
            self.source.send(t.operation, 1)
        self.source = self.host.bind(Peer("codex", 4), src_c.route, "openai", 250)
        self.assertEqual(self.source.send(t.operation, 1), "offered")

    def test_window_end_refusal_keeps_active_and_listen_visible_before_deadline(self):
        # Medium 3: window end must not hide unstarted job from active()/listen() before job expires
        w_end = WEEK.end  # 700
        c = candidate("ag", TASK)
        w = c.needs[0].window
        self.host.ledger.configure(w, Policy(cap=60, protect=False))
        self.ui["ag"] = self.host.bind(Peer("ag", 2), c.route, "gemini", w_end + 100)
        # (a) acknowledged
        t_ack = self.offer_and_ack("wend-ack", brief=replace(BRIEF, remaining="rwa", deadline=w_end + 50))
        self.now = w_end
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t_ack.operation, 1, t_ack.target, BRIEF.question)
        self.now = w_end + 1
        self.assertTrue(any(a["operation"] == t_ack.operation for a in self.ui["ag"].active()))
        # (b) offered
        self.now = 11
        t_off = task_for("wend-off")
        self.host.schedule(self.source.peer, replace(BRIEF, remaining="rwo", deadline=w_end + 50),
                           t_off, [candidate("ag", t_off)])
        self.now = w_end
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t_off.operation, 1, t_off.target, BRIEF.question)
        self.now = w_end + 1
        self.assertTrue(any(a["operation"] == t_off.operation for a in self.ui["ag"].active()))
        self.assertTrue(any(n["operation"] == t_off.operation and n["kind"] == "request"
                            for n in self.ui["ag"].listen()))

    def test_send_expiry_and_worker_peer_expiry_block_rollback(self):
        # Low 8: send refused by job expires or worker peer expires must stay refused on rollback
        deadline = 200
        t1 = task_for("send-exp")
        self.host.schedule(self.source.peer, replace(BRIEF, remaining="rse1", deadline=deadline),
                           t1, [candidate("ag", t1)], defer=True)
        self.now = deadline
        with self.assertRaisesRegex(ValueError, "expired"):
            self.source.send(t1.operation, 1)
        self.now = deadline - 1
        with self.assertRaisesRegex(ValueError, "expired"):
            self.source.send(t1.operation, 1)

        self.now = 11
        c = candidate("ag", TASK)
        self.ui["ag"] = self.host.bind(Peer("ag", 2), c.route, "gemini", 150)
        t2 = task_for("send-worker-exp")
        self.host.schedule(self.source.peer, replace(BRIEF, remaining="rse2", deadline=300),
                           t2, [candidate("ag", t2)], defer=True)
        self.now = 150
        with self.assertRaisesRegex(ValueError, "inactive connection"):
            self.source.send(t2.operation, 1)
        self.now = 149
        with self.assertRaisesRegex(ValueError, "inactive connection"):
            self.source.send(t2.operation, 1)

    def test_clock_supports_patch_object_and_restore(self):
        orig = self.host.clock
        with patch.object(self.host, "clock", side_effect=(20, 11)):
            self.assertEqual(self.host.clock(), 20)
            with self.host._freeze_clock() as at:
                self.assertEqual(at, 11)
                self.assertEqual(self.host.clock(), 11)
        self.assertIs(self.host.clock, orig)
        self.assertEqual(self.host.clock(), self.now)

    def test_ack_seals_expiry_and_worker_peer_against_rollback_and_ignores_reading_seal(self):
        # 1) job expires refused in ack stays refused on rollback
        deadline = 200
        t1 = task_for("ack-exp")
        self.host.schedule(self.source.peer, replace(BRIEF, remaining="rae1", deadline=deadline),
                           t1, [candidate("ag", t1)])
        n1, = [n for n in self.ui["ag"].listen() if n["operation"] == t1.operation and n["kind"] == "request"]
        self.now = deadline
        with self.assertRaisesRegex(ValueError, "expired request"):
            self.ui["ag"].ack(n1["seq"])
        self.now = deadline - 1
        with self.assertRaisesRegex(ValueError, "expired request"):
            self.ui["ag"].ack(n1["seq"])

        # 2) worker peer expires refused in ack stays refused on rollback
        self.now = 11
        c = candidate("ag", TASK)
        self.ui["ag"] = self.host.bind(Peer("ag", 2), c.route, "gemini", 150)
        t2 = task_for("ack-worker-exp")
        self.host.schedule(self.source.peer, replace(BRIEF, remaining="rae2", deadline=300),
                           t2, [candidate("ag", t2)])
        n2, = [n for n in self.ui["ag"].listen() if n["operation"] == t2.operation and n["kind"] == "request"]
        self.now = 150
        with self.assertRaisesRegex(ValueError, "inactive connection"):
            self.ui["ag"].ack(n2["seq"])
        self.now = 149
        with self.assertRaisesRegex(ValueError, "inactive connection"):
            self.ui["ag"].ack(n2["seq"])

        # 3) reading seal created by start must NOT block normal-clock ack on an offered job
        self.now = 11
        self.ui["ag"] = self.host.bind(Peer("ag", 3), c.route, "gemini", 610)
        w = replace(WEEK, source="ag")
        self.host.ledger.observe(w, Reading(10, 100, 60))
        t3 = task_for("ack-reading-seal")
        self.host.schedule(self.source.peer, replace(BRIEF, remaining="rae3", deadline=300),
                           t3, [candidate("ag", t3)])
        n3, = [n for n in self.ui["ag"].listen() if n["operation"] == t3.operation and n["kind"] == "request"]
        self.now = 100
        with self.assertRaisesRegex(ValueError, "not ready"):
            self.ui["ag"].start(t3.operation, 1, t3.target, BRIEF.question)
        self.assertEqual(self.ui["ag"].ack(n3["seq"]), "acknowledged")

    def test_send_prep_now_and_seal_monotonic_max_and_peer_at_boundary(self):
        # 1) send() seals using prep_now when _process observes expiry and tx reads earlier clock
        deadline = 200
        t1 = task_for("send-prep")
        self.host.schedule(self.source.peer, replace(BRIEF, remaining="rsp1", deadline=deadline),
                           t1, [candidate("ag", t1)], defer=True)
        orig_process = self.host._process

        def process_at_deadline(op, **kw):
            self.now = deadline
            proc = orig_process(op, **kw)
            self.now = deadline - 1
            return proc

        with patch.object(self.host, "_process", process_at_deadline):
            with self.assertRaisesRegex(ValueError, "expired"):
                self.source.send(t1.operation, 1)
        self.now = deadline - 1
        with self.assertRaisesRegex(ValueError, "expired"):
            self.source.send(t1.operation, 1)

        # 2) _upsert_seal keeps max(min_next), not min(min_next)
        self.now = 11
        w = replace(WEEK, source="ag")
        self.host.ledger.observe(w, Reading(10, 100, 60))
        t2 = self.offer_and_ack("seal-max", brief=replace(BRIEF, remaining="rsm", deadline=400))
        self.now = 100
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t2.operation, 1, t2.target, BRIEF.question)
        self.host.ledger.observe(w, Reading(11, 200, 60))
        self.now = 200
        with self.assertRaises(ValueError):
            self.ui["ag"].start(t2.operation, 1, t2.target, BRIEF.question)
        self.now = 149
        self.host.ledger.observe(w, Reading(12, 150, 60))
        with self.assertRaisesRegex(ValueError, "stale balance reading"):
            self.ui["ag"].start(t2.operation, 1, t2.target, BRIEF.question)

        # 3) peer seal still refuses when reconnected peer is at its own new expiry boundary
        from gui_relay import job_seal_error, _load
        self.now = 15
        self.host.ledger.observe(w, Reading(13, 650, 60))
        src_c = candidate("codex", TASK)
        self.source = self.host.bind(Peer("codex", 2), src_c.route, "openai", 150)
        t3 = task_for("peer-at-bound")
        res3 = self.host.schedule(self.source.peer, replace(BRIEF, remaining="rpb", deadline=400),
                                  t3, [candidate("ag", t3)], defer=True)
        self.assertEqual(res3["state"], "reserved")
        self.now = 150
        with self.assertRaisesRegex(ValueError, "inactive connection"):
            self.source.send(t3.operation, 1)
        self.now = 149
        self.source = self.host.bind(Peer("codex", 3), src_c.route, "openai", 200)
        with transaction(self.path) as db:
            job = _load(db, self.host.scope, t3.operation, 1)
            self.assertEqual(
                job_seal_error(db, self.host, job, 200, check_peers=("codex",)),
                "inactive connection: codex")

    def test_frozen_clock_nests_and_survives_saving_and_copying(self):
        from copy import deepcopy
        with self.host._freeze_clock(11):
            with self.host._freeze_clock(50):
                self.assertEqual(self.host.clock(), 50)
                saved = self.host.clock
                self.host.clock = lambda: 99
                self.host.clock = saved
            self.assertEqual(self.host.clock(), 11)
            other = Supervisor(self.host.ledger, TASK.tenant, TASK.contract, "other", verify=bool, clock=lambda: 7)
            self.assertEqual(other.clock(), 7)
        self.now = 60
        self.assertEqual(self.host.clock(), 60)
        self.assertEqual(deepcopy(self.host).clock(), 60)

    def test_an_approval_that_ends_before_the_deadline_seals_at_its_end(self):
        t = task_for("approval")
        self.host.schedule(self.source.peer, replace(BRIEF, remaining="ra", deadline=400), t,
                           [replace(candidate("ag", t), approved_until=200)])
        self.ui["ag"].ack(self.ui["ag"].listen()[0]["seq"])
        for self.now in (200, 199):
            with self.assertRaisesRegex(ValueError, "not ready"):
                self.ui["ag"].start(t.operation, 1, t.target, BRIEF.question)

    def test_live_expiry_seals_send_and_start_until_it_is_extended(self):
        control = self.path.with_name("control.json")

        def live(expires):
            control.write_text(json.dumps({"live": {BRIEF.request: {
                "snapshot": {"run": BRIEF.scope}, "expires": expires}}}), encoding="utf-8")

        def process(operation, **_):  # Like the development check, without a repository.
            at, expires = self.host.clock(), gui_relay._live_expires_value(self.host, BRIEF.request, BRIEF.scope)

            def verify(db, job):
                if at >= expires:
                    raise ValueError("request expired")
            verify.prep_now = at
            return verify

        sent = task_for("live-send")
        self.host.schedule(self.source.peer, replace(BRIEF, remaining="rl1", deadline=400), sent,
                           [candidate("ag", sent)], defer=True)
        started = self.offer_and_ack("live-start", brief=replace(BRIEF, remaining="rl2", deadline=400))
        live(150)
        with patch.object(self.host, "_control", control), patch.object(self.host, "_process", process):
            for act in (lambda: self.source.send(sent.operation, 1),
                        lambda: self.ui["ag"].start(started.operation, 1, started.target, BRIEF.question)["start"]):
                live(150)
                self.now = 150
                with self.assertRaisesRegex(ValueError, "request expired"):
                    act()
                self.now = 149
                with self.assertRaisesRegex(ValueError, "update live expires"):
                    act()
                live(151)
                self.assertTrue(act())

    def test_live_expires_ignores_mismatched_snapshot_run(self):
        import json
        from gui_relay import _live_expires_value
        control_path = self.path.with_name("control-live.json")
        control_path.write_text(json.dumps({
            "live": {"req-1": {"snapshot": {"run": "other-run"}, "expires": 9999}}
        }), encoding="utf-8")
        self.host._control = control_path
        self.assertIsNone(_live_expires_value(self.host, "req-1", "expected-run"))
        self.assertEqual(_live_expires_value(self.host, "req-1", "other-run"), 9999)
