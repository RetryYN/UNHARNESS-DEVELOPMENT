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
from unittest.mock import patch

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

    def test_a_check_whose_author_turns_out_to_be_its_reviewer_is_held(self):
        args = self.confirm("one")
        self.assertEqual(self.host.holds(), [])
        refusal = ValueError("reviewer not independent")
        with patch("gui_relay._check_reviewer", side_effect=refusal):
            self.assertEqual([row["reason"] for row in self.host.holds()], [f"no-receiver: {refusal}"])
            with self.assertRaisesRegex(ValueError, str(refusal)):
                self.source.receive(*args)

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


class Unreadable(Case):
    def setUp(self):
        super().setUp()
        for op in ("a", "c"):
            self.offer(op)

    def put(self, raw, op="b"):
        """Damage a record that the public operations saved."""
        with closing(sqlite3.connect(self.relay.path)) as db, db:
            db.execute("DROP TRIGGER IF EXISTS gui_delegation_receipt")
            self.assertEqual(db.execute("UPDATE gui_jobs SET data=? WHERE operation=?", (raw, op)).rowcount, 1)

    def raw(self, op="b"):
        with closing(sqlite3.connect(self.relay.path)) as db:
            return db.execute("SELECT data FROM gui_jobs WHERE operation=?", (op,)).fetchone()[0]

    def check(self, sessions, *, held=None):
        """Nobody loses `a` and `c`, and only the host may learn that anything is wrong with `b`."""
        kept = [dict(operation=op, generation=1, phase="offered") for op in ("a", "c")]
        for session in sessions:
            self.assertEqual([row for row in session.active() if row["operation"] != "b"], kept)
        self.assertEqual(self.other.active(), [])
        rows = self.host.holds()
        self.assertLessEqual({row["operation"] for row in rows}, {"b", "undecodable 62ff"})
        if held is not None:
            self.assertEqual(rows, [dict(operation="b", generation=1, reason=UNREADABLE)] if held else [])

    def test_status_requires_a_complete_assignment(self):
        self.offer("b")
        seq, = [m["seq"] for m in self.worker.listen() if m["operation"] == "b"]
        self.worker.ack(seq)
        original = self.raw()
        for value in (None, {}, "bad", []):
            job = json.loads(original)
            if value is None:
                del job["brief"]
            else:
                job["brief"] = value
            self.put(json.dumps(job))
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "incomplete assignment"):
                self.reopen().status("b")
            with self.assertRaisesRegex(ValueError, "incomplete assignment"):
                self.worker.view("b", 1)
            self.check([self.worker], held=True)
            self.assertNotIn("b", [row["operation"] for row in self.worker.active()])
            self.assertEqual(self.host.status("a")["phase"], "offered")
        self.put(original)
        self.assertEqual(self.host.status("b")["phase"], "acknowledged")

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
        for damage in ({}, [["ag"]], [["ag", None]]):
            self.put(json.dumps(dict(good, writers=damage)))
            self.check((self.source, self.worker), held=True)
        for damage in ({}, [{}], [dict(grant=[])]):
            self.put(json.dumps(dict(good, receipt_delegations=damage)))
            self.check((self.source, self.worker), held=True)
            self.assertNotIn("b", [row["operation"] for row in self.source.active()])  # Both lists agree.
        good["brief"] = []  # Any verifier of the host may stumble over such a field.
        self.put(json.dumps(good))
        with patch.object(self.host, "_verify", lambda job: job["brief"].get("question") == gui.BRIEF.question):
            self.check((self.source, self.worker), held=True)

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
        stub = SimpleNamespace(INVALID=(KeyError,), judge=lambda host: (None, {}))
        with patch.dict(sys.modules, development=stub):
            for judge, field, held in ((stub.judge, "brief", False), (lambda host: {}["brief"], "brief", True),
                                       (lambda host: {}["live"], None, False)):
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
        # A successor carries the authors of the earlier part. That is no damage.
        self.relay.offer(gui.task_for("next", target="part-b"), "claude", replace(
            gui.BRIEF, request="ask-b", remaining="rest-b", previous="b"))
        self.assertEqual(json.loads(self.raw("next"))["writers"], [["ag", "gemini"]])
        self.assertEqual(self.host.holds(), [])
        with closing(sqlite3.connect(self.relay.path)) as db, db:
            db.execute("DELETE FROM gui_jobs WHERE operation='next'")
        for field in good["stop"]:
            if field != "contributors":
                for stop in ({k: v for k, v in good["stop"].items() if k != field}, dict(good["stop"], **{field: {}})):
                    self.put(json.dumps(dict(good, stop=stop)))
                    self.check((self.source,), held=True)
        for deadline in (dict(), dict(deadline="soon")):
            good["brief"].pop("deadline", None)
            good["brief"].update(deadline)
            self.put(json.dumps(good))
            self.assertNotIn("b", [row["operation"] for row in self.source.active()])
            self.check((self.source,), held=True)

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
                    with self.assertRaisesRegex(error, "decoder bug"):
                        self.source.active()
                    rows = {row["operation"]: row["reason"] for row in self.host.holds()}
                    self.assertEqual(rows.pop(op), f"unchecked: {error.__name__}, reconcile the host's check "
                                                   "with the saved assignment")
                    self.assertEqual(rows, {} if op == "t" else dict(t="handoff"))

    def test_the_host_keeps_both_facts_when_a_damaged_record_meets_a_broken_check(self):
        self.offer("b")
        job = json.loads(self.raw())
        del job["expires"]
        self.put(json.dumps(job))

        def broken(job):
            if job["operation"] in ("b", "c"):
                raise RuntimeError("service bug")
            return True

        with patch.object(self.host, "_verify", broken):
            self.assertEqual([(row["operation"], row["reason"].split(":")[0]) for row in self.host.holds()],
                             [("b", "unreadable"), ("c", "unchecked")])
            with self.assertRaisesRegex(RuntimeError, "service bug"):  # Never an empty list for a broken check.
                self.source.active()

    def test_a_check_that_parses_a_missing_or_nested_value_stops_no_list(self):
        self.offer("b")
        good = json.loads(self.raw())
        good["brief"]["evidence"] = ["proof"]
        for damage, check in ((lambda job: job.pop("target"), lambda job: job["target"].encode()),
                              (lambda job: job["brief"].update(evidence={"base": "proof"}),
                               lambda job: job["brief"]["evidence"][0]),
                              (lambda job: job["brief"].update(evidence=[None]),
                               lambda job: [x.lower() for x in job["brief"]["evidence"]])):
            job = json.loads(json.dumps(good))
            damage(job)
            self.put(json.dumps(job))
            with patch.object(self.host, "_verify", lambda job: check(job) is not None):
                self.check((self.source, self.worker), held=True)

    def test_an_undecodable_key_hides_no_other_work(self):
        self.offer("b")
        good = json.loads(self.raw())
        for data in (json.dumps(good), "{"):
            self.put(data)
            with closing(sqlite3.connect(self.relay.path)) as db, db:
                db.execute("UPDATE gui_jobs SET operation=CAST(x'62ff' AS TEXT) WHERE booking=?", (good["booking"],))
            self.check((self.source, self.worker))
            row, = self.host.holds()
            self.assertEqual(row, dict(operation="undecodable 62ff", generation=1, reason=UNREADABLE))
            self.assertEqual(self.dump_keys(), ["a", "c", "62FF"])
            with closing(sqlite3.connect(self.relay.path)) as db, db:
                db.execute("UPDATE gui_jobs SET operation='b' WHERE booking=?", (good["booking"],))

    def test_work_lost_to_a_damaged_connection_is_held(self):
        started = self.offer("b")
        self.relay.take("ag", started)
        with closing(sqlite3.connect(self.relay.path)) as db, db:
            db.execute("UPDATE gui_peers SET route=CAST(x'ff' AS TEXT) WHERE actor='ag'")
        self.assertEqual(self.worker.active(), [])
        self.assertEqual({row["operation"]: row["reason"] for row in self.host.holds()},
                         dict.fromkeys("abc", "disconnected"))

    def dump_keys(self):
        """A display repairs nothing."""
        with closing(sqlite3.connect(self.relay.path)) as db:
            return [key for key, in db.execute("""SELECT CASE WHEN hex(operation)='62FF' THEN hex(operation)
                ELSE operation END AS name FROM gui_jobs ORDER BY length(name),name""")]

    def test_the_text_encoding_of_the_ledger_does_not_matter(self):
        self.offer("b")
        with closing(sqlite3.connect(self.relay.path)) as db:
            script = "\n".join(db.iterdump())
        wide = self.relay.path.with_suffix(".wide")
        with closing(sqlite3.connect(wide)) as db:
            db.execute("PRAGMA encoding='UTF-16le'")
            db.executescript(script)
        self.host.path = wide
        self.assertEqual(len(self.source.active()), 3)
        self.assertEqual(self.host.holds(), [])
        self.assertEqual(self.host.status("b")["phase"], "offered")

    def test_a_failing_database_is_never_taken_for_a_damaged_record(self):
        self.offer("b")
        job = json.loads(self.raw())
        del job["expires"]
        self.put(json.dumps(job))
        for error in (sqlite3.OperationalError("database is locked"), sqlite3.DatabaseError("malformed")):
            for failing, read in (("a", self.host.holds), ("c", self.source.active)):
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
