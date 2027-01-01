"""Real child processes and SQLite under temporary supervisor-owned paths."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import runtime as r
from route import SAMPLE, compile_plan, demo, read


class RunCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "control.sqlite"
        self.ctrl = r.Control(self.path)
        self.plan = compile_plan(read(SAMPLE))
        self.snap = demo(self.plan)
        self.ids = ("tenant", "contract", "project", "worker")
        self.rec = r.Receiver(self.path, *self.ids)
        self.t = r.Ticket(*self.ids, "op", "demo", r.revision(self.plan), r.baseline(),
                          "test", "worker-1", "lease-1", "weekly")
        self.ctrl.publish(self.t, self.plan, self.snap)
        self.ctrl.limit(self.t, 2)
        self.allow(self.t)

    def allow(self, t):
        self.ctrl.register(t)
        self.ctrl.grant(t, enabled=True, expires=r.now_ms() + 60000)

    def launches(self):
        with r.transaction(self.path) as db:
            return [tuple(row) for row in db.execute("SELECT op,state,code FROM launches ORDER BY op")]

    def test_child_environment_keeps_only_system_loader_inputs(self):
        with patch.dict(r.os.environ, MOCK_PROVIDER_SECRET="not-for-the-child"):
            expected = {"SystemRoot": r.os.environ["SystemRoot"]} if r.os.name == "nt" else {}
            self.assertEqual(r.child_environment(), expected)

    def test_revoke_expire_epoch_and_target_prevent_spawn(self):
        with patch.object(r.subprocess, "Popen") as spawn:
            self.ctrl.revoke(self.t)
            self.assertEqual(self.rec.dispatch("op")["reason"], "authority")
            self.ctrl.grant(self.t, enabled=True, expires=r.now_ms())
            self.assertEqual(self.rec.dispatch("op")["reason"], "expired")
            for key in ("reservation", "assignment", "actor", "target", "pool"):
                latest = replace(self.t, **{key: "changed"})
                self.ctrl.grant(latest, enabled=True, expires=r.now_ms() + 5000)
                self.assertEqual(self.rec.dispatch("op")["reason"], "binding")
                self.assertEqual(self.ctrl.revoke(self.t), 0)
            self.allow(self.t)
            with patch.object(r, "baseline", return_value="changed"):
                self.assertEqual(self.rec.dispatch("op")["reason"], "target_changed")
            spawn.assert_not_called()
        self.assertFalse(self.launches())

    def test_index_drift_is_detected_before_claim_becomes_a_launch(self):
        directory = self.path.parent / "export"
        index = directory / "docs/design/index.md"
        index.parent.mkdir(parents=True)
        index.write_text("initial")
        with patch.object(r, "ROOT", directory):
            current = replace(self.t, target=r.baseline(), operation="another", reservation="other")
            self.allow(current)
            index.write_text("changed")
            with patch.object(r.subprocess, "Popen") as spawn:
                self.assertEqual(self.rec.dispatch("another"), {"state": "held", "reason": "target_changed"})
                spawn.assert_not_called()
            self.assertFalse(self.launches())
            index.write_text("initial")
            self.assertEqual(current.target, r.baseline())

    def test_late_revocation_between_claim_and_spawn_releases_only_own_charge(self):
        original = r.reason

        def interleave(db, ticket, owned=False, verify=None):
            if owned:
                db.execute("UPDATE live SET enabled=0")
            return original(db, ticket, owned, verify)

        with patch.object(r, "reason", side_effect=interleave), patch.object(r.subprocess, "Popen") as spawn:
            self.assertEqual(self.rec.dispatch("op")["reason"], "authority")
            spawn.assert_not_called()
        self.assertFalse(self.launches())

    def test_proposal_does_not_bypass_route_then_resume(self):
        other = replace(self.t, step="integrate", operation="int", reservation="lease-2")
        self.allow(other)
        self.assertEqual(self.rec.dispatch("int")["reason"], "review_question")
        self.assertEqual(self.rec.dispatch("op")["code"], 0)
        self.snap["inquiries"]["cap"]["records"][1]["target"][1] = "r2"
        self.snap["as_of"] += 1
        self.ctrl.publish(self.t, self.plan, self.snap)
        self.assertEqual(self.rec.dispatch("int")["code"], 0)
        self.assertEqual(len(self.launches()), 2)
        with self.assertRaises(ValueError):
            self.ctrl.publish(self.t, self.plan, self.snap)

    def test_numeric_alias_does_not_match_text_operation(self):
        t = replace(self.t, operation="1")
        self.allow(t)
        with patch.dict(r.COMMANDS, test=("-c", "pass")):
            self.assertEqual(self.rec.dispatch("1")["state"], "finished")
        for op in (1, True, 1.0, None, [], {}):
            for action in (self.rec.status, self.rec.dispatch):
                self.assertEqual(action(op), {"state": "not_found"})
        self.assertEqual(len(self.launches()), 1)

    def test_history_denial_survives_registration_and_stays_in_its_scope(self):
        with patch.dict(r.COMMANDS, test=("-c", "pass")):
            original = self.rec.dispatch("op")
            self.assertEqual(original["code"], 0)
            self.ctrl.set_history(self.t, readable=False)
            self.allow(self.t)
            restarted = r.Receiver(self.path, *self.ids)
            for field in ("assignment", "reservation", "target", "step"):
                changed = replace(self.t, **{field: "recovery"})
                with self.assertRaises(ValueError):
                    self.ctrl.set_history(changed, readable=True)
                with self.assertRaises(ValueError):
                    self.ctrl.register(changed)
            for read in (restarted.status, restarted.dispatch):
                self.assertEqual(read("op"), read("missing"))
                self.assertEqual(read("op"), {"state": "not_found"})
            other = replace(self.t, contract="other")
            self.ctrl.publish(other, self.plan, self.snap)
            self.ctrl.limit(other, 1)
            self.allow(other)
            peer = r.Receiver(self.path, "tenant", "other", "project", "worker")
            self.assertEqual(peer.dispatch("op")["code"], 0)
            self.ctrl.revoke(self.t)
            self.ctrl.set_history(self.t, readable=True)
            self.assertEqual(restarted.status("op"), original)
            self.assertEqual(restarted.dispatch("op"), original)
            self.assertEqual(len(self.launches()), 2)

    def test_migrate_old_ledger_without_relaunch_or_regrant(self):
        with patch.dict(r.COMMANDS, test=("-c", "pass")):
            original = self.rec.dispatch("op")
        self.assertEqual(original["state"], "finished")
        with r.transaction(self.path) as db:
            db.execute("DROP TABLE hidden_history")  # Legacy schema.
        host = r.Control(self.path)
        self.assertEqual(self.rec.status("op"), original)
        self.assertEqual(self.rec.dispatch("op"), original)
        host.set_history(self.t, readable=False)
        r.Control(self.path).register(self.t)
        self.assertEqual(self.rec.dispatch("op"), {"state": "not_found"})
        self.assertEqual(self.launches(), [("op", "finished", 0)])

    def test_hidden_unstarted_operation_and_restored_read_do_not_authorize(self):
        self.ctrl.set_history(self.t, readable=False)
        with patch.object(r.subprocess, "Popen") as spawn:
            self.assertEqual(self.rec.dispatch("op"), {"state": "not_found"})
            self.assertFalse(self.launches())
            self.ctrl.revoke(self.t)
            self.ctrl.set_history(self.t, readable=True)
            self.assertEqual(self.rec.dispatch("op")["reason"], "authority")
            spawn.assert_not_called()

    def test_withdrawn_after_claim_cancels_only_the_unstarted_launch(self):
        with r.transaction(self.path) as db:
            db.execute("""CREATE TRIGGER withdraw AFTER INSERT ON launches BEGIN
                          INSERT INTO hidden_history VALUES(NEW.ns,NEW.actor,NEW.op);
                          END""")
        with patch.dict(r.COMMANDS, test=("-c", "pass")):
            self.assertEqual(self.rec.dispatch("op"), {"state": "not_found"})
        self.assertFalse(self.launches())

    def test_history_revoked_during_run_hides_response_without_losing_charge(self):
        wait = self.rec._wait
        def hide(child, t):
            self.ctrl.set_history(t, readable=False)
            self.assertEqual(self.rec.status("op"), {"state": "not_found"})
            return wait(child, t)
        with patch.object(self.rec, "_wait", side_effect=hide), patch.dict(r.COMMANDS, test=("-c", "pass")):
            self.assertEqual(self.rec.dispatch("op"), {"state": "not_found"})
        self.assertEqual(self.launches(), [("op", "finished", 0)])
        self.assertEqual(self.rec.dispatch("op"), {"state": "not_found"})

    def test_missing_binding_never_adopts_an_earlier_receipt(self):
        with patch.dict(r.COMMANDS, test=("-c", "pass")):
            self.assertEqual(self.rec.dispatch("op")["code"], 0)
        with r.transaction(self.path) as db:
            db.execute("DELETE FROM tasks")
        self.assertEqual(self.rec.status("op"), {"state": "not_found"})
        self.assertEqual(self.rec.dispatch("op"), {"state": "not_found"})
        for t in (self.t, replace(self.t, step="recovery")):
            with self.assertRaises(ValueError):
                self.ctrl.register(t)
        self.assertEqual(self.launches(), [("op", "finished", 0)])

    def test_conflicts_and_other_actor(self):
        for i in range(4):
            who = list(self.ids)
            who[i] = "other"
            rec = r.Receiver(self.path, *who)
            self.assertEqual(rec.dispatch("op"), {"state": "not_found"})
        with self.assertRaises(ValueError):
            self.ctrl.register(replace(self.t, step="integrate"))
        for bad in ("release", "approve", "merge", "arbitrary"):
            with self.assertRaises(ValueError):
                self.ctrl.register(replace(self.t, step=bad))
        self.assertEqual(self.rec.dispatch("op")["code"], 0)
        other = replace(self.t, operation="same-slot")
        self.allow(other)
        self.assertEqual(self.rec.dispatch("same-slot")["reason"], "reservation")

    def test_recovery_has_separate_budget_and_queries_survive(self):
        self.ctrl.limit(self.t, 0)
        self.assertEqual(self.rec.dispatch("op")["reason"], "budget")
        t = replace(self.t, operation="restore", step="recovery", reservation="R", pool="safety")
        self.allow(t)
        self.assertEqual(self.rec.dispatch("restore")["reason"], "budget")
        self.ctrl.limit(t, 1)
        self.assertEqual(self.rec.dispatch("restore")["code"], 0)
        self.ctrl.revoke(t)
        self.assertEqual(self.rec.status("restore")["state"], "finished")

    def test_same_operation_after_restart_and_multiple_clients(self):
        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(self.rec.dispatch, ["op"] * 6))
        self.assertEqual(self.launches(), [("op", "finished", 0)])
        self.assertTrue(all(x["state"] in ("claimed", "running", "finished") for x in results))
        self.assertEqual(r.Receiver(self.path, *self.ids).dispatch("op"), self.rec.status("op"))

    def test_last_slot_contention(self):
        self.ctrl.limit(self.t, 1)
        self.allow(replace(self.t, operation="r", reservation="other", step="recovery"))
        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(self.rec.dispatch, ["op", "r"]))
        self.assertEqual(sorted(v["state"] for v in result), ["finished", "held"])
        self.assertEqual(len(self.launches()), 1)
        self.ctrl.limit(self.t, 1)
        denied = "r" if result[1]["state"] == "held" else "op"
        self.assertEqual(self.rec.dispatch(denied)["reason"], "budget")

    def test_lost_completion_no_automatic_restart(self):
        with patch.object(r.subprocess, "Popen", side_effect=OSError("ambiguous")):
            self.assertEqual(self.rec.dispatch("op")["state"], "reconcile")
        self.assertEqual(self.rec.dispatch("op")["state"], "claimed")
        self.assertEqual(len(self.launches()), 1)

    def test_upgrade_with_ambiguous_claim_keeps_one_launch_and_its_budget(self):
        # A real child writes once. Lose the supervisor response before recording its start.
        self.ctrl.limit(self.t, 1)
        marker = self.path.with_name("starts")
        command = ("-c", "import sys; open(sys.argv[1], 'ab').write(b'x')", str(marker))
        spawn = subprocess.Popen

        def lose_reply(*args, **kwargs):
            with spawn(*args, **kwargs) as child:
                self.assertEqual(child.wait(timeout=10), 0)
            raise OSError("lost reply")

        with patch.dict(r.COMMANDS, test=command):
            with patch.object(r.subprocess, "Popen", side_effect=lose_reply):
                self.assertEqual(self.rec.dispatch("op"), {"state": "reconcile"})
            with r.transaction(self.path) as db:
                db.execute("DROP TABLE hidden_history")  # Pre-upgrade ledger.
            self.ctrl = r.Control(self.path)
            self.allow(self.t)
            receiver = r.Receiver(self.path, *self.ids)
            with ThreadPoolExecutor(4) as pool:
                replies = list(pool.map(receiver.dispatch, ["op"] * 4))
            self.assertEqual([reply["state"] for reply in replies], ["claimed"] * 4)
            self.assertEqual(marker.read_bytes(), b"x")
            self.allow(replace(self.t, operation="next", reservation="other"))
            self.assertEqual(receiver.dispatch("next"), {"state": "held", "reason": "budget"})
            self.assertEqual(self.launches(), [("op", "claimed", None)])
        recovery = replace(self.t, operation="restore", step="recovery", reservation="R", pool="safety")
        self.allow(recovery)
        self.ctrl.limit(recovery, 1)
        self.assertEqual(receiver.dispatch("restore")["code"], 0)
        self.assertEqual(receiver.status("op")["state"], "claimed")

    def test_failed_optional_verifier_cannot_launch_or_promote(self):
        # Same pinned input, transient failure before launch and after the child exits.
        attempts = iter([None, self.t.target, None])
        receiver = r.Receiver(self.path, *self.ids, verify=lambda: next(attempts))
        self.assertEqual(receiver.dispatch("op"), {"state": "held", "reason": "target_changed"})
        self.assertEqual(self.launches(), [])
        self.assertEqual(receiver.dispatch("op")["state"], "historical")
        self.assertEqual(self.launches(), [("op", "historical", 0)])
        self.assertEqual(self.rec.dispatch("op")["state"], "historical")

    def test_revocation_during_process(self):
        # Replace only the trusted test executable, not the grant or caller.
        sleep = ("-c", "import time;time.sleep(15)")
        with patch.dict(r.COMMANDS, test=sleep), ThreadPoolExecutor(1) as pool:
            work = pool.submit(self.rec.dispatch, "op")
            end = r.time.monotonic() + 3
            while self.rec.status("op")["state"] != "running" and r.time.monotonic() < end:
                r.time.sleep(0.01)
            self.assertEqual(self.ctrl.revoke(self.t), 1)
            self.assertEqual(work.result(timeout=3)["state"], "stopped")

    def test_exit_failure_is_not_retried(self):
        with patch.dict(r.COMMANDS, test=("-c", "raise SystemExit(2)")):
            self.assertEqual(self.rec.dispatch("op")["code"], 2)
        self.assertEqual(self.rec.dispatch("op")["code"], 2)

    def test_optional_check_never_overrides_real_hold_or_declared_gap(self):
        for step in ("test", "recovery", "integrate"):
            case = dict(action="review_question", state="unstarted", questions=["scope_check"])
            self.assertEqual(r.executable_step(case, step), step != "integrate")
            for state in ("unknown", "held", "running", "awaiting_receipt", "dependency"):
                self.assertFalse(r.executable_step(dict(case, state=state), step))
            self.assertFalse(r.executable_step(dict(case, questions=["cap"]), step))
            self.assertFalse(r.executable_step(dict(case, questions=["cap", "scope_check"]), step))

    def test_current_receipt_not_confused_with_approval(self):
        self.snap.update(as_of=70, holds={"test": "new evidence"})
        self.ctrl.publish(self.t, self.plan, self.snap)
        with patch.object(r.subprocess, "Popen") as spawn:
            self.assertEqual(self.rec.dispatch("op")["reason"], "wait")
            spawn.assert_not_called()
        self.assertEqual(r.version_action("a", "b", "start"), "superseded")
        self.assertEqual(r.version_action("a", "b", "finish"), "record")
        self.assertEqual(r.disposition("a", "b"), "historical")
        self.assertEqual(r.disposition("a", "a", simultaneous=True), "reconcile")

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "optional MCP test SDK")
    def test_real_cli_mcp_round_trip(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        args = ["-B", str(Path(r.__file__).resolve()), str(self.path), *self.ids]
        cli = [sys.executable, *args]
        subprocess.run([*cli, "dispatch", "op"], check=True, stdout=subprocess.DEVNULL)
        t = replace(self.t, operation="r", step="recovery", reservation="R")
        self.allow(t)

        async def trial():
            server = StdioServerParameters(command=sys.executable, args=[*args, "stdio"])
            async with stdio_client(server) as streams, ClientSession(*streams) as client:
                await client.initialize()
                self.assertEqual({v.name for v in (await client.list_tools()).tools}, {"dispatch", "status"})
                for meta in ({"io.modelcontextprotocol/protocolVersion": "2026-07-28"},
                             {"io.modelcontextprotocol/clientCapabilities": {}}):
                    for action in ("dispatch", "status"):
                        bad = await client.call_tool(action, {"operation": "r"}, meta=meta)
                        self.assertTrue(bad.isError)
                        self.assertEqual(self.rec.status("r"), {"state": "not_found"})
                normal = await client.call_tool("status", {"operation": "op"}, meta={"progressToken": 1})
                self.assertEqual(normal.structuredContent["code"], 0)
                for op in ("op", "r"):
                    result = await client.call_tool("dispatch", {"operation": op})
                    self.assertFalse(result.isError, result.content)
                    self.assertEqual(result.structuredContent["code"], 0)
                for action in ("dispatch", "status"):
                    for extra in ({"operation": "op", "step": "recovery"},
                                 {"operation": "not-authorized", "step": "recovery"}, {"operation": 1}):
                        mismatch = await client.call_tool(action, extra)
                        self.assertTrue(mismatch.isError, mismatch.structuredContent)
                self.ctrl.set_history(self.t, readable=False)
                for action in ("dispatch", "status"):
                    for op in ("op", "not-authorized"):
                        denied = await client.call_tool(action, {"operation": op})
                        self.assertEqual(denied.structuredContent, {"state": "not_found"})

        asyncio.run(trial())
        for action in ("dispatch", "status"):
            for op in ("op", "not-authorized"):
                row = json.loads(subprocess.check_output([*cli, action, op]))
                self.assertEqual(row, {"state": "not_found"})
        row = json.loads(subprocess.check_output([*cli, "dispatch", "r"]))
        self.assertEqual(row, self.rec.status("r"))
        self.assertEqual(len(self.launches()), 2)

    def test_operations_groups_confirmed_unprocessed_and_failure(self):
        pending = replace(self.t, operation="pending", reservation="lease-p")
        fail = replace(self.t, operation="fail", reservation="lease-f")
        self.ctrl.limit(self.t, 3)
        self.ctrl.register(pending)
        with patch.dict(r.COMMANDS, test=("-c", "pass")):
            ok_receipt = self.rec.dispatch("op")
        self.allow(fail)
        with patch.dict(r.COMMANDS, test=("-c", "raise SystemExit(2)")):
            fail_receipt = self.rec.dispatch("fail")

        expected = {
            "state": "listed",
            "unprocessed": [{"state": "unprocessed", "operation": "pending",
                             "target": self.t.target, "current": True}],
            "confirmed": [
                dict(fail_receipt, operation="fail", target=self.t.target, current=True),
                dict(ok_receipt, operation="op", target=self.t.target, current=True),
            ],
            "unresolved": [],
        }
        self.assertEqual(self.rec.operations(), expected)
        cli = [sys.executable, "-B", str(Path(r.__file__).resolve()), str(self.path), *self.ids, "operations"]
        self.assertEqual(json.loads(subprocess.check_output(cli)), expected)
        self.assertEqual([item["code"] for item in expected["confirmed"]], [2, 0])
        bad_cli = subprocess.run([*cli, "op"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotEqual(bad_cli.returncode, 0)

    def test_operations_places_incomplete_and_historical_in_unresolved(self):
        self.ctrl.limit(self.t, 10)
        ops = {}
        for name in ("claimed", "running", "stopped", "timeout", "historical", "unused", "nocode"):
            t = replace(self.t, operation=name, reservation=f"lease-{name}")
            self.ctrl.register(t)
            ops[name] = t

        self.allow(ops["stopped"])
        with patch.dict(r.COMMANDS, test=("-c", "import time; time.sleep(15)")), ThreadPoolExecutor(1) as pool:
            work = pool.submit(self.rec.dispatch, "stopped")
            end = r.time.monotonic() + 3
            while self.rec.status("stopped")["state"] != "running" and r.time.monotonic() < end:
                r.time.sleep(0.01)
            self.assertEqual(self.ctrl.revoke(ops["stopped"]), 1)
            self.assertEqual(work.result(timeout=3)["state"], "stopped")

        self.allow(ops["historical"])
        attempts = iter([self.t.target, "other"])
        hist_rec = r.Receiver(self.path, *self.ids, verify=lambda: next(attempts))
        with patch.dict(r.COMMANDS, test=("-c", "pass")):
            self.assertEqual(hist_rec.dispatch("historical")["state"], "historical")

        with r.transaction(self.path) as db:
            db.execute("INSERT INTO launches VALUES(?,?,?,?,'lease-claimed','claimed',NULL,NULL,NULL)",
                       (ops["claimed"].namespace, ops["claimed"].actor, "claimed", self.t.pool))
            db.execute("INSERT INTO launches VALUES(?,?,?,?,'lease-running','running',1,NULL,NULL)",
                       (ops["running"].namespace, ops["running"].actor, "running", self.t.pool))
            db.execute("INSERT INTO launches VALUES(?,?,?,?,'lease-timeout','timeout',1,2,NULL)",
                       (ops["timeout"].namespace, ops["timeout"].actor, "timeout", self.t.pool))
            db.execute("INSERT INTO launches VALUES(?,?,?,NULL,'lease-unused','unused',NULL,NULL,NULL)",
                       (ops["unused"].namespace, ops["unused"].actor, "unused"))
            db.execute("INSERT INTO launches VALUES(?,?,?,?,'lease-nocode','finished',1,2,NULL)",
                       (ops["nocode"].namespace, ops["nocode"].actor, "nocode", self.t.pool))

        listed = self.rec.operations()
        self.assertEqual(listed["state"], "listed")
        self.assertEqual(listed["confirmed"], [])
        self.assertEqual([x["operation"] for x in listed["unprocessed"]], ["op"])
        unresolved = {x["operation"]: x["state"] for x in listed["unresolved"]}
        self.assertEqual(unresolved, {
            "claimed": "claimed", "running": "running", "stopped": "stopped",
            "timeout": "timeout", "historical": "historical", "unused": "unused",
            "nocode": "reconcile",
        })
        other_view = r.Receiver(self.path, *self.ids, verify=lambda: "changed").operations()
        self.assertEqual(other_view["unprocessed"][0]["current"], False)

    def test_operations_isolates_scope_and_hides_denied_history(self):
        hidden = replace(self.t, operation="secret-hidden", reservation="lease-h")
        hidden_bad = replace(self.t, operation="secret-damaged", reservation="lease-hb")
        self.ctrl.register(hidden)
        self.ctrl.register(hidden_bad)
        self.ctrl.set_history(hidden, readable=False)
        self.ctrl.set_history(hidden_bad, readable=False)
        with r.transaction(self.path) as db:
            db.execute("UPDATE tasks SET ticket='not-json' WHERE ns=? AND actor=? AND op='secret-damaged'",
                       (hidden_bad.namespace, hidden_bad.actor))
        for i, label in enumerate(("other-t", "other-c", "other-p", "other-a")):
            who = list(self.ids)
            who[i] = label
            peer = replace(self.t, tenant=who[0], contract=who[1], project=who[2], actor=who[3],
                           operation=f"secret-{label}", reservation=f"lease-{label}")
            if i < 3:
                self.ctrl.publish(peer, self.plan, self.snap)
                self.ctrl.limit(peer, 1)
            self.allow(peer)

        listed = self.rec.operations()
        raw = json.dumps(listed)
        self.assertEqual([x["operation"] for x in listed["unprocessed"]], ["op"])
        self.assertEqual(listed["confirmed"], [])
        self.assertEqual(listed["unresolved"], [])
        for forbidden in ("secret-hidden", "secret-damaged", "secret-other-t",
                          "secret-other-c", "secret-other-p", "secret-other-a"):
            self.assertNotIn(forbidden, raw)

    def test_operations_is_read_only_and_dispatch_still_rechecks(self):
        self.ctrl.revoke(self.t)
        with r.closing(r.sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
        before = self.path.read_bytes()
        wal = self.path.with_name(self.path.name + "-wal")
        wal_before = wal.read_bytes() if wal.exists() else None
        cli = [sys.executable, "-B", str(Path(r.__file__).resolve()), str(self.path), *self.ids, "operations"]
        with patch.object(r.subprocess, "Popen") as spawn:
            first = self.rec.operations()
            second = self.rec.operations()
            spawn.assert_not_called()
        third = json.loads(subprocess.check_output(cli))
        self.assertEqual(first, second)
        self.assertEqual(second, third)
        self.assertEqual([x["operation"] for x in first["unprocessed"]], ["op"])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(wal.read_bytes() if wal.exists() else None, wal_before)
        self.assertEqual(self.launches(), [])
        with patch.object(r.subprocess, "Popen") as spawn:
            self.assertEqual(self.rec.dispatch("op"), {"state": "held", "reason": "authority"})
            spawn.assert_not_called()

    def test_operations_tolerates_damaged_row_and_reconciles_bad_ledger(self):
        for name, payload in (
            ("bad-json", "{broken"),
            ("bad-fields", json.dumps({"target": self.t.target})),
            ("bad-actor", replace(self.t, operation="bad-actor", actor="intruder").encode()),
            ("bad-canonical", replace(self.t, operation="bad-canonical", reservation="lease-bad-canonical").encode() + " "),
        ):
            self.allow(replace(self.t, operation=name, reservation=f"lease-{name}"))
            with r.transaction(self.path) as db:
                db.execute("UPDATE tasks SET ticket=? WHERE ns=? AND actor=? AND op=?",
                           (payload, self.t.namespace, self.t.actor, name))
        listed = self.rec.operations()
        self.assertEqual(listed["state"], "listed")
        self.assertEqual([x["operation"] for x in listed["unprocessed"]], ["op"])
        damaged = {x["operation"]: x for x in listed["unresolved"]}
        self.assertEqual(set(damaged), {"bad-json", "bad-fields", "bad-actor", "bad-canonical"})
        for entry in damaged.values():
            self.assertEqual(entry["state"], "reconcile")
            self.assertIsNone(entry["target"])
            self.assertFalse(entry["current"])

        # Missing required tables with zero rows for this actor must reconcile.
        for table in ("hidden_history", "launches", "tasks"):
            copy_path = self.path.with_name(f"missing-{table}.sqlite")
            copy_path.write_bytes(self.path.read_bytes())
            with r.transaction(copy_path) as db:
                db.execute("DELETE FROM tasks")
                db.execute(f"DROP TABLE {table}")
            self.assertEqual(r.Receiver(copy_path, *self.ids).operations(), {"state": "reconcile"})

        # Corrupt database file must reconcile.
        corrupt = self.path.with_name("corrupt.sqlite")
        corrupt.write_bytes(b"not a sqlite database")
        self.assertEqual(r.Receiver(corrupt, *self.ids).operations(), {"state": "reconcile"})

        # Mismatched .watch supervision pair must reconcile.
        paired = self.path.with_name("paired.sqlite")
        paired.write_bytes(self.path.read_bytes())
        watch = paired.with_name(paired.name + ".watch")
        with r.transaction(paired) as db:
            db.execute("CREATE TABLE watch_pair (id TEXT PRIMARY KEY)")
            db.execute("INSERT INTO watch_pair VALUES('rev-a')")
        with r.transaction(watch) as db:
            db.execute("CREATE TABLE watch_pair (id TEXT PRIMARY KEY)")
            db.execute("INSERT INTO watch_pair VALUES('rev-b')")
        self.assertEqual(r.Receiver(paired, *self.ids).operations(), {"state": "reconcile"})
