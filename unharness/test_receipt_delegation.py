"""One-result delegation in a disposable supervisor ledger."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import sqlite3
from threading import Barrier
import unittest
from unittest.mock import patch

from allowance import Ledger
from gui_relay import Peer, ReceiptDelegation, Session, Supervisor
from gui_stdio import binding
from runtime import transaction
import test_gui_relay as gui


class ReceiptDelegationTests(unittest.TestCase):
    def setUp(self):
        self.relay = gui.Relay()
        self.addCleanup(self.relay.doCleanups)
        self.relay.setUp()
        self.approved = set()
        self.host = self.reopen()
        self.successor = Session(self.host, self.relay.ui["claude"].peer)
        self.worker = self.relay.ui["ag"]
        self.source = self.relay.source
        self.relay.offer()
        run = self.relay.take("ag", self.relay.job)
        self.grant = ReceiptDelegation(self.host.ids, gui.BRIEF.request, self.source.peer.actor,
                                       "one", 1, "tree1", run, "proof-one", self.successor.peer,
                                       "owner", "approval-1", 90)
        self.approved.add(self.grant)
        self.args = self.grant.operation, self.grant.generation, self.grant.run, self.grant.evidence

    def reopen(self):
        return self.relay.reopen(verify_receipt_delegation=self.approved.__contains__)

    def submit(self):
        self.worker.report(*self.args[:3], "done", self.grant.evidence)

    def confirm(self):
        self.submit()
        self.host.confirm(*self.args[:2], target=self.grant.target, run=self.grant.run,
                          evidence=self.grant.evidence, observed=("ag", "gemini"), decision="done",
                          actuals={replace(gui.WEEK, source="ag"): 2})

    def snapshot(self):
        with transaction(self.relay.path) as db:
            return {table: [tuple(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                    for table in ("gui_jobs", "gui_mail", "portions")}

    def test_requires_confirmed_unreceived_result_and_authority(self):
        for phase in ("started", "submitted"):
            if phase == "submitted":
                self.submit()
            with self.assertRaisesRegex(ValueError, "unconfirmed result"):
                self.host.delegate_receipt(self.grant)
        self.confirm()
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "unverified receipt delegation"):
            self.relay.host.delegate_receipt(self.grant)
        for field, value in (("authority", "codex"), ("approval", "unverified"),
                             ("recipient", self.worker.peer), ("expires", 91)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.host.delegate_receipt(replace(self.grant, **{field: value}))
        self.assertEqual(self.snapshot(), before)
        self.source.receive(*self.args)
        with self.assertRaisesRegex(ValueError, "unconfirmed result"):
            self.host.delegate_receipt(self.grant)

    def test_matches_exact_result_and_scope(self):
        self.confirm()
        other = gui.task_for("two", target="tree2")
        self.relay.offer(other, brief=replace(gui.BRIEF, remaining="second"))
        other_run = self.relay.take("ag", other)
        self.worker.report("two", 1, other_run, "done", "proof-two")
        self.host.confirm("two", 1, target=other.target, run=other_run, evidence="proof-two",
                          observed=("ag", "gemini"), decision="done",
                          actuals={replace(gui.WEEK, source="ag"): 2})
        before = self.snapshot()
        variations = (("scope", ("elsewhere", *self.host.ids[1:])),
                      ("scope", (self.host.ids[0], "elsewhere", self.host.ids[2])),
                      ("scope", (*self.host.ids[:2], "elsewhere")), ("request", "other-request"),
                      ("source", "another-origin"), ("operation", "two"), ("generation", 2),
                      ("generation", True), ("target", "tree2"), ("run", "other-run"),
                      ("evidence", "other-proof"))
        for field, value in variations:
            bad = replace(self.grant, **{field: value})
            self.approved.add(bad)
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.host.delegate_receipt(bad)
        self.assertEqual(self.snapshot(), before)
        self.host.delegate_receipt(self.grant)
        before = self.snapshot()
        for args in (("two", 1, other_run, "proof-two"), ("one", 2, *self.args[2:]),
                     (*self.args[:2], "other-run", self.grant.evidence), (*self.args[:3], "other-proof")):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.successor.receive(*args)
        foreign = Supervisor(Ledger(self.relay.path), *self.host.ids[:2], "other",
                             verify=lambda job: True, verify_receipt_delegation=self.approved.__contains__)
        with self.assertRaises(ValueError):
            foreign.delegate_receipt(self.grant)
        self.assertEqual(self.snapshot(), before)

    def test_preserves_origin_and_records_the_actual_recipient_once(self):
        self.confirm()
        before = self.host.status("one")
        self.assertEqual(self.host.delegate_receipt(self.grant), "delegated")
        self.assertEqual(self.host.delegate_receipt(self.grant), "delegated")
        mail = self.source.listen()
        self.assertTrue(any(n["kind"] == "decision" for n in mail))
        self.assertFalse(self.successor.listen() or self.successor.active())
        for action in (self.successor.view, self.successor.send,
                       lambda *args: self.successor.ack(mail[0]["seq"]),
                       lambda *args: binding(self.successor, [args]),
                       lambda *args: self.successor.start(*args, "tree1", "q1"),
                       lambda *args: self.successor.report(*args, self.grant.run, "done", "proof-one"),
                       lambda *args: self.host.reconnect(self.successor.peer, *args, self.grant.run,
                                                        evidence="observation")):
            with self.subTest(action=action), self.assertRaises(ValueError):
                action(*self.args[:2])
        with self.assertRaisesRegex(ValueError, "changed request"):
            self.host.schedule(self.successor.peer, gui.BRIEF, self.relay.job,
                               [gui.candidate("ag", self.relay.job)])
        with self.assertRaises(ValueError):
            self.source.receive(*self.args)
        self.assertEqual(self.successor.receive(*self.args), "done")
        after = self.reopen().status("one")
        for key in ("source", "fixed", "brief", "actor", "run", "submission", "writers", "windows"):
            self.assertEqual(after[key], before[key])
        self.assertEqual(after["receipt"], dict(actor="claude", epoch=1, approval="approval-1"))
        self.assertEqual(after["receipt_delegations"][0]["grant"]["authority"], "owner")
        notice, = self.worker.listen()
        self.assertEqual((notice["kind"], notice["sender"]), ("received", "claude"))
        self.worker.ack(notice["seq"])
        snapshot = self.snapshot()
        self.assertEqual(Session(self.reopen(), self.successor.peer).receive(*self.args), "done")
        with self.assertRaises(ValueError):
            self.source.receive(*self.args)
        self.assertEqual(self.snapshot(), snapshot)

    def test_revocation_expiry_and_new_connection_require_fresh_approval(self):
        self.confirm()
        self.host.delegate_receipt(self.grant)
        self.approved.clear()
        with self.assertRaisesRegex(ValueError, "unverified receipt delegation"):
            self.successor.receive(*self.args)
        self.approved.add(self.grant)
        self.relay.now = self.grant.expires
        with self.assertRaisesRegex(ValueError, "expired receipt delegation"):
            self.successor.receive(*self.args)
        with self.assertRaises(ValueError):
            self.source.receive(*self.args)
        self.host.revoke_receipt(self.grant)
        self.host.revoke(self.successor.peer)
        with self.assertRaisesRegex(ValueError, "inactive connection"):
            self.successor.receive(*self.args)
        new = self.reopen().bind(Peer(self.successor.peer.actor, 2), gui.candidate("claude", gui.TASK).route,
                                 "claude", 610)
        with self.assertRaisesRegex(ValueError, "not assigned"):
            new.receive(*self.args)
        renewed = replace(self.grant, recipient=new.peer, expires=190, approval="approval-2")
        self.approved.add(renewed)
        self.assertEqual(new.host.delegate_receipt(renewed), "delegated")
        with self.assertRaises(ValueError):
            new.host.revoke_receipt(self.grant)
        self.assertEqual(new.receive(*self.args), "done")
        entries = new.host.status("one")["receipt_delegations"]
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["revoked"], self.grant.expires)
        self.assertEqual(new.host.revoke_receipt(renewed), "revoked")
        with self.assertRaisesRegex(ValueError, "revoked receipt delegation"):
            Session(self.reopen(), new.peer).receive(*self.args)
        self.assertEqual(self.host.status("one")["phase"], "received")

    def test_legacy_write_cannot_receive_a_delegated_result(self):
        from gui_relay import _load, _save

        self.confirm()
        self.host.delegate_receipt(self.grant)
        before = self.snapshot()
        with self.assertRaisesRegex(sqlite3.IntegrityError, "updated supervisor"):
            with transaction(self.relay.path) as db:
                job = _load(db, self.host.scope, *self.args[:2])
                # The previous receiver marked the result received without recording a recipient.
                job.update(phase="received", received=self.host.clock())
                _save(db, self.host.scope, job)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.successor.receive(*self.args), "done")

    def test_reissue_cannot_reuse_an_earlier_approval_id(self):
        self.confirm()
        grants = [replace(self.grant, approval=f"approval-{n}") for n in (1, 2, 3)]
        for grant in grants:
            self.approved.add(grant)
            self.host.delegate_receipt(grant)
            self.host.revoke_receipt(grant)
        before = self.snapshot()
        for grant in grants:
            reused = replace(grant, expires=190)
            self.approved.add(reused)
            with self.assertRaisesRegex(ValueError, "conflicting receipt delegation", msg=grant.approval):
                self.reopen().delegate_receipt(reused)
            self.assertEqual(self.snapshot(), before)

    def test_active_delegation_cannot_be_replaced_by_a_fresh_approval(self):
        self.confirm()
        self.host.delegate_receipt(self.grant)
        fresh = replace(self.grant, approval="approval-2")
        self.approved.add(fresh)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "conflicting receipt delegation"):
            self.reopen().delegate_receipt(fresh)
        self.assertEqual(self.snapshot(), before)
        self.host.revoke_receipt(self.grant)
        self.assertEqual(self.reopen().delegate_receipt(fresh), "delegated")
        self.assertEqual(self.successor.receive(*self.args), "done")
        self.assertEqual(self.host.status("one")["receipt"]["approval"], fresh.approval)

    def test_fresh_approval_cannot_redirect_to_another_recipient(self):
        self.confirm()
        self.host.delegate_receipt(self.grant)
        self.host.revoke_receipt(self.grant)
        route = replace(gui.candidate("claude", gui.TASK).route, model="other-model")
        other = self.host.bind(Peer("other", 1), route, "claude", 610)
        redirected = replace(self.grant, recipient=other.peer, approval="approval-2")
        self.approved.add(redirected)
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "conflicting receipt delegation"):
            self.reopen().delegate_receipt(redirected)
        self.assertEqual(self.snapshot(), before)

    def test_old_and_new_receivers_cannot_both_record(self):
        self.confirm()
        barrier = Barrier(2, timeout=5)

        def race(receive):
            barrier.wait()
            try:
                return receive()
            except ValueError as exc:
                return str(exc)

        def delegate_and_receive():
            self.host.delegate_receipt(self.grant)
            return self.successor.receive(*self.args)

        with ThreadPoolExecutor(2) as pool:
            former = pool.submit(race, lambda: self.source.receive(*self.args))
            successor = pool.submit(race, delegate_and_receive)
            self.assertEqual([former.result(), successor.result()].count("done"), 1)
        snapshot = self.snapshot()
        self.assertEqual([row[6] for row in snapshot["gui_mail"]].count("received"), 1)
        self.assertEqual(len(snapshot["gui_jobs"]), 1)
        self.assertEqual(len(snapshot["portions"]), 1)

    def test_interrupted_commit_and_lost_response_are_safe_to_retry(self):
        self.confirm()
        self.host.delegate_receipt(self.grant)
        saved = self.snapshot()
        with patch("gui_relay.post", side_effect=OSError("interrupted transaction")):
            with self.assertRaises(OSError):
                self.successor.receive(*self.args)
        self.assertEqual(self.snapshot(), saved)
        with self.assertRaises(ConnectionError):
            self.successor.receive(*self.args)
            raise ConnectionError("response lost after commit")
        saved = self.snapshot()
        self.assertEqual(Session(self.reopen(), self.successor.peer).receive(*self.args), "done")
        with self.assertRaisesRegex(ValueError, "unverified receipt delegation"):
            Session(self.relay.reopen(), self.successor.peer).receive(*self.args)
        self.assertEqual(self.snapshot(), saved)

    def test_late_work_still_invalidates_an_independent_review(self):
        task = gui.task_for("review", "review", target="tree-review")
        brief = replace(gui.BRIEF, request="review-request", remaining=task.operation)
        authors = (("claude", "claude"),)
        self.relay.offer(task, brief=brief, contributors=authors)
        run = self.relay.take("ag", task)
        args = (task.operation, 1, run, "proof-review")
        self.worker.report(*args[:3], "pass", args[3])
        self.host.confirm(*args[:2], target=task.target, run=run, evidence=args[3],
                          observed=("ag", "gemini"), decision="pass", contributors=authors, blind=True,
                          actuals={replace(gui.WEEK, source="ag"): 2})
        grant = replace(self.grant, request=brief.request, operation=task.operation, target=task.target,
                        run=run, evidence=args[3], approval="review-grant")
        self.approved.add(grant)
        self.host.delegate_receipt(grant)
        late = gui.task_for("late", target=task.target)
        self.relay.offer(late, brief=replace(brief, remaining=late.operation))
        self.relay.complete("ag", late, "done")
        before = self.snapshot()
        with self.assertRaisesRegex(ValueError, "reviewer not independent"):
            self.successor.receive(*args)
        self.assertEqual(self.host.status(task.operation)["phase"], "confirmed")
        self.assertEqual(self.snapshot(), before)

    def test_unauthorized_peer_cannot_probe_live_controls(self):
        self.confirm()
        self.host.delegate_receipt(self.grant)
        with patch.object(self.host, "_process", side_effect=AssertionError("probed")):
            self.approved.clear()
            with self.assertRaisesRegex(ValueError, "unverified"):
                self.successor.receive(*self.args)
            self.approved.add(self.grant)
            self.host.revoke_receipt(self.grant)
            with self.assertRaisesRegex(ValueError, "revoked"):
                self.successor.receive(*self.args)

    def test_recheck_after_preparation_and_before_committing_receipt(self):
        self.confirm()
        self.host.delegate_receipt(self.grant)
        saved = self.snapshot()
        for stage in ("prepare", "process"):
            self.approved.add(self.grant)
            def prepare(*args, **kwargs):
                if stage == "prepare":
                    self.approved.clear()
                def process(db, job):
                    self.assertEqual(stage, "process")
                    self.approved.clear()
                return process
            with self.subTest(stage=stage), patch.object(self.host, "_process", prepare):
                with self.assertRaisesRegex(ValueError, "unverified"):
                    self.successor.receive(*self.args)
                self.assertEqual(self.snapshot(), saved)
