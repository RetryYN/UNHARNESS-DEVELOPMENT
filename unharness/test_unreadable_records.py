"""Lists that survive one unreadable record, and results nobody can collect. Disposable ledgers only."""
from contextlib import closing
from dataclasses import replace
from itertools import product
import json
import shutil
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from gui_relay import Peer, ReceiptDelegation, Session
from gui_stdio import attach, binding
import test_gui_relay as gui

UNREADABLE = "unreadable: reconcile the saved assignment"


class Case(unittest.TestCase):
    def setUp(self):
        self.relay = gui.Relay()
        self.addCleanup(self.relay.doCleanups)
        self.relay.setUp()
        self.approved = set()
        self.host = self.relay.host = self.reopen()
        self.source, self.worker, self.other = (
            Session(self.host, self.relay.ui[name].peer) for name in ("codex", "ag", "claude"))

    def reopen(self):
        return self.relay.reopen(verify_receipt_delegation=self.approved.__contains__)

    def offer(self, op, actor="ag"):
        task = gui.task_for(op, target="tree-" + op)
        self.relay.offer(task, actor, replace(gui.BRIEF, request="ask-" + op, remaining=op))
        return task

    def confirm(self, op, worker=None):
        task = self.offer(op)
        run, proof = self.relay.take("ag", task), "proof-" + op
        self.worker.report(op, 1, run, "done", proof)
        self.host.confirm(op, 1, target=task.target, run=run, evidence=proof, decision="done",
                          observed=("ag", "gemini"), actuals={replace(gui.WEEK, source="ag"): 2})
        return op, 1, run, proof

    def rebind(self, name, epoch):
        return self.host.bind(Peer(name, epoch), gui.candidate(name, gui.TASK).route, gui.ACTORS[name][1], 610)

    def grant(self, args, recipient, approval, expires=90):
        op, generation, run, proof = args
        grant = ReceiptDelegation(self.host.ids, "ask-" + op, "codex", op, generation, "tree-" + op, run, proof,
                                  recipient, "owner", approval, expires)
        self.approved.add(grant)
        self.host.delegate_receipt(grant)
        return grant

    def put(self, raw, op="b"):
        """Damage a record that the public operations saved."""
        with closing(sqlite3.connect(self.relay.path)) as db, db:
            db.execute("DROP TRIGGER IF EXISTS gui_delegation_receipt")
            self.assertEqual(db.execute("UPDATE gui_jobs SET data=? WHERE operation=?", (raw, op)).rowcount, 1)

    def raw(self, op="b"):
        with closing(sqlite3.connect(self.relay.path)) as db:
            return db.execute("SELECT data FROM gui_jobs WHERE operation=?", (op,)).fetchone()[0]

    def dump(self):
        with closing(sqlite3.connect(self.relay.path)) as db:
            return list(db.iterdump())


class Uncollectable(Case):
    def test_a_result_is_held_while_its_source_is_away(self):
        args = self.confirm("one")
        self.assertEqual(self.host.holds(), [])
        before = self.dump()
        self.relay.now = 610  # Every lease ends.
        row = dict(operation="one", generation=1, reason="no-receiver: inactive connection")
        self.assertEqual(self.host.holds(), [row])
        self.relay.now = 11
        self.assertEqual(self.host.holds(), [])
        self.assertEqual(self.dump(), before)
        self.host.revoke(self.source.peer)
        self.assertEqual(self.host.holds(), [row])
        again = self.rebind("codex", 2)
        self.assertEqual(self.host.holds(), [])
        self.assertEqual(again.receive(*args), "done")
        self.host.revoke(again.peer)
        self.assertEqual(self.host.holds(), [])

    def test_a_result_the_host_has_not_confirmed_is_not_waiting_for_its_source(self):
        run = self.relay.take("ag", self.offer("one"))
        self.host.revoke(self.source.peer)
        self.assertEqual(self.host.holds(), [])
        self.worker.report("one", 1, run, "done", "proof-one")
        self.assertEqual(self.host.holds(), [])

    def test_the_delegation_tells_why_nobody_can_collect(self):
        args = self.confirm("one")
        grant = self.grant(args, self.other.peer, "approval-1")
        self.host.revoke(self.source.peer)
        self.assertEqual(self.host.holds(), [])  # The recipient alone is enough.
        self.rebind("codex", 2)

        def reasons():
            return [row["reason"] for row in self.host.holds()]

        self.approved.clear()
        self.assertEqual(reasons(), ["no-receiver: unverified receipt delegation"])
        self.approved.add(grant)
        self.relay.now = 90
        self.assertEqual(reasons(), ["no-receiver: expired receipt delegation"])
        self.relay.now = 10  # Set back to before the grant.
        self.assertEqual(reasons(), ["no-receiver: receipt delegation not yet active"])
        self.relay.now = 11
        self.assertEqual(reasons(), [])
        self.host.revoke_receipt(grant)
        self.assertEqual(reasons(), ["no-receiver: revoked receipt delegation"])

    def test_held_exactly_when_every_connection_is_refused(self):
        """Compare with `receive` itself, called on every connection that ever existed."""
        args = self.confirm("one")
        saved = self.relay.path.with_suffix(".saved")
        shutil.copyfile(self.relay.path, saved)
        outcomes = []
        for source, worker, recipient, delegation in product(
                ("same", "revoked", "new"), ("same", "new"), ("same", "revoked", "new"),
                ("none", "valid", "revoked", "expired", "unapproved", "reissued")):
            with self.subTest(source=source, worker=worker, recipient=recipient, delegation=delegation):
                shutil.copyfile(saved, self.relay.path)
                self.approved.clear()
                self.relay.now = 11
                if delegation != "none":
                    grant = self.grant(args, self.other.peer, "approval-1", 20 if delegation == "expired" else 90)
                    if delegation in ("revoked", "reissued"):
                        self.host.revoke_receipt(grant)
                peers = {"codex": 1, "ag": 1, "claude": 1}
                for name, state in (("codex", source), ("ag", worker), ("claude", recipient)):
                    if state != "same":
                        self.host.revoke(Peer(name, 1))
                    if state == "new":
                        peers[name] = 2
                        self.rebind(name, 2)
                if worker == "new":
                    self.host.reconnect(Peer("ag", 2), *args[:3], evidence="observer")
                if delegation == "unapproved":
                    self.approved.clear()
                if delegation == "reissued" and recipient != "revoked":
                    self.grant(args, Peer("claude", peers["claude"]), "approval-2")
                self.relay.now = 30
                before = self.dump()
                held = self.host.holds()
                self.assertEqual(self.dump(), before)
                received = []
                for name, epoch in product(peers, (1, 2)):
                    try:
                        received.append(Session(self.host, Peer(name, epoch)).receive(*args))
                    except ValueError:
                        pass
                self.assertEqual([row["operation"] for row in held], [] if received else ["one"])
                outcomes.append(bool(received))
        self.assertEqual((outcomes.count(True), outcomes.count(False)), (30, 78))

    def refused(self, *args):
        """What `receive` tells every connection. Empty if one of them is served."""
        reasons = {}
        for name, session in self.relay.ui.items():
            try:
                session.receive(*args)
            except ValueError as exc:
                reasons[name] = str(exc)
            else:
                return {}
        return reasons

    def review(self, op):
        """`claude` passes the work of `ag`, and the source has not collected the verdict."""
        task = gui.task_for(op, "review", "tree-work")
        authors = dict(contributors=(("ag", "gemini"),))
        self.relay.offer(task, "claude", replace(gui.BRIEF, request="ask-review", remaining=op), **authors)
        run = self.relay.take("claude", task)
        self.other.report(op, 1, run, "pass", "proof-" + op)
        self.host.confirm(op, 1, target=task.target, run=run, evidence="proof-" + op, decision="pass", blind=True,
                          observed=("claude", "claude"), actuals={replace(gui.WEEK, source="claude"): 2}, **authors)
        return op, 1, run, "proof-" + op

    def test_a_review_that_lost_its_independence_is_held(self):
        self.source.receive(*self.confirm("work"))
        reviews = [self.review(op) for op in ("first", "second")]
        self.assertEqual(self.host.holds(), [])
        late = gui.task_for("late", target="tree-late")  # Only the request connects it to both reviews.
        self.relay.offer(late, "claude", replace(gui.BRIEF, request="ask-review", remaining="late"))
        run = self.relay.take("claude", late)
        before = self.dump()
        self.assertEqual([row["reason"] for row in self.host.holds()], ["no-receiver: unconfirmed-authors"] * 2)
        self.assertEqual(self.dump(), before)
        self.other.report("late", 1, run, "done", "proof-late")
        self.host.confirm("late", 1, target=late.target, run=run, evidence="proof-late", decision="done",
                          observed=("claude", "claude"), actuals={replace(gui.WEEK, source="claude"): 2})
        self.source.receive("late", 1, run, "proof-late")
        before = self.dump()
        self.assertEqual(self.host.holds(), [
            dict(operation=op, generation=1, reason="no-receiver: reviewer not independent")
            for op in ("first", "second")])
        self.assertEqual(self.dump(), before)
        for args in reviews:
            self.assertEqual(self.refused(*args)["codex"], "reviewer not independent")

    def test_a_review_is_held_while_another_damaged_record_hides_its_authors(self):
        self.source.receive(*self.confirm("work"))
        args = self.review("check")
        good = self.raw("work")
        for raw in ("{", "{}", b"\xff", None):
            with self.subTest(raw=raw):
                self.put(raw or "{}", "work")
                if raw is None:  # Text that SQLite itself cannot decode.
                    with closing(sqlite3.connect(self.relay.path)) as db, db:
                        db.execute("UPDATE gui_jobs SET data=CAST(x'22ff22' AS TEXT) WHERE operation='work'")
                row, = [row for row in self.host.holds() if row["operation"] == "check"]
                self.assertRegex(row["reason"], "^no-receiver: .")
                with self.assertRaises((ValueError, KeyError)):
                    self.source.receive(*args)
        self.put(good, "work")
        self.assertEqual(self.host.holds(), [])

    def test_a_broken_delegation_check_is_no_refusal(self):
        """Its exception reaches the host as the same one that `receive` raises. A refusal stays a refusal."""
        args = self.confirm("one")
        self.grant(args, self.other.peer, "approval-1")
        for error in (ValueError("bug"), TypeError("bug"), KeyError("bug"), AttributeError("bug"),
                      RecursionError("bug"), RuntimeError("bug"), sqlite3.OperationalError("bug")):
            def broken(grant):
                raise error
            with self.subTest(error=error), patch.object(self.host, "_verify_receipt_delegation", broken):
                for read in (self.host.holds, lambda: self.other.receive(*args)):
                    with self.assertRaises(type(error)) as caught:
                        read()
                    self.assertIs(caught.exception, error)

        def unavailable(grant):
            raise OSError("evidence store")
        for check in (unavailable, lambda grant: False, lambda grant: 1, None):
            with self.subTest(check=check), patch.object(self.host, "_verify_receipt_delegation", check):
                self.assertEqual([row["reason"] for row in self.host.holds()],
                                 ["no-receiver: unverified receipt delegation"])


class Unreadable(Case):
    def setUp(self):
        super().setUp()
        for op in ("a", "c"):
            self.offer(op)

    def check(self, sessions, *, held=None):
        """Nobody loses `a` and `c`, and only the host may learn that anything is wrong with `b`."""
        kept = [dict(operation=op, generation=1, phase="offered") for op in ("a", "c")]
        for session in sessions:
            self.assertEqual([row for row in session.active() if row["operation"] != "b"], kept)
        self.assertEqual(self.other.active(), [])
        rows = self.host.holds()
        self.assertLessEqual({row["operation"] for row in rows}, {"b"})
        if held is not None:
            self.assertEqual(rows, [dict(operation="b", generation=1, reason=UNREADABLE)] if held else [])

    def test_any_missing_or_replaced_field_hides_no_other_work(self):
        """Every field, in each phase that reads different ones, also through the live stdio binding."""
        task = self.offer("b")
        stages = [self.raw()]
        run = self.relay.take("ag", task)
        stages.append(self.raw())
        self.worker.report("b", 1, run, "done", "proof-b")
        self.host.confirm("b", 1, target=task.target, run=run, evidence="proof-b", decision="done",
                          observed=("ag", "gemini"), actuals={replace(gui.WEEK, source="ag"): 2})
        stages.append(self.raw())
        self.grant(("b", 1, run, "proof-b"), self.other.peer, "approval-b")
        stages.append(self.raw())
        bound = []
        for session in (self.source, self.worker):
            path = self.relay.path.with_suffix("." + session.peer.actor)
            path.write_text(json.dumps(binding(session, [(op, 1) for op in "abc"])), encoding="ascii")
            bound.append(attach(path))
            bound[-1].host.clock = self.host.clock
        for raw in stages:
            good = json.loads(raw)
            for field in good:
                for value in (..., None, {}, "x", 2**70, [{}]):
                    with self.subTest(phase=good["phase"], field=field, value=value):
                        job = dict(good, **{field: value})
                        if value is ...:
                            del job[field]
                        self.put(json.dumps(job))
                        self.check((self.source, self.worker, *bound) if value is ... else
                                   (self.source, self.worker))
                        # An operation that a peer loses without a word must never be missing here as well.
                        lost = any("b" not in [row["operation"] for row in session.active()]
                                   for session in (self.source, self.worker))
                        if lost and value != "x":  # Another name may be right: `b` is then just not theirs.
                            self.check((), held=True)

    def test_the_host_learns_which_record_to_reconcile(self):
        self.confirm("b")
        good = json.loads(self.raw())
        broken = ["{", "[]", "null", "7", "", "[" * 200_000, b"\xff", None]
        broken += [json.dumps({k: v for k, v in good.items() if k != field})
                   for field in ("operation", "generation", "phase", "source", "run", "decision")]
        broken += [json.dumps(dict(good, **change)) for change in (
            dict(phase="paused"), dict(generation=2), dict(generation=True), dict(operation="a"),
            dict(source={}), dict(source="\ud800"), dict(receipt_delegations=[{}]), dict(receipt_delegations="x"))]
        for raw in broken:
            with self.subTest(raw=str(raw)[:60]):
                self.put(raw)
                self.check((self.source, self.worker), held=True)
        with closing(sqlite3.connect(self.relay.path)) as db, db:
            db.execute("UPDATE gui_jobs SET data=CAST(x'22ff22' AS TEXT) WHERE operation='b'")
        self.check((self.source, self.worker), held=True)
        self.put(json.dumps(good))
        self.check((self.source, self.worker), held=False)
        good["brief"] = []  # Any verifier of the host may stumble over such a field.
        self.put(json.dumps(good))
        with patch.object(self.host, "_verify", lambda job: job["brief"].get("question") == gui.BRIEF.question):
            self.check((self.source, self.worker), held=True)

    def test_a_damaged_delegation_or_decision_is_named(self):
        args = self.confirm("b")
        plain = json.loads(self.raw())
        self.grant(args, self.other.peer, "approval-b")
        good = json.loads(self.raw())
        self.check((self.source,), held=False)
        rows = [dict(good, receipt_delegations=value) for value in ({}, [], None, "x", 7, [7], [{}], [None])]

        def damage(path, *values):
            for value in values:
                job = json.loads(json.dumps(good))
                *parents, last = path
                place = job
                for name in parents:
                    place = place[name]
                if value is ...:
                    del place[last]
                else:
                    place[last] = value
                rows.append(job)

        entry = "receipt_delegations", 0
        for name in good["receipt_delegations"][0]["grant"]:
            damage((*entry, "grant", name), ..., None, [], {}, True)
        damage((*entry, "grant", "scope"), "abc", ["a", 7, "c"])
        damage((*entry, "grant", "extra"), "x")
        for name, values in (("actor", (..., None, [], 7)), ("epoch", (..., None, "1", True, 2**70)),
                             ("extra", ("x",))):
            damage((*entry, "grant", "recipient", name), *values)
        damage((*entry, "granted"), ..., None, "1", [], -1, True)
        damage((*entry, "revoked"), None, "1", [])
        for name in ("confirmed", "submitted", "started", "acknowledged"):
            damage((name,), ..., None, "1", [], True, -1)
        for name in ("declared", "withdrawn", "successor"):  # Optional, but not of any type.
            damage((name,), 7, None)
        rows += [{k: v for k, v in job.items() if k != "confirmed"} for job in (plain, good)]
        for job in rows:
            with self.subTest(job={k: v for k, v in job.items() if good.get(k) != v}):
                self.put(json.dumps(job))
                self.check((self.source, self.worker), held=True)

    def test_an_older_record_without_optional_fields_is_not_damaged(self):
        self.confirm("b")
        job = json.loads(self.raw())
        del job["declared"], job["auxiliary"], job["brief"]["evidence"], job["brief"]["previous"]
        self.put(json.dumps(job))
        self.check((self.source, self.worker), held=False)

    def test_a_recipient_or_epoch_that_sqlite_cannot_bind_is_a_damaged_record(self):
        self.offer("b")
        started = json.loads(self.raw())
        for change in (dict(actor={}), dict(actor=None), dict(epoch=[]), dict(epoch=2**70), dict(epoch="1")):
            with self.subTest(change=change):
                self.put(json.dumps(dict(started, **change)))
                self.check((self.source, self.worker), held=True)
        self.put(json.dumps(started))
        args = "b", 1, self.relay.take("ag", gui.task_for("b", target="tree-b")), "proof-b"
        self.worker.report(*args[:3], "done", args[3])
        self.host.confirm("b", 1, target="tree-b", run=args[2], evidence=args[3], decision="done",
                          observed=("ag", "gemini"), actuals={replace(gui.WEEK, source="ag"): 2})
        self.grant(args, self.other.peer, "approval-b")
        confirmed = json.loads(self.raw())
        self.host._verify_receipt_delegation = lambda grant: True
        for actor in ({}, [], None, 7):
            with self.subTest(recipient=actor):
                confirmed["receipt_delegations"][-1]["grant"]["recipient"]["actor"] = actor
                self.put(json.dumps(confirmed))
                self.check((self.source, self.worker), held=True)

    def test_a_finished_record_that_blocks_the_development_judgment_is_named(self):
        args = self.confirm("b")
        self.source.receive(*args)
        good = json.loads(self.raw())
        self.host._control = "control"
        stub = SimpleNamespace(INVALID=(KeyError,), judge=lambda host, **rows: (None, {}))
        with patch.dict(sys.modules, development=stub):
            for judge, field, held in ((stub.judge, "brief", False), (lambda host, **rows: {}["brief"], "brief", True),
                                       (lambda host, **rows: {}["live"], None, False)):
                with self.subTest(field=field, held=held):
                    stub.judge = judge
                    self.put(json.dumps({k: v for k, v in good.items() if k != field}))
                    self.check((self.source,), held=held)

    def test_a_stopped_record_is_listed_whole_or_not_at_all(self):
        task = self.offer("b")
        run = self.relay.take("ag", task)
        self.host.record_stop("b", 1, target=task.target, run=run, observed=("ag", "gemini"), reason="limit",
                              evidence="stop-b", checkpoint="part-b", remaining="rest-b", contributors=(),
                              actuals={replace(gui.WEEK, source="ag"): 2}, terminated=True,
                              children_terminated=True, edits_saved=True)
        good = json.loads(self.raw())
        self.assertIn(dict(operation="b", generation=1, phase="stopped", resume="handoff"), self.source.active())
        for deadline in (dict(), dict(deadline="soon")):
            good["brief"].pop("deadline", None)
            good["brief"].update(deadline)
            self.put(json.dumps(good))
            self.assertNotIn("b", [row["operation"] for row in self.source.active()])
            self.check((self.source,), held=True)

    def test_a_lease_that_ends_at_a_damaged_record_is_still_refused(self):
        self.offer("b")
        job = json.loads(self.raw())
        del job["target"]
        self.put(json.dumps(job))

        def verify(job):
            if job["operation"] == "b":
                self.relay.now = 610
            return job["target"]

        with closing(sqlite3.connect(self.relay.path)) as db, db:
            db.execute("DELETE FROM gui_jobs WHERE operation='c'")  # Nothing after it would notice.
        with patch.object(self.host, "_verify", verify):
            with self.assertRaisesRegex(ValueError, "^inactive connection$") as caught:
                self.source.active()
        self.assertIsNone(caught.exception.__context__)  # Not even the trace tells more.

    def test_a_broken_verifier_is_not_taken_for_a_damaged_record(self):
        """In every phase, or a peer would read an empty list as no work left."""
        task = self.offer("b")
        args = {"b": ("b", 1, self.relay.take("ag", task), "proof-b"), "r": self.confirm("r"), "s": self.confirm("s")}
        self.grant(args["r"], self.other.peer, "approval-r")
        stopped = self.offer("t")
        self.host.record_stop("t", 1, target=stopped.target, run=self.relay.take("ag", stopped),
                              observed=("ag", "gemini"), reason="limit", evidence="stop-t", checkpoint="part-t",
                              remaining="rest-t", contributors=(), actuals={replace(gui.WEEK, source="ag"): 2},
                              terminated=True, children_terminated=True, edits_saved=True)
        phases = {row["operation"]: row["phase"] for row in self.source.active()}
        self.assertEqual(phases, dict(a="offered", b="started", c="offered", r="confirmed", s="confirmed",
                                      t="stopped"))
        for op in phases:
            for error in (ValueError, TypeError, KeyError, AttributeError, RecursionError):
                def broken(job):
                    if job["operation"] == op:
                        raise error("decoder bug")
                    return True
                with self.subTest(op=op, error=error), patch.object(self.host, "_verify", broken):
                    for read in (self.host.holds, self.source.active):
                        with self.assertRaisesRegex(error, "decoder bug"):
                            read()

    def test_a_broken_verifier_shows_through_a_damaged_record(self):
        """The list goes on only if the damage alone made the check fail."""
        self.offer("b")
        good = json.loads(self.raw())
        for field in ("expires", "target", "brief", "source", "phase", "writers"):
            self.put(json.dumps({k: v for k, v in good.items() if k != field}))
            for error in (ValueError, TypeError, KeyError, AttributeError, RecursionError, RuntimeError):
                def broken(job):
                    if job["operation"] == "b":
                        raise error("decoder bug")
                    return True
                with self.subTest(field=field, error=error), patch.object(self.host, "_verify", broken):
                    with self.assertRaisesRegex(error, "decoder bug"):
                        self.host.holds()
                    if field != "source":  # Otherwise nobody can tell that the work is theirs.
                        with self.assertRaisesRegex(error, "decoder bug") as caught:
                            self.source.active()
                        self.assertIsNone(caught.exception.__context__)
                    self.assertEqual(self.other.active(), [])
            for check in (lambda job: job["brief"]["question"] and job["target"] and job["expires"] > 0,
                          lambda job: False, Mock(side_effect=OSError)):
                with self.subTest(field=field, check=check), patch.object(
                        self.host, "_verify", lambda job: job["operation"] != "b" or check(job)):
                    self.check((self.source, self.worker), held=True)

    def test_a_failing_database_is_never_taken_for_a_damaged_record(self):
        self.offer("b")
        job = json.loads(self.raw())
        del job["expires"]
        self.put(json.dumps(job))
        for error in (sqlite3.OperationalError("database is locked"), sqlite3.DatabaseError("malformed")):
            for failing, read in (("a", self.host.holds), ("a", self.source.active), ("b", self.source.active)):
                def verify(job):
                    if job["operation"] == failing:
                        raise error
                    return True
                with patch.object(self.host, "_verify", verify), self.assertRaises(sqlite3.Error):
                    read()
        with closing(sqlite3.connect(self.relay.path)) as db, db:
            db.execute("ALTER TABLE gui_peers RENAME TO gone")
        for read in (self.host.holds, self.source.active):
            with self.assertRaises(sqlite3.Error):
                read()


if __name__ == "__main__":
    unittest.main()
