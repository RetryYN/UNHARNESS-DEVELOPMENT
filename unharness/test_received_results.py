"""Find received results after a reconnect. Every record comes from the public operations of a disposable ledger."""
import asyncio
from contextlib import closing
from dataclasses import replace
import json
import sqlite3
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import patch

from allowance import Ledger
from gui_relay import Peer, ReceiptDelegation, Session, Supervisor
from gui_stdio import attach, binding, server
import test_gui_relay as gui


class ReceivedResults(unittest.TestCase):
    def setUp(self):
        self.relay = gui.Relay()
        self.addCleanup(self.relay.doCleanups)
        self.relay.setUp()
        self.approved = set()
        self.relay.host = self.host = self.relay.reopen(verify_receipt_delegation=self.approved.__contains__)
        self.source, self.worker, self.other = (
            Session(self.host, self.relay.ui[name].peer) for name in ("codex", "ag", "claude"))
        self.relay.source = self.source

    def finish(self, op, *, receive=True, grant=False, decision="done"):
        """One job from request to receipt."""
        stage, authors = ("research", None) if decision == "done" else ("review", (("claude", "claude"),))
        task = gui.task_for(op, stage, target="tree-" + op)
        self.relay.offer(task, brief=replace(gui.BRIEF, request="ask-" + op, remaining=op), contributors=authors)
        run = self.relay.take("ag", task)
        proof = "proof-" + op
        self.worker.report(op, 1, run, decision, proof)
        self.host.confirm(op, 1, target=task.target, run=run, evidence=proof, decision=decision,
                          observed=("ag", "gemini"), contributors=authors, blind=True,
                          actuals={replace(gui.WEEK, source="ag"): 2})
        if grant:
            grant = ReceiptDelegation(self.host.ids, "ask-" + op, "codex", op, 1, task.target, run, proof,
                                      self.other.peer, "owner", "approval-" + op, 90)
            self.approved.add(grant)
            self.host.delegate_receipt(grant)
        if receive:
            (self.other if grant else self.source).receive(op, 1, run, proof)
        return dict(operation=op, generation=1, state="received", target=task.target, purpose=task.purpose,
                    decision=decision, run=run, evidence=proof, receiver="claude" if grant else "codex",
                    received=self.relay.now), grant

    def rebind(self, name, epoch=2, **kw):
        host = self.relay.reopen(verify_receipt_delegation=self.approved.__contains__)
        return host.bind(Peer(name, epoch), gui.candidate(name, gui.TASK).route, gui.ACTORS[name][1], 610, **kw)

    def dump(self):
        with closing(sqlite3.connect(self.relay.path)) as db:
            return list(db.iterdump())

    def write(self, sql, *args):
        """Damage a record that the public operations saved. Real damage fires no trigger."""
        with closing(sqlite3.connect(self.relay.path)) as db, db:
            db.execute("DROP TRIGGER IF EXISTS gui_delegation_receipt")
            self.assertEqual(db.execute(sql, args).rowcount, 1)

    def change(self, op, **fields):
        job = self.host.status(op)
        del job["windows"]
        job.update(fields)
        self.write("UPDATE gui_jobs SET data=? WHERE operation=?",
                   json.dumps({k: v for k, v in job.items() if v is not ...}), op)

    def test_a_new_connection_of_the_source_finds_what_was_received(self):
        entries = [self.finish(op, decision=decision)[0]
                   for op, decision in (("one", "done"), ("two", "fail"), ("zoo", "pass"))]
        self.finish("open", receive=False)
        self.relay.offer(gui.task_for("waiting", target="t3"), brief=replace(gui.BRIEF, remaining="waiting"))
        again = self.rebind("codex")
        before = self.dump()
        self.assertEqual(again.received(), entries)
        self.assertEqual({job["operation"] for job in again.active()}, {"open", "waiting"})
        for entry in entries:
            self.assertEqual(again.view(entry["operation"], 1)["decision"], entry["decision"])
            self.assertEqual(again.receive(*(entry[k] for k in ("operation", "generation", "run", "evidence"))),
                             entry["decision"])
        self.assertEqual(self.dump(), before)
        with self.assertRaisesRegex(ValueError, "inactive connection"):
            self.source.received()

    def test_a_worker_finds_it_only_on_the_connection_that_did_it(self):
        entry, _ = self.finish("one")
        self.assertEqual(self.worker.received(), [entry])
        self.assertEqual(self.other.received(), [])
        again = self.rebind("ag")
        with self.assertRaises(ValueError):
            again.view("one", 1)
        self.assertEqual(again.received(), [])

    def test_another_tenant_contract_or_project_sees_nothing(self):
        self.finish("one")
        for index in range(3):
            ids = list(self.host.ids)
            ids[index] = "elsewhere"
            host = Supervisor(Ledger(self.relay.path), *ids, verify=lambda job: True, clock=lambda: self.relay.now)
            outsider = host.bind(Peer("codex", 1), gui.candidate("codex", gui.TASK).route, "gpt", 610)
            with self.subTest(index=index):
                self.assertEqual(outsider.received(), [])

    def test_the_same_id_in_another_project_changes_nothing(self):
        entry, _ = self.finish("one")
        self.finish("open", receive=False)
        for op in ("one", "open"):
            self.write("""INSERT INTO gui_jobs SELECT 'elsewhere',operation,2,'other-'||booking,data
                FROM gui_jobs WHERE operation=?""", op)
        self.write("INSERT INTO gui_mail VALUES(NULL,'elsewhere','open',1,'codex','ag','received','proof-open',NULL)")
        for session in (self.source, self.worker):
            self.assertEqual(session.received(), [entry])

    def test_neither_the_source_nor_the_worker_can_be_the_delegate(self):
        _, grant = self.finish("one", receive=False, grant=True)
        self.host.revoke_receipt(grant)
        for peer in (self.source.peer, self.worker.peer):
            other = replace(grant, recipient=peer, approval="approval-" + peer.actor)
            self.approved.add(other)
            with self.assertRaisesRegex(ValueError, "unrelated receipt delegation"):
                self.host.delegate_receipt(other)

    def test_a_replaced_generation_and_its_worker_stay_out(self):
        self.relay.offer()
        self.relay.offer(actor="claude", switch=gui.Transfer(1, "limit", "unstarted", "rest"))
        self.relay.complete("claude", self.relay.job, "done", generation=2)
        self.assertEqual([(r["generation"], r["state"]) for r in self.source.received()], [(2, "received")])
        self.assertEqual(self.worker.received(), [])

    def test_a_delegated_receipt_follows_the_delegation(self):
        entry, grant = self.finish("one", grant=True)
        self.assertEqual(self.source.received(), [entry])
        self.assertEqual(self.other.received(), [entry])
        self.assertEqual(self.rebind("codex").received(), [entry])
        self.approved.clear()
        self.assertEqual(self.other.received(), [])
        self.approved.add(grant)
        self.relay.now = grant.expires
        self.assertEqual(self.other.received(), [])
        self.relay.now = 11
        self.assertEqual(self.other.received(), [entry])
        again = self.rebind("claude")
        self.assertEqual(again.received(), [])
        with self.assertRaises(ValueError):
            again.receive("one", 1, entry["run"], entry["evidence"])

    def test_a_revoked_delegation_hides_the_result_from_its_receiver_only(self):
        entry, grant = self.finish("one", grant=True)
        self.host.revoke_receipt(grant)
        self.assertEqual(self.other.received(), [])
        self.assertEqual(self.rebind("codex").received(), [entry])

    def test_a_delegate_needs_the_receipt_of_this_very_grant(self):
        self.finish("one", grant=True)
        self.change("one", receipt=dict(actor="claude", epoch=1, approval="another"))
        self.assertEqual(self.other.received(), [])
        self.assertEqual(self.source.received(), [dict(operation="one", generation=1, state="unknown")])

    def test_host_permission_is_checked_for_each_result(self):
        entries = {op: self.finish(op, grant=op == "two")[0] for op in ("one", "two")}
        path = self.relay.path.with_suffix(".json")
        config = binding(self.source, [("one", 1)])
        path.write_text(json.dumps(config), encoding="ascii")
        bound = attach(path)
        bound.host.clock = self.host.clock
        self.assertEqual(bound.received(), [entries["one"]])
        path.write_text(json.dumps(dict(config, grants={})), encoding="ascii")
        self.assertEqual(bound.received(), [])
        self.relay.current = False
        self.assertEqual((self.source.received(), self.other.received()), ([], []))

    def test_an_unverifiable_receipt_is_unknown_and_hides_no_other(self):
        kept, _ = self.finish("kept")
        self.finish("one")
        saved = self.host.status("one")
        del saved["windows"]
        unknown = dict(operation="one", generation=1, state="unknown")
        for fields in (dict(decision="pass"), dict(decision=...), dict(decision="pass", report="pass"),
                       dict(report=...), dict(received="11"), dict(received=True), dict(received=-1),
                       dict(received=...), dict(run=["x"]), dict(run=...), dict(submission="other"),
                       dict(submission={}), dict(phase="confirmed"), dict(phase=...),
                       dict(receipt=dict(actor="claude", epoch=1, approval="a")),
                       dict(receipt_delegations=[{}]), dict(receipt_delegations="x"), dict(actor="claude")):
            with self.subTest(fields=fields):
                self.change("one", **fields)
                self.assertEqual(self.source.received(), [kept, unknown])
                self.assertEqual(self.other.received(), [])
            self.write("UPDATE gui_jobs SET data=? WHERE operation='one'", json.dumps(saved))
        for sql in ("UPDATE gui_mail SET item='other' WHERE operation='one' AND kind='received'",
                    "UPDATE gui_mail SET sender='claude' WHERE operation='one' AND kind='received'",
                    "UPDATE gui_mail SET recipient='claude' WHERE operation='one' AND kind='received'",
                    "INSERT INTO gui_mail VALUES(NULL,?,'one',1,'claude','ag','received','proof-one',NULL)",
                    "DELETE FROM gui_mail WHERE operation='one' AND kind='received'"):
            with self.subTest(sql=sql):
                self.write(sql, *[self.host.scope] * sql.count("?"))
                self.assertEqual(self.source.received(), [kept, unknown])
                self.assertEqual(self.other.received(), [])
                with closing(sqlite3.connect(self.relay.path)) as db, db:
                    db.execute("DELETE FROM gui_mail WHERE operation='one' AND kind='received'")
                    db.execute("INSERT INTO gui_mail VALUES(NULL,?,'one',1,'codex','ag','received','proof-one',NULL)",
                               (self.host.scope,))
                self.assertEqual(len(self.source.received()), 2)
                self.assertEqual(self.source.received()[1]["state"], "received")

    def test_a_damaged_run_time_or_booking_is_not_shown_as_received(self):
        for grant in (False, True):
            op = "granted" if grant else "one"
            entry, _ = self.finish(op, grant=grant)
            saved = self.host.status(op)
            del saved["windows"]
            damage = [dict(run="broken"), dict(run=entry["run"][:-1]), dict(run=entry["run"] + "0"),
                      dict(run=entry["run"].upper().replace("0", "A")), dict(received=0), dict(received=10),
                      dict(received=12), dict(received=2**62), dict(received=11.0),
                      dict(confirmed=12), dict(confirmed=...), dict(confirmed="11"), dict(confirmed=True),
                      dict(booking=...), dict(booking="other")]
            if grant:  # The grant names the exact run and dates the receipt.
                damage += [dict(run="0" * 32), dict(confirmed=10, received=10),
                           dict(brief=dict(saved["brief"], request="other"))]
            for fields in damage:
                with self.subTest(grant=grant, fields=fields):
                    self.change(op, **fields)
                    for session in (self.source, self.worker):
                        self.assertEqual([r for r in session.received() if r["operation"] == op],
                                         [dict(operation=op, generation=1, state="unknown")])
                self.write("UPDATE gui_jobs SET data=? WHERE operation=?", json.dumps(saved), op)
            self.assertIn(entry, self.source.received())
        self.relay.now = 100
        for at, state in ((89, "received"), (90, "unknown")):  # The grant expired at 90.
            self.change("granted", received=at)
            self.assertEqual(self.source.received()[0]["state"], state)

    def test_a_delegate_gets_no_id_that_a_repeated_receipt_would_refuse(self):
        kept, _ = self.finish("kept", grant=True)
        entry, _ = self.finish("one", grant=True)
        saved = self.host.status("one")
        del saved["windows"]
        unknown = dict(operation="one", generation=1, state="unknown")
        for fields, shown in ((dict(phase="expired"), []), (dict(phase="stopped"), []), (dict(phase=None), []),
                              (dict(phase="confirmed"), []),  # A receipt now would be a new one.
                              (dict(decision=...), []), (dict(run="broken"), []), (dict(receipt=...), []),
                              (dict(report=...), [unknown]), (dict(received=0), [unknown])):
            with self.subTest(fields=fields):
                self.change("one", **fields)
                self.assertEqual(self.other.received(), [kept, *shown])
                self.assertEqual(self.source.received(), [kept, unknown])
                if shown:
                    self.assertEqual(self.other.receive("one", 1, entry["run"], entry["evidence"]), "done")
                elif fields != dict(phase="confirmed"):
                    with self.assertRaises((ValueError, KeyError)):
                        self.other.receive("one", 1, entry["run"], entry["evidence"])
            self.write("UPDATE gui_jobs SET data=? WHERE operation='one'", json.dumps(saved))

    def test_a_delegation_that_ends_while_listing_gives_nothing(self):
        entry, grant = self.finish("one", grant=True)
        last, _ = self.finish("two")

        def during(name, change):
            def verify(job):
                if job["operation"] == name:
                    change()
                return True
            self.host._verify = verify

        def expire():
            self.relay.now = grant.expires

        # Before the same result is listed, as `receive` refuses it, and after it was checked.
        during("one", self.approved.clear)
        self.assertEqual(self.other.received(), [])
        self.approved.add(grant)
        with self.assertRaisesRegex(ValueError, "unverified receipt delegation"):
            self.other.receive("one", 1, entry["run"], entry["evidence"])
        self.approved.add(grant)
        during("one", expire)
        self.assertEqual(self.other.received(), [])
        self.relay.now = 11
        third, _ = self.finish("three", grant=True)
        during("three", expire)
        self.assertEqual(self.other.received(), [])
        self.relay.now = 11
        during("three", lambda: self.host.revoke_receipt(grant))
        self.assertEqual(self.other.received(), [third])
        self.assertEqual(self.source.received(), [entry, third, last])
        during("three", lambda: self.host.revoke(self.other.peer))
        with self.assertRaisesRegex(ValueError, "inactive connection"):
            self.other.received()

    def test_no_writer_waits_while_results_are_checked(self):
        entry, _ = self.finish("one", grant=True)
        seen = []

        def free(_):
            with closing(sqlite3.connect(self.relay.path, timeout=0)) as db:
                db.execute("BEGIN IMMEDIATE")
                db.rollback()
            seen.append(True)
            return True

        self.host._verify = self.host._verify_receipt_delegation = free
        self.assertEqual(self.other.received(), [entry])
        self.assertGreaterEqual(len(seen), 2)

    def test_an_undecodable_key_hides_only_its_own_record(self):
        kept, _ = self.finish("kept")
        self.finish("one")
        self.write("UPDATE gui_mail SET operation=CAST(x'ff' AS TEXT) WHERE operation='one' AND kind='received'")
        self.assertEqual(self.source.received(), [kept, dict(operation="one", generation=1, state="unknown")])
        self.write("UPDATE gui_jobs SET operation=CAST(x'ff' AS TEXT) WHERE operation='one'")
        for session in (self.source, self.worker):
            self.assertEqual(session.received(), [kept])
        self.assertEqual(self.other.received(), [])

    def test_a_record_without_a_provable_origin_is_shown_to_nobody(self):
        kept, _ = self.finish("kept")
        self.finish("one")
        saved = self.host.status("one")
        del saved["windows"]
        fixed = json.loads(saved["fixed"])
        broken = [b"{", b"[]", b"null", b"7", b'"\xff"', b"", b"[" * 200_000]
        broken += [json.dumps({**saved, **fields}) for fields in (
            dict(source="claude"), dict(source=None), dict(operation="two"), dict(generation=2),
            dict(generation=True), dict(target="other"), dict(purpose="review"), dict(fixed="{"),
            dict(fixed=json.dumps(["claude", *fixed[1:]])), dict(fixed=None))]
        for raw in broken:
            for stored in (raw, raw.decode("latin-1") if isinstance(raw, bytes) else raw):
                with self.subTest(raw=raw[:60]):
                    self.write("UPDATE gui_jobs SET data=? WHERE operation='one'", stored)
                    self.assertEqual(self.source.received(), [kept])
                    self.assertEqual(self.worker.received(), [kept])
                    self.assertEqual(self.other.received(), [])
        self.write("UPDATE gui_jobs SET data=CAST(x'22ff22' AS TEXT) WHERE operation='one'")
        self.assertEqual(self.source.received(), [kept])

    def test_a_lease_that_ends_while_listing_never_gives_a_part(self):
        for op in ("one", "two"):
            self.finish(op)
        calls = []

        def verify(job):
            calls.append(job["operation"])
            self.relay.now = 610  # The connection ends after the first result was checked.
            return True

        host = Supervisor(Ledger(self.relay.path), *self.host.ids, verify=verify, clock=lambda: self.relay.now)
        with self.assertRaisesRegex(ValueError, "inactive connection"):
            Session(host, self.source.peer).received()
        self.assertEqual(calls, ["one"])

    def test_the_connection_offers_it_without_any_argument(self):
        """A stand-in for the SDK. The real one is covered by experiments/independent/gui_journey.py."""
        class FastMCP:
            def __init__(self, name, **kw):
                self.tools = {}

            def tool(self):
                return lambda call: self.tools.setdefault(call.__name__, call)

            def get_context(self):
                return SimpleNamespace(request_context=SimpleNamespace(meta=None))

            async def call_tool(self, name, arguments):
                return self.tools[name](**arguments)

        entry, _ = self.finish("one")
        sdk = ModuleType("mcp.server.fastmcp")
        sdk.FastMCP = FastMCP
        with patch.dict(sys.modules, {"mcp": ModuleType("mcp"), "mcp.server": ModuleType("mcp.server"),
                                      "mcp.server.fastmcp": sdk, "anyio": ModuleType("anyio")}):
            app = server(self.rebind("codex"))
        self.assertEqual(asyncio.run(app.call_tool("received", {})), {"results": [entry]})
        for extra in (dict(actor="ag"), dict(operation="one")):
            with self.assertRaises(TypeError):
                asyncio.run(app.call_tool("received", extra))

    def test_an_unreadable_ledger_is_an_error_and_not_an_empty_list(self):
        self.finish("one")
        with patch.object(self.host, "_verify", side_effect=sqlite3.OperationalError("disk I/O error")):
            with self.assertRaises(sqlite3.Error):
                self.source.received()
        with closing(sqlite3.connect(self.relay.path)) as db, db:
            db.execute("ALTER TABLE gui_mail RENAME TO gone")
        with self.assertRaises(sqlite3.Error):
            self.source.received()


if __name__ == "__main__":
    unittest.main()
