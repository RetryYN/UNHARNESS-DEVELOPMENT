"""Five failure inputs replayed on the local relay. All conversations are synthetic."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import sqlite3
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

from gui_claude import peer_reply
from gui_delivery import Permit, digest, exchange, receipt
from gui_relay import Peer, Session, Supervisor, Transfer
from runtime import transaction
import test_gui_relay as fixture


class FieldCases(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.case = fixture.Relay()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()

    def pending_units(self, actor):
        w = replace(fixture.WEEK, source=actor)
        return self.case.host.ledger.balance(w, self.case.now).unreflected

    def test_26_interrupted_rebind_preserves_revocation_and_unstarted_work(self):
        c = self.case
        c.offer()
        old, new = c.ui["ag"], Peer("ag", 2)
        c.host.revoke(old.peer)
        route = fixture.candidate("ag", c.job).route
        # Abort after the write, before COMMIT. Only this test's private SQLite DB is affected.
        with transaction(c.path) as db:
            db.execute("""CREATE TRIGGER stop_switch AFTER UPDATE ON gui_peers
                WHEN NEW.actor='ag' AND NEW.epoch=2 AND NEW.expires=601
                BEGIN SELECT RAISE(ABORT,'interrupted switch'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "interrupted switch"):
            c.host.bind(new, route, "gemini", 601)
        c.host = c.reopen()
        for peer in (old.peer, new):
            with self.assertRaisesRegex(ValueError, "inactive connection"):
                Session(c.host, peer).listen()
        self.assertEqual([h["reason"] for h in c.host.holds()], ["disconnected"])
        self.assertEqual(self.pending_units("ag"), 3)
        switch = Barrier(2)

        def register(_):
            host = c.reopen()
            switch.wait(timeout=5)
            try:
                host.bind(new, route, "gemini", 610)
            except ValueError as exc:
                return str(exc)
            return "bound"

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(list(pool.map(register, range(2))), ["bound", "stale connection"])
        # Even if the committed response was lost, reconnecting cannot register epoch 2 again.
        with self.assertRaisesRegex(ValueError, "stale connection"):
            c.reopen().bind(new, route, "gemini", 610)
        c.ui["ag"] = Session(c.reopen(), new)
        self.assertEqual(c.ui["ag"].listen(), [])
        c.offer(switch=Transfer(1, "revoked", "no-start", fixture.BRIEF.remaining))
        c.complete("ag", c.job, "done", generation=2)
        self.assertEqual(self.pending_units("ag"), 2)

    def test_27_fifty_foreign_requests_and_missing_evidence_preserve_order(self):
        c = self.case
        foreign = [f"other-{i}" for i in range(50)]
        for op in foreign:
            t = fixture.task_for(op, target=op)
            result = c.host.schedule(c.source.peer, fixture.BRIEF, t, [fixture.candidate("claude", t, n=1)])
            self.assertEqual(result["state"], "reserved")
        c.offer()
        c.offer(fixture.task_for("ready", target="other-target"))

        def verify(job):
            if job["operation"] == "one":
                raise FileNotFoundError("missing evidence")
            return True

        host = Supervisor(c.host.ledger, *c.host.ids, verify=verify, clock=lambda: c.now)
        monitor = Session(host, c.ui["ag"].peer)
        ready, = monitor.listen()
        self.assertEqual(ready["operation"], "ready")
        self.assertEqual(monitor.ack(ready["seq"]), "acknowledged")
        self.assertEqual(host.holds(), [dict(operation="one", generation=1, reason="unverified")])
        unread = c.ui["claude"].listen()
        self.assertEqual([m["operation"] for m in unread], foreign)
        with self.assertRaises(ValueError):
            monitor.ack(unread[0]["seq"])
        self.assertEqual(c.ui["claude"].listen(), unread)
        # Once the evidence can be read, the missing request is still retrievable.
        self.assertEqual([m["operation"] for m in c.ui["ag"].listen()], ["one"])

    def test_28_preparation_occupies_budget_waiters_do_not(self):
        c = self.case
        c.host.ledger.configure(replace(fixture.WEEK, source="ag"), fixture.Policy(cap=3, protect=True))
        short = replace(fixture.BRIEF, deadline=20)
        self.assertEqual(c.offer(brief=short, defer=True)["state"], "reserved")
        self.assertEqual(c.host.status("one")["phase"], "prepared")
        self.assertFalse(c.ui["ag"].listen())
        a, b = [fixture.task_for(k, target=k) for k in ("a", "b")]
        for task, brief in ((a, short), (b, fixture.BRIEF)):
            self.assertEqual(c.offer(task, brief=brief)["state"], "waiting")
        self.assertEqual(self.pending_units("ag"), 3)
        c.now = 20
        self.assertEqual(c.offer(b)["state"], "waiting")
        c.reopen().expire("one", 1, unused_proof="no-start")
        self.assertEqual(self.pending_units("ag"), 0)
        with self.assertRaisesRegex(ValueError, "expired request"):
            c.offer(a, brief=short)
        self.assertEqual(c.offer(b)["state"], "reserved")
        c.complete("ag", b, "done")
        self.assertEqual(self.pending_units("ag"), 2)

    async def test_29_missing_peer_or_unfinished_turn_cannot_resend_or_settle(self):
        c = self.case
        c.offer(actor="claude")
        run = c.take("claude", c.job)
        text, dest = "synthetic task", digest("s")
        endpoint = SimpleNamespace(destination=dest, checkpoint=AsyncMock(return_value=0),
                                   deliver=AsyncMock(side_effect=TimeoutError), observe=AsyncMock())
        permit = Permit("one", 1, "tree1", "claude", 1, "claude", "claude-model", dest, "task",
                        run, digest(text), fixture.BRIEF.scope, "test", 400, digest(c.host.scope), ("DONE",))
        with self.assertRaises(TimeoutError):
            await exchange(c.ui["claude"], permit, text, endpoint)
        _, note, marker, *_ = endpoint.deliver.await_args.args
        reopened = Session(c.reopen(), c.ui["claude"].peer)
        with self.assertRaisesRegex(ValueError, "already attempted"):
            await exchange(reopened, permit, text, endpoint)
        base = dict(sessionId="s", isSidechain=False)
        start = dict(base, type="user", uuid="in", entrypoint="claude-vscode", turnOrigin="peer",
                     origin=dict(kind="peer", verifiedLocal=True, body=note))
        end = dict(base, type="assistant", uuid="out", parentUuid="in",
                   message=dict(model=permit.model, stop_reason="end_turn",
                                content=[dict(type="text", text=marker+"\nDONE fixture")]))
        first, last = [(json.dumps(row)+"\n").encode() for row in (start, end)]
        for data in (last, first, first+last[:-1]):
            endpoint.observe.return_value = peer_reply(data, dest, note, marker)
            with self.assertRaisesRegex(ValueError, "unverified reply"):
                await exchange(reopened, permit, text, endpoint, observe_only=True)
            self.assertIsNone(receipt(reopened, permit)["answered"])
            self.assertIsNone(c.host.status("one")["windows"][0]["actual"])
        endpoint.observe.return_value = peer_reply(first+last, dest, note, marker)
        reply = await exchange(reopened, permit, text, endpoint, observe_only=True)
        self.assertEqual(receipt(reopened, permit)["response"], digest(reply.text))
        self.assertEqual(self.pending_units("claude"), 3)
        endpoint.deliver.assert_awaited_once()

    def test_30_concurrent_review_ids_reserve_one_slot_for_one_subject(self):
        c = self.case
        start = Barrier(2)
        authors = (("codex", "gpt"),)

        def issue(actor):
            task = fixture.task_for("check-"+actor, stage="review")
            start.wait(timeout=5)
            return c.offer(task, actor, contributors=authors), task

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(issue, ("ag", "claude")))
        self.assertCountEqual([r["state"] for r, _ in results], ["reserved", "waiting"])
        (winner, task), = [(r, t) for r, t in results if r["state"] == "reserved"]
        self.assertEqual([r["reason"] for r, _ in results if r["state"] == "waiting"], ["same-subject"])
        self.assertEqual(self.pending_units("ag")+self.pending_units("claude"), 3)
        c.host = c.reopen()
        self.assertEqual(c.offer(task, winner["actor"], contributors=authors)["state"], "existing")
        c.complete(winner["actor"], task, "pass", authors)
        other = replace(task, operation="new-check", target="tree2")
        self.assertEqual(c.offer(other, contributors=authors)["state"], "reserved")


if __name__ == "__main__":
    unittest.main()
