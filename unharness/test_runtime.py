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
            db.execute("INSERT INTO launches VALUES(?,?,?,?,'lease-timeout','timeout',1,2,-9)",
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
        with r.transaction(self.path) as db:
            db.execute("UPDATE tasks SET ticket='not-json' WHERE ns=? AND actor=? AND op='secret-damaged'",
                       (hidden_bad.namespace, hidden_bad.actor))
        self.assertEqual(self.rec.operations(), {"state": "reconcile"})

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

    def test_operations_reconciles_bad_registrations_and_ledgers(self):
        good = self.path.read_bytes()
        bad = replace(self.t, operation="bad", reservation="lease-bad")
        for payload in ("{broken", json.dumps({"target": self.t.target}), replace(bad, actor="intruder").encode(),
                        bad.encode() + " ", bad.encode().encode("utf-8")):
            self.ctrl.register(bad)
            with r.transaction(self.path) as db:
                db.execute("UPDATE tasks SET ticket=? WHERE op='bad'", (payload,))
            self.assertEqual(self.rec.operations(), {"state": "reconcile"}, payload)
            self.path.write_bytes(good)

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

        # Extra empty CLI argument must fail; missing ledger must not be created.
        cli = [sys.executable, "-B", str(Path(r.__file__).resolve()), str(self.path), *self.ids, "operations"]
        empty_arg = subprocess.run([*cli, ""], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertNotEqual(empty_arg.returncode, 0)
        missing = self.path.with_name("does-not-exist.sqlite")
        self.assertEqual(r.Receiver(missing, *self.ids).operations(), {"state": "reconcile"})
        self.assertFalse(missing.exists())

        # Host verifier raising expected errors (incl. OSError, TypeError) reconciles cleanly.
        for exc in (ValueError("bad"), KeyError("bad"), subprocess.SubprocessError("bad"),
                    OSError("bad"), TypeError("bad"), RuntimeError("bad"), AttributeError("bad")):
            def fail_verify(err=exc):
                raise err
            self.assertEqual(r.Receiver(self.path, *self.ids, verify=fail_verify).operations(),
                             {"state": "reconcile"})

        # Unreadable parent directory (Path.is_file raises PermissionError) reconciles cleanly.
        with patch.object(Path, "is_file", side_effect=PermissionError("denied")):
            self.assertEqual(self.rec.operations(), {"state": "reconcile"})

        # Non-UTF-8 (UTF-16le) ledger reconciles cleanly instead of misclassifying garbled ops.
        utf16_path = self.path.with_name("utf16.sqlite")
        with r.closing(r.sqlite3.connect(utf16_path)) as db:
            db.execute("PRAGMA encoding='UTF-16le'")
            db.execute("CREATE TABLE keep (id INTEGER)")
            db.commit()
        r.Control(utf16_path).register(self.t)
        self.assertEqual(r.Receiver(utf16_path, *self.ids).operations(), {"state": "reconcile"})

    def test_operations_matrix_of_corrupt_columns(self):
        import handoff as ho
        scope = ho.Scope("p", "r", "sub", "dep", ho.platform.python_version(), r.COMMANDS["test"], ("alice",))
        base = r.baseline()
        pinned = ho.pin(scope, 1, base)
        scoped = replace(self.t, operation="scoped", reservation="lease-scoped", target=pinned)
        self.ctrl.register(scoped)
        ho.observe(self.path, scoped, scope, 1)
        with r.transaction(self.path) as db:
            db.execute("INSERT INTO launches VALUES(?,?,?,?,'lease-scoped','finished',1,2,0)",
                       (scoped.namespace, scoped.actor, "scoped", self.t.pool))
        self.assertEqual(self.rec.operations()["confirmed"][0]["current"], True)
        self.assertEqual(r.Receiver(self.path, *self.ids, verify=lambda: base).operations()["confirmed"][0]["current"],
                         True)
        # Same base but different observed generation must yield current=False (not base-only check).
        ho.observe(self.path, scoped, scope, 2)
        self.assertEqual(self.rec.operations()["confirmed"][0]["current"], False)
        with r.transaction(self.path) as db:
            db.execute("UPDATE observed SET seq=1 WHERE ns=? AND run=? AND step=?",
                       (scoped.namespace, scoped.run, scoped.step))

        # Matrix: type mismatch, invalid UTF-8 text, deep JSON nesting, NULL across columns.
        bad_values = [
            ("blob", b"\x78\xff"),
            ("int", 123),
            ("bad-utf8", "SQL:CAST(x'7bff7d' AS TEXT)"),
            ("deep", "[" * 3000),
            ("null", None),
        ]
        cli_base = [sys.executable, "-B", str(Path(r.__file__).resolve())]
        for table, column, need_launch in (
            ("tasks", "op", False),
            ("tasks", "ticket", False),
            ("launches", "state", True),
            ("launches", "started", True),
            ("launches", "finished", True),
            ("launches", "code", True),
            ("observed", "data", True),
        ):
            for label, val in bad_values:
                if column in ("ticket", "data") and val is None:
                    continue  # NOT NULL schema constraint rejects NULL tickets and observed.data.
                if table == "launches" and column in ("finished", "code") and label == "int":
                    val = "abc"  # Integer is valid for finished/code; use text for type mismatch.
                copy_path = self.path.with_name(f"corrupt-{table}-{column}-{label}.sqlite")
                copy_path.write_bytes(self.path.read_bytes())
                target_op = "scoped" if table == "observed" else "badrow"
                with r.closing(r.sqlite3.connect(copy_path)) as db:
                    if table != "observed":
                        bad_t = replace(self.t, operation="badrow", reservation="lease-bad")
                        db.execute("INSERT INTO tasks VALUES(?,?,?,?)",
                                   (bad_t.namespace, bad_t.actor, "badrow", bad_t.encode()))
                        if need_launch:
                            db.execute("INSERT INTO launches VALUES(?,?,?,?,'lease-bad','finished',1,2,0)",
                                       (bad_t.namespace, bad_t.actor, "badrow", bad_t.pool))
                    expr = val[4:] if isinstance(val, str) and val.startswith("SQL:") else "?"
                    params = () if expr != "?" else (val,)
                    if table == "observed":
                        db.execute(f"UPDATE observed SET {column}={expr} WHERE ns=? AND run=? AND step=?",
                                   (*params, scoped.namespace, scoped.run, scoped.step))
                    else:
                        db.execute(f"UPDATE {table} SET {column}={expr} WHERE ns=? AND actor=? AND op=?",
                                   (*params, self.t.namespace, self.t.actor, target_op))
                    db.commit()

                api_res = r.Receiver(copy_path, *self.ids).operations()
                cli_proc = subprocess.run([*cli_base, str(copy_path), *self.ids, "operations"],
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                self.assertEqual(cli_proc.returncode, 0, (table, column, label, cli_proc.stderr))
                cli_res = json.loads(cli_proc.stdout)
                self.assertEqual(api_res, cli_res, (table, column, label))
                if table == "tasks":
                    self.assertEqual(api_res, {"state": "reconcile"}, (column, label))
                    continue
                self.assertEqual(api_res["state"], "listed")
                self.assertEqual([x["operation"] for x in api_res["unprocessed"]], ["op"])
                if table == "observed":
                    conf = api_res["confirmed"]
                    self.assertEqual(len(conf), 1)
                    self.assertEqual(conf[0]["operation"], "scoped")
                    self.assertEqual(conf[0]["target"], pinned)
                    self.assertEqual(conf[0]["code"], 0)
                    self.assertFalse(conf[0]["current"])
                else:
                    bad_entries = [x for x in api_res["unresolved"] if x["operation"] == "badrow"]
                    self.assertEqual(len(bad_entries), 1, (table, column, label, api_res))
                    self.assertEqual(bad_entries[0]["state"], "reconcile")

        # Missing observed table with a scope-v1 row isolates only current=False.
        no_obs = self.path.with_name("no-observed.sqlite")
        no_obs.write_bytes(self.path.read_bytes())
        with r.transaction(no_obs) as db:
            db.execute("DROP TABLE observed")
        res = r.Receiver(no_obs, *self.ids).operations()
        self.assertEqual(res["state"], "listed")
        self.assertEqual([x["operation"] for x in res["unprocessed"]], ["op"])
        self.assertEqual([x["operation"] for x in res["confirmed"]], ["scoped"])
        self.assertEqual(res["confirmed"][0]["target"], pinned)
        self.assertFalse(res["confirmed"][0]["current"])

        # Empty JSON object {} in observed.data triggers KeyError -> current=False without dropping the row.
        empty_obs = self.path.with_name("empty-observed.sqlite")
        empty_obs.write_bytes(self.path.read_bytes())
        with r.transaction(empty_obs) as db:
            db.execute("UPDATE observed SET data='{}' WHERE ns=? AND run=? AND step=?",
                       (scoped.namespace, scoped.run, scoped.step))
        res_empty = r.Receiver(empty_obs, *self.ids).operations()
        self.assertEqual([x["operation"] for x in res_empty["confirmed"]], ["scoped"])
        self.assertFalse(res_empty["confirmed"][0]["current"])

    def test_operations_hides_corrupt_hidden_history_rows(self):
        cases = [
            ("ticket-utf8", "UPDATE tasks SET ticket=CAST(x'7bff7d' AS TEXT) WHERE op='secret-h'"),
            ("ticket-blob", "UPDATE tasks SET ticket=x'01ff' WHERE op='secret-h'"),
            ("ticket-deep", f"UPDATE tasks SET ticket='{'[' * 3000}' WHERE op='secret-h'"),
            ("op-utf8",
             "UPDATE hidden_history SET op=CAST(x'62ff' AS TEXT) WHERE op='secret-h';"
             "UPDATE tasks SET op=CAST(x'62ff' AS TEXT) WHERE op='secret-h'"),
            ("op-blob",
             "UPDATE hidden_history SET op=x'62ff' WHERE op='secret-h';"
             "UPDATE tasks SET op=x'62ff' WHERE op='secret-h'"),
            ("op-null-both",
             "UPDATE hidden_history SET op=NULL WHERE op='secret-h';"
             "UPDATE tasks SET op=NULL WHERE op='secret-h'"),
            ("op-only-blob", "UPDATE tasks SET op=x'62ff' WHERE op='secret-h'"),
            ("op-only-utf8", "UPDATE tasks SET op=CAST(x'62ff' AS TEXT) WHERE op='secret-h'"),
            ("op-only-null", "UPDATE tasks SET op=NULL WHERE op='secret-h'"),
            ("op-only-zzz", "UPDATE tasks SET op='zzz' WHERE op='secret-h'"),
            ("op-and-ticket-zzz", "UPDATE tasks SET op='zzz', ticket='{broken' WHERE op='secret-h'"),
            ("op-and-ticket-blob", "UPDATE tasks SET op=x'62ff', ticket='{broken' WHERE op='secret-h'"),
            ("ticket-op-matches-hidden-no-orphan",
             "INSERT INTO tasks(ns,actor,op,ticket) "
             "SELECT ns,actor,'zzz',ticket FROM tasks WHERE op='secret-h'"),
            ("state-utf8", "UPDATE launches SET state=CAST(x'ff' AS TEXT) WHERE op='secret-h'"),
            ("state-blob", "UPDATE launches SET state=x'ff' WHERE op='secret-h'"),
        ]
        for label, sql in cases:
            copy_path = self.path.with_name(f"hidden-{label}.sqlite")
            copy_path.write_bytes(self.path.read_bytes())
            hidden = replace(self.t, operation="secret-h", reservation="lease-sh")
            ctrl = r.Control(copy_path)
            ctrl.register(hidden)
            ctrl.set_history(hidden, readable=False)
            with r.closing(r.sqlite3.connect(copy_path)) as db:
                db.execute("INSERT INTO launches VALUES(?,?,?,?,'lease-sh','finished',1,2,0)",
                           (hidden.namespace, hidden.actor, "secret-h", self.t.pool))
                for stmt in sql.split(";"):
                    db.execute(stmt)
                db.commit()
            listed = r.Receiver(copy_path, *self.ids).operations()
            # A damaged identity stops the whole list. A damaged receipt stays as hidden as its operation.
            self.assertEqual(listed, {"state": "reconcile"} if not label.startswith("state-") else {
                "state": "listed",
                "unprocessed": [{"state": "unprocessed", "operation": "op",
                                 "target": self.t.target, "current": True}],
                "confirmed": [],
                "unresolved": [],
            }, label)

    def damaged(self, *statements, launch=("finished", 1, 2, 7)):
        """List a ledger with a receipt for done, none for wait and a hidden receipt, after the damage."""
        self.copies = getattr(self, "copies", 0) + 1
        path = self.path.with_name(f"damaged-{self.copies}.sqlite")
        ctrl = r.Control(path)
        for name in ("done", "wait", "secret"):
            ctrl.register(replace(self.t, operation=name, reservation=f"lease-{name}"))
        ctrl.set_history(replace(self.t, operation="secret", reservation="lease-secret"), readable=False)
        with r.closing(r.sqlite3.connect(path)) as db:
            for name, row in (("done", launch), ("secret", ("finished", 1, 2, 86))):
                db.execute("INSERT INTO launches VALUES(?,?,?,?,?,?,?,?,?)",
                           (self.t.namespace, self.t.actor, name, None if row[0] == "unused" else self.t.pool,
                            f"lease-{name}", *row))
            for statement in statements:
                db.execute(statement)
            db.commit()
        return r.Receiver(path, *self.ids, verify=lambda: self.t.target).operations()

    def summary(self, listed):
        return {group: [(x["operation"], x["state"]) for x in listed[group]]
                for group in ("unprocessed", "confirmed", "unresolved")}

    def test_operations_never_guesses_which_operation_a_damaged_identity_meant(self):
        self.assertEqual(self.summary(self.damaged()), {"unprocessed": [("wait", "unprocessed")],
                                                        "confirmed": [("done", "finished")], "unresolved": []})
        cases = [("UPDATE hidden_history SET ns=NULL,actor=NULL,op=NULL",),
                 ("UPDATE launches SET op='wait' WHERE op='done'",),
                 ("UPDATE launches SET reservation='x' WHERE op='done'",),
                 ("UPDATE launches SET reservation=NULL WHERE op='done'",),
                 ("UPDATE launches SET op=NULL",),
                 ("UPDATE launches SET ns=NULL,actor=NULL WHERE op='done'",),
                 ("UPDATE launches SET ns='x',op='y' WHERE op='done'",),
                 ("UPDATE launches SET op=CAST('secret' AS BLOB) WHERE op='done'",),
                 ("UPDATE tasks SET op=CAST('secret' AS BLOB) WHERE op='wait'",),
                 ("UPDATE tasks SET ticket=(SELECT ticket FROM tasks WHERE op='secret') WHERE op='wait'",),
                 ("UPDATE hidden_history SET op=NULL",
                  "UPDATE launches SET op=NULL,reservation=NULL WHERE op='secret'"),
                 ("UPDATE hidden_history SET op='zz'", "UPDATE launches SET op='zz' WHERE op='secret'",
                  "UPDATE tasks SET op=CAST('secret' AS BLOB) WHERE op='wait'"),
                 ("INSERT INTO tasks VALUES('elsewhere','peer','broken','{')",),
                 *((f"DELETE FROM tasks WHERE op='{name}'",) for name in ("done", "secret")),
                 ("DELETE FROM tasks WHERE op='secret'", "DELETE FROM launches WHERE op='secret'")]
        for table in ("tasks", "launches", "hidden_history"):
            for column in ("ns", "actor", "op"):
                for value in ("'other'", "x'00ff'", "NULL", "CAST(x'ff' AS TEXT)", f"CAST({column} AS BLOB)"):
                    for name in {"tasks": ("done", "wait", "secret"), "launches": ("done", "secret")}.get(table, ("secret",)):
                        cases.append((f"UPDATE {table} SET {column}={value} WHERE op='{name}'",))
        for case in cases:
            self.assertEqual(self.damaged(*case), {"state": "reconcile"}, case)

    def shared(self, *statements):
        """Lists of the worker and its peer in one ledger after the damage. Each has a finished and an idle operation."""
        self.copies = getattr(self, "copies", 0) + 1
        path = self.path.with_name(f"shared-{self.copies}.sqlite")
        ctrl, mine, theirs = r.Control(path), self.t, replace(self.t, actor="peer")
        for t, names in ((mine, ("done", "wait", "secret")), (theirs, ("ended", "idle", "hushed"))):
            for name in names:
                t = replace(t, operation=name, reservation=f"lease-{name}")
                ctrl.register(t)
                if name in ("secret", "hushed"):
                    ctrl.set_history(t, readable=False)
                if name not in ("wait", "idle"):
                    with r.transaction(path) as db:
                        db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'finished',1,2,0)",
                                   (t.namespace, t.actor, name, t.pool, t.reservation))
        with r.closing(r.sqlite3.connect(path)) as db:
            for statement in statements:
                db.execute(statement)
            db.commit()
        return [r.Receiver(path, *self.ids[:3], actor, verify=lambda: "base").operations() for actor in ("worker", "peer")]

    def test_operations_confines_damage_only_when_both_copies_name_the_same_other_actor(self):
        mine, theirs = self.shared()
        self.assertEqual(self.summary(mine), {"unprocessed": [("wait", "unprocessed")], "confirmed": [("done", "finished")],
                                              "unresolved": []})
        stop = {"state": "reconcile"}
        for statement in ("UPDATE tasks SET ticket=ticket||' ' WHERE op='ended'",
                          "UPDATE tasks SET ticket=replace(ticket,'\"ended\"','\"idle\"') WHERE op='ended'",
                          "UPDATE tasks SET ticket=replace(ticket,'\"launch\"','\"other\"') WHERE op='ended'",
                          "UPDATE tasks SET ticket=CAST(ticket AS BLOB) WHERE op='hushed'",
                          "UPDATE tasks SET op='x' WHERE op='ended'", "UPDATE tasks SET op=NULL WHERE op='ended'",
                          "UPDATE tasks SET op=CAST(op AS BLOB) WHERE op='idle'",
                          "UPDATE launches SET op='x' WHERE op='ended'", "UPDATE launches SET op=NULL WHERE op='hushed'",
                          "UPDATE launches SET op=CAST(op AS BLOB) WHERE op='ended'",
                          "UPDATE launches SET op='idle' WHERE op='ended'",
                          "UPDATE launches SET reservation='lease-idle' WHERE op='ended'",
                          "DELETE FROM tasks WHERE op='idle'"):
            expected = [mine, stop if "DELETE" not in statement else dict(theirs, unprocessed=[])]
            self.assertEqual(self.shared(statement), expected, statement)
        for statements in (
                # One copy is lost, so the row might be anybody's.
                *((f"UPDATE tasks SET {change} WHERE op='idle'",) for change in (
                    "ticket='{'", "ticket='{}'", "ticket='[]'", "ticket=CAST(x'ff' AS TEXT)", "actor='x'", "actor=NULL",
                    "actor=CAST(actor AS BLOB)", "ns='x'", "ns=replace(ns,' ','')", "ns=CAST(ns AS BLOB)")),
                *((f"UPDATE launches SET {change} WHERE op='ended'",) for change in (
                    "reservation='x'", "reservation=NULL", "reservation=CAST(reservation AS BLOB)", "actor='x'",
                    "actor=NULL", "ns='x'", "op=NULL,reservation=NULL")),
                ("UPDATE hidden_history SET op='x' WHERE op='hushed'",), ("DELETE FROM tasks WHERE op='hushed'",),
                ("DELETE FROM tasks WHERE op='ended'",),
                ("INSERT INTO pending_starts SELECT ns,'lease-idle',x'00' FROM launches WHERE op='ended'",),
                # SQLite may quote these bytes like the text that they encode.
                ("UPDATE tasks SET actor=CAST('gworker' AS BLOB) WHERE op='wait'",),
                ("UPDATE launches SET reservation=x'b7'||CAST(reservation AS BLOB) WHERE op='ended'",
                 "UPDATE launches SET reservation=CAST(reservation AS BLOB) WHERE op='ended'"),
                *((f"UPDATE tasks SET ns=replace(ns,'\"{name}\"','\"x\"') WHERE op='wait'",)
                  for name in ("tenant", "contract", "project")),
                # The copies name two actors. A started operation must not look unprocessed to either.
                ("UPDATE tasks SET actor='peer' WHERE op='wait'",), ("UPDATE tasks SET actor='worker' WHERE op='idle'",),
                ("UPDATE tasks SET ticket=replace(ticket,'\"peer\"','\"worker\"') WHERE op='idle'",),
                ("UPDATE launches SET actor='peer' WHERE op='done'",), ("UPDATE launches SET actor='peer',op='idle' WHERE op='done'",),
                ("UPDATE launches SET actor='worker' WHERE op='ended'",),
                ("UPDATE launches SET reservation='lease-wait' WHERE op='ended'",),
                # Both actors registered this reservation.
                ("UPDATE tasks SET ticket=replace(ticket,'lease-wait','lease-ended') WHERE op='wait'",
                 "UPDATE launches SET op='x' WHERE op='ended'")):
            self.assertEqual(self.shared(*statements), [stop, stop], statements)
        # The owner is stopped by any change to a visible registration and by the identity of a hidden one.
        for change in ("replace(ticket,'\"plan\": ','\"plan\":  ')", "replace(ticket,'\"plan\": ','\"more\": \"\", \"plan\": ')",
                       "replace(ticket,'\"step\": \"test\"','\"step\": \"x\"')"):
            self.assertEqual(self.shared(f"UPDATE tasks SET ticket={change} WHERE op='wait'"), [stop, theirs], change)
        self.assertEqual(self.shared("UPDATE tasks SET ticket='x'||ticket WHERE op='secret'"), [stop, stop])
        self.assertEqual(self.shared("UPDATE tasks SET ticket=ticket||' ' WHERE op='secret'"), [stop, theirs])
        self.assertEqual(self.shared("UPDATE launches SET op=NULL WHERE op='secret'"), [stop, theirs])
        self.assertEqual(self.shared("UPDATE tasks SET ticket=replace(ticket,'\"secret\"','\"wait\"') WHERE op='secret'"),
                         [stop, theirs])
        # A hidden operation that never started has no receipt to compare. Its reservation must still be a text.
        for op, expected in (("secret", [stop, theirs]), ("hushed", [mine, stop])):
            idle = f"DELETE FROM launches WHERE op='{op}'"
            self.assertEqual(self.shared(idle), [mine, theirs])
            for value in ("null", "5", "true", '["lease"]', '{"a": "lease"}'):
                change = f"""UPDATE tasks SET ticket=replace(ticket,'"lease-{op}"','{value}') WHERE op='{op}'"""
                self.assertEqual(self.shared(idle, change), expected, change)
            lost = f"""UPDATE tasks SET ticket=replace(ticket,'"reservation": "lease-{op}", ','') WHERE op='{op}'"""
            self.assertEqual(self.shared(idle, lost), [stop, stop])

    def test_operations_parses_only_what_it_shows_or_cannot_prove(self):
        """Time must depend neither on the contents of other rows nor on how many of them are hidden."""
        def parsed(actor="worker"):
            loads, dumps = r.json.loads, r.json.dumps
            receiver = r.Receiver(self.path, *self.ids[:3], actor, verify=lambda: "base")
            with (patch.object(r.json, "loads", side_effect=loads) as calls,
                  patch.object(r.json, "dumps", side_effect=dumps) as quotes):
                listed = receiver.operations()
            self.assertEqual(listed["state"], "listed")
            self.quotes = quotes.call_count
            return calls.call_count, sum(len(listed[x]) for x in ("unprocessed", "confirmed", "unresolved"))

        before = parsed()
        self.assertEqual(before[1], 1)
        quotes = self.quotes
        for i in range(20):
            t = replace(self.t, actor=("worker", "peer")[i % 2], operation=f"plain-{i}", reservation=f"lease-{i}")
            self.ctrl.register(t)
            self.ctrl.set_history(t, readable=t.actor == "peer")
            with r.transaction(self.path) as db:
                db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'finished',1,2,0)",
                           (t.namespace, t.actor, t.operation, t.pool, t.reservation))
        self.assertEqual(parsed(), before)
        self.assertEqual(self.quotes, quotes)  # Nor is any function called back for plain names.
        names = ["a\0b", "日本", "😀", 'q"x', "b\\s", "d\x7f", "n\nl", '", "plan": "', "*?[a]", "é'", "x\u2028y", "{0}"]
        for name in names:
            for t in (replace(self.t, actor=name, operation=name), replace(self.t, operation=name)):
                t = replace(t, reservation=f"{name}-{t.actor}")
                self.ctrl.register(t)
                self.ctrl.set_history(t, readable=t.actor == name)
                with r.transaction(self.path) as db:
                    db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'finished',1,2,0)",
                               (t.namespace, t.actor, name, t.pool, t.reservation))
        self.assertEqual(parsed(), before)
        for name in names:
            self.assertEqual(parsed(name), before, name)
        elsewhere = replace(self.t, project="計画", operation="日本")
        self.ctrl.register(elsewhere)
        listed = r.Receiver(self.path, *self.ids[:2], "計画", "worker", verify=lambda: "base").operations()
        self.assertEqual(self.summary(listed)["unprocessed"], [("日本", "unprocessed")])

    def test_operations_does_the_same_work_whoever_owns_the_hidden_operations(self):
        """Count SQLite instructions instead of time, which also depends on other programs."""
        connect, work = r.sqlite3.connect, {}
        for owner in ("worker", "friend"):
            path = self.path.with_name(f"{owner}.sqlite")
            with r.transaction(r.Control(path).path) as db:
                for i in range(400):
                    t = replace(self.t, actor=owner, operation=f"op-{i}", reservation=f"lease-{i}")
                    if i == 0:
                        t = replace(t, actor="worker")
                    key = t.namespace, t.actor, t.operation
                    db.execute("INSERT INTO tasks VALUES(?,?,?,?)", (*key, t.encode()))
                    db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'finished',1,2,0)", (*key, t.pool, t.reservation))
                    if i:
                        db.execute("INSERT INTO hidden_history VALUES(?,?,?)", key)
            steps = []

            def counted(*args, **options):
                db = connect(*args, **options)
                db.set_progress_handler(lambda: steps.append(1) and None, 10)
                return db

            with patch.object(r.sqlite3, "connect", counted):
                listed = r.Receiver(path, *self.ids, verify=lambda: "base").operations()
            self.assertEqual(self.summary(listed)["confirmed"], [("op-0", "finished")])
            work[owner] = 10 * len(steps)
        self.assertLess(abs(work["worker"] - work["friend"]), 200, work)  # Less than one instruction per hidden operation.

    def test_operations_lists_a_ledger_whose_lost_key_constraint_let_nothing_repeat(self):
        for table in ("tasks", "hidden_history", "launches", "pending_starts"):
            loose = (f"CREATE TABLE loose AS SELECT * FROM {table}", f"DROP TABLE {table}", f"ALTER TABLE loose RENAME TO {table}")
            self.assertEqual(self.shared(*loose), self.shared(), table)
            # An index that leaves rows out does not replace the constraint.
            key = "ns,reservation" if table == "pending_starts" else "ns,actor,op"
            copy = (f"INSERT INTO {table} SELECT * FROM {table}" if table != "pending_starts" else
                    "INSERT INTO pending_starts SELECT ns,reservation,x'00' FROM launches")
            index = f"CREATE UNIQUE INDEX some ON {table}({key}) WHERE 0"
            for some in (index, index.replace("UNIQUE ", "").replace(" WHERE 0", "")):
                self.assertEqual(self.shared(*loose, some, copy, copy), [{"state": "reconcile"}] * 2, (table, some))
            if table == "tasks":  # Nor does one that also covers an expression.
                index = "CREATE UNIQUE INDEX some ON tasks(ns,actor,op,ticket||'')"
                copy = """INSERT INTO tasks SELECT ns,actor,op,replace(ticket,'"assignment": "','"assignment": "x')
                    FROM tasks WHERE op='wait'"""
                self.assertEqual(self.shared(*loose, index, copy), [{"state": "reconcile"}] * 2)

    def test_operations_reconciles_only_the_operation_whose_receipt_is_impossible(self):
        now = r.now_ms()
        ended = ("finished", "historical", "stopped", "timeout")
        good = [("claimed", None, None, None), ("unused", None, None, None), ("running", 0, None, None),
                ("running", now, None, None), *((state, *v) for state in ended for v in ((0, now, 0), (5, 5, -9), (1, 2, -64), (1, 2, 2**32 - 1)))]
        bad = [(state, *v) for state in ended for v in (
                   (None, 2, 0), (1, None, 0), (1, 2, None), (None, None, None), (2, 1, 0), (-5, -1, 0), (-1, 2, 0),
                   (1, now + 1, 0), (now + 1, now + 2, 0), ("x", 2, 0), (1, 2, b"0"), (1.5, 2, 0),
                   (1, 2, -65), (1, 2, 2**32), (1, 2, 2**62))]
        bad += [(state, *v) for state in ("claimed", "unused") for v in ((1, None, None), (None, 2, None), (None, None, 0))]
        bad += [("running", *v) for v in ((None, None, None), (1, 2, None), (1, None, 0), (None, 2, 0),
                                          (-1, None, None), (now + 1, None, None))]
        bad += [(state, 1, 2, 0) for state in (None, "other", b"finished")]
        with patch.object(r, "now_ms", return_value=now):
            for launch in good + bad:
                listed = self.damaged(launch=launch)
                entry, = listed["confirmed"] + listed["unresolved"]
                self.assertEqual(listed["unprocessed"][0]["operation"], "wait")
                self.assertEqual(entry["operation"], "done")
                self.assertEqual(entry in listed["confirmed"], launch in good and launch[0] == "finished", launch)
                self.assertEqual(entry["state"], launch[0] if launch in good else "reconcile", launch)
                self.assertEqual("code" in entry, launch in good, launch)
            for state, pool in (("finished", "'x'"), ("finished", "NULL"), ("finished", "CAST(pool AS BLOB)"),
                                ("finished", "CAST(x'ff' AS TEXT)"), ("unused", "'weekly'")):
                listed = self.damaged(f"UPDATE launches SET pool={pool} WHERE op='done'",
                                      launch=(state, *((1, 2, 0) if state == "finished" else (None,) * 3)))
                self.assertEqual(self.summary(listed), {"unprocessed": [("wait", "unprocessed")], "confirmed": [],
                                                        "unresolved": [("done", "reconcile")]}, (state, pool))

    def test_operations_rejects_repeated_or_detached_records_in_any_row_order(self):
        def unkeyed(table, *more):
            return (f"CREATE TABLE loose AS SELECT * FROM {table}", f"DROP TABLE {table}",
                    f"ALTER TABLE loose RENAME TO {table}", *more)

        copy = "INSERT INTO launches SELECT ns,actor,op,pool,reservation,{} FROM launches WHERE op='done'"
        start = "INSERT INTO pending_starts SELECT ns,reservation,x'00' FROM launches WHERE op='done'"
        running, finished = "'running',1,NULL,NULL", "'finished',1,2,0"
        cases = [(unkeyed("launches", copy.format(finished)), ("running", 1, None, None)),
                 (unkeyed("launches", copy.format(running)), ("finished", 1, 2, 0)),
                 (unkeyed("launches", copy.format(finished)), ("finished", 1, 2, 0)),
                 # Two operations may be registered for one reservation, but only one can have used it.
                 (unkeyed("launches", "UPDATE tasks SET ticket=replace(ticket,'lease-wait','lease-done') WHERE op='wait'",
                          copy.replace("actor,op", "actor,'wait'").format(finished)), ("finished", 1, 2, 0)),
                 (unkeyed("tasks", "INSERT INTO tasks SELECT * FROM tasks WHERE op='done'"), ("finished", 1, 2, 0)),
                 (unkeyed("hidden_history", "INSERT INTO hidden_history SELECT * FROM hidden_history"), ("finished", 1, 2, 0)),
                 (unkeyed("pending_starts", start, start), ("claimed", None, None, None)),
                 *(((start, f"UPDATE pending_starts SET {change}"), ("claimed", None, None, None))
                   for change in ("reservation='x'", "reservation=NULL", "ns='x'", "ns=NULL", "reservation='lease-wait'",
                                  "reservation=CAST(reservation AS BLOB)", "reservation=CAST(x'ff' AS TEXT)")),
                 ((start, "DELETE FROM launches WHERE op='done'"), ("claimed", None, None, None)),
                 (("CREATE TABLE watch_record(ns)",), ("finished", 1, 2, 0))]
        for statements, launch in cases:
            self.assertEqual(self.damaged(*statements, launch=launch), {"state": "reconcile"}, (statements, launch))

        # A pending start belongs to an unsettled claim and to nothing else.
        for launch in (("claimed", None, None, None), ("running", 1, None, None), ("unused", None, None, None),
                       *((state, 1, 2, 0) for state in ("finished", "historical", "stopped", "timeout"))):
            self.assertEqual(self.summary(self.damaged(start, launch=launch)), {
                "unprocessed": [("wait", "unprocessed")], "confirmed": [],
                "unresolved": [("done", "claimed" if launch[0] == "claimed" else "reconcile")]}, launch)
        self.assertEqual(self.summary(self.damaged("DROP TABLE pending_starts"))["confirmed"], [("done", "finished")])

    def supervised_stages(self):
        """Run one supervised check and keep a copy of both ledgers after every step."""
        from supervised import Watch
        watch = Watch(self.path, "owner", r.os.getpid())
        receiver = r.Receiver(self.path, *self.ids, witness=watch)
        stages = {}

        def keep(name):
            stages[name] = self.path.read_bytes(), watch.side.read_bytes()

        def around(call, before=None, after=None):
            def run(*args):
                if before:
                    keep(before)
                result = call(*args)
                if after:
                    keep(after)
                return result
            return run

        self.ctrl.register(replace(self.t, operation="idle", reservation="lease-idle"))
        with (patch.object(watch, "permit", around(watch.permit, "waiting", "permitted")),
              patch.object(receiver, "_wait", around(receiver._wait, "started")),
              patch.object(receiver, "_record_exit", around(receiver._record_exit, "exited", "settled")),
              patch.dict(r.COMMANDS, test=("-c", "pass"))):
            self.assertEqual(receiver.dispatch("op")["state"], "finished")
        return stages

    def paired_list(self, stage, *statements):
        """List a copied pair after the same damage to both sides, or to the named side only."""
        self.copies = getattr(self, "copies", 0) + 1
        path = self.path.with_name(f"paired-{self.copies}.sqlite")
        files = {"main": path, "observer": path.with_name(path.name + ".watch")}
        for file, data in zip(files.values(), stage):
            file.write_bytes(data)
        with r.closing(r.sqlite3.connect(path)) as db:
            db.execute("ATTACH DATABASE ? AS observer", (str(files["observer"]),))
            for statement in statements:
                for side in files if "{side}" in statement else (None,):
                    db.execute(statement.format(side=side))
            db.commit()
        return r.Receiver(path, *self.ids)

    def test_operations_confirms_only_an_exit_that_both_supervision_records_describe(self):
        stages = self.supervised_stages()
        normal = {"waiting": "claimed", "permitted": "claimed", "started": "running", "exited": "running",
                  "settled": "finished"}
        self.assertEqual(list(stages), list(normal))

        def listed(stage, *statements):
            result = self.summary(self.paired_list(stages[stage], *statements).operations())
            self.assertEqual(result.pop("unprocessed"), [("idle", "unprocessed")])
            return result

        def unresolved(state):
            return {"confirmed": [], "unresolved": [("op", state)]}

        for stage, state in normal.items():
            self.assertEqual(listed(stage), {"confirmed": [("op", state)], "unresolved": []} if stage == "settled"
                             else unresolved(state), stage)
            # Only the receipt claims another outcome.
            for change in ("state='finished',started=1,finished=2,code=0", "state='stopped',started=1,finished=2,code=0",
                           "state='running',started=1,finished=NULL,code=NULL",
                           "state='unused',pool=NULL,started=NULL,finished=NULL,code=NULL",
                           *(("state='claimed',started=NULL,finished=NULL,code=NULL",) if state != "claimed" else ())):
                self.assertEqual(listed(stage, "UPDATE launches SET " + change), unresolved("reconcile"), (stage, change))

        both, one = "UPDATE {side}.watch_record SET ", "UPDATE observer.watch_record SET "
        # Outcomes that the host and its recovery really record.
        reaped = both + "reaped=-9"
        # Recovery copies the observed end into the receipt, before the grant expires.
        recovered = "UPDATE launches SET finished=(SELECT ended FROM main.watch_record)"
        unused = "UPDATE launches SET state='unused',pool=NULL"
        for stage, state, statements in (
                ("waiting", "unused", (unused, reaped)),
                ("settled", "historical", ("UPDATE launches SET state='historical'",)),
                ("settled", "stopped", ("UPDATE launches SET state='stopped',code=-9", both + "outcome='stopped',code=-9", reaped, recovered)),
                ("settled", "timeout", ("UPDATE launches SET state='timeout'", both + "outcome='timeout',reaped=75", recovered))):
            self.assertEqual(listed(stage, *statements), unresolved(state), statements)
        for statements in ((recovered, both + "reaped=75,expires=ended+1"), (recovered, reaped),
                           ("UPDATE launches SET code=255", both + "code=255"), (both + "expires=started",)):
            self.assertEqual(listed("settled", *statements), {"confirmed": [("op", "finished")], "unresolved": []}, statements)

        for stage, statements in (
                *(("settled", (one + change,)) for change in (
                    "phase='started'", "child=child+1", "started=started-1", "ended=ended-1", "code=1", "outcome='stopped'",
                    "reaped=-9", "owner='other'", "receiver=receiver+1", "expires=expires+1")),
                *(("settled", (both + change,)) for change in (
                    "phase='started'", "phase=NULL", "phase=CAST(x'ff' AS TEXT)", "child=NULL", "child=0", "child='x'",
                    "started=NULL", "started=started-1", "ended=NULL", "ended='x'", "ended=started-1", "ended=ended+60000",
                    "code=1", "code=NULL", "outcome='stopped'", "outcome=NULL", "reaped=0")),
                # The receiver is alive when it starts the check, so they never share a number.
                *((stage, (both + "child=receiver",)) for stage in ("started", "exited", "settled")),
                *((stage, (both + change,)) for stage in normal for change in (
                    "receiver=NULL", "receiver=0", "receiver=-1", "receiver='x'", "receiver=receiver+0.5", "owner=NULL",
                    "owner=''", "owner=CAST(owner AS BLOB)", "expires=NULL", "expires='x'", "expires=expires+0.5")),
                # Supervision runs on Linux only, where no exit code exceeds 255.
                ("settled", ("UPDATE launches SET code=256", both + "code=256")),
                ("exited", (both + "code=256",)), ("exited", (both + "code=-65",)),
                ("settled", (reaped, "UPDATE launches SET finished=(SELECT ended+1 FROM main.watch_record)")),
                ("settled", (recovered, both + "reaped=75,expires=ended")),
                ("settled", (recovered, reaped, "UPDATE launches SET state='historical'")),
                ("settled", ("UPDATE launches SET code=1",)), ("settled", ("UPDATE launches SET started=started-1",)),
                ("settled", ("UPDATE launches SET state='historical'", both + "outcome='stopped'")),
                *(("exited", (both + change,)) for change in (
                    "ended=ended+60000", "ended=started-1", "outcome='other'", "code=NULL", "reaped=-9")),
                *(("started", (both + change,)) for change in (
                    "ended=started", "code=0", "outcome='finished'", "child=-1", "reaped=-9", "started=started+1")),
                *(("permitted", (both + change,)) for change in ("child=1", "started=1", "outcome='finished'", "reaped=-9")),
                ("waiting", (unused,)), ("permitted", (unused, reaped)),
                ("waiting", ("INSERT INTO pending_starts SELECT ns,reservation,x'00' FROM launches",))):
            self.assertEqual(listed(stage, *statements), unresolved("reconcile"), (stage, statements))

        repeated = ("CREATE TABLE {side}.loose AS SELECT * FROM {side}.watch_record", "DROP TABLE {side}.watch_record",
                    "ALTER TABLE {side}.loose RENAME TO watch_record",
                    "INSERT INTO {side}.watch_record SELECT * FROM {side}.watch_record")
        self.assertEqual(self.paired_list(stages["settled"], *repeated).operations(), {"state": "reconcile"})
        second = ("INSERT INTO launches SELECT ns,actor,'idle',pool,'lease-idle',state,started,finished,code FROM launches",
                  """INSERT INTO {side}.watch_record SELECT t.ns,t.actor,t.op,'lease-idle',w.owner,w.receiver,t.ticket,w.expires,
                     w.phase,w.child,w.started,w.ended,w.code,w.outcome,w.reaped
                     FROM tasks t, {side}.watch_record w WHERE t.op='idle' AND w.op='op'""")
        host = self.paired_list(stages["settled"], *second)
        self.assertEqual(self.summary(host.operations())["confirmed"], [("idle", "finished"), ("op", "finished")])
        for side in ("main", "observer"):
            host = self.paired_list(stages["settled"], *second, f"DELETE FROM {side}.watch_record WHERE op='idle'")
            for actor in ("worker", "peer"):
                self.assertEqual(r.Receiver(host.path, *self.ids[:3], actor).operations(), {"state": "reconcile"}, side)
        for statement in (*(target + change for target in (both, one, "UPDATE main.watch_record SET ") for change in (
                              "reservation='x'", "reservation=NULL", "ticket=ticket||' '", "ticket=NULL", "op='x'",
                              "op='idle'", "op=NULL", "actor='x'", "ns=CAST(ns AS BLOB)")),
                          "DELETE FROM observer.watch_record", "DELETE FROM main.watch_record", "DELETE FROM launches",
                          "DROP TABLE observer.watch_record"):
            host = self.paired_list(stages["settled"], statement)
            for actor in ("worker", "peer"):  # Nobody sees a list, not even without operations.
                self.assertEqual(r.Receiver(host.path, *self.ids[:3], actor).operations(), {"state": "reconcile"}, statement)

    def test_operations_leaves_no_file_when_the_supervision_ledger_disappears(self):
        from supervised import Watch
        host = self.paired_list(self.supervised_stages()["settled"])
        side = Watch(host.path, "owner", 1).side

        def vanish(*_):
            side.unlink()
            return False

        with patch.object(r.os.path, "samefile", side_effect=vanish):
            self.assertEqual(host.operations(), {"state": "reconcile"})
        self.assertFalse(side.exists())

    def test_operations_recovers_both_ledgers_from_an_interrupted_write(self):
        host = self.paired_list(self.supervised_stages()["settled"])
        expected = host.operations()
        subprocess.run([sys.executable, "-c", """import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute("ATTACH DATABASE ? AS observer", (sys.argv[1] + ".watch",))
db.execute("PRAGMA main.cache_size=1")
db.execute("PRAGMA observer.cache_size=1")
db.execute("BEGIN IMMEDIATE")
db.execute("DELETE FROM tasks")
for i in range(300):
    db.execute("INSERT INTO plans VALUES(?,'r',?,'')", (str(i), "x" * 2000))
    db.execute("INSERT INTO observer.watch_pair VALUES(?)", (str(i) + "x" * 2000,))
os._exit(0)""", str(host.path)], check=True)
        for name in (host.path.name, host.path.name + ".watch"):
            self.assertTrue(host.path.with_name(name + "-journal").exists())
        self.assertEqual(host.operations(), expected)

    def test_operations_lets_writers_commit_while_it_compares_records(self):
        self.ctrl.register(replace(self.t, operation="late", reservation="lease-late"))
        ticket, commits = r.Ticket, []

        def compare(**fields):
            with r.closing(r.sqlite3.connect(self.path, timeout=0)) as db:
                db.execute("UPDATE budgets SET capacity=capacity+1")
                db.commit()
            commits.append(fields["operation"])
            return ticket(**fields)

        with patch.object(r, "Ticket", compare):
            listed = self.rec.operations()
        self.assertEqual(self.summary(listed)["unprocessed"], [("late", "unprocessed"), ("op", "unprocessed")])
        self.assertEqual(sorted(commits), ["late", "op"])

    def test_supervised_entry_lists_or_reconciles_like_the_direct_entry(self):
        folder = Path(r.__file__).resolve().parent
        missing = self.path.with_name("missing.sqlite")
        for path, state in ((self.path, "listed"), (missing, "reconcile")):
            direct, supervised = [subprocess.run(
                [sys.executable, "-B", str(folder / name), *host, str(path), *self.ids, "operations"],
                capture_output=True, text=True) for name, host in (("runtime.py", ()), ("supervised.py", ("--receiver", "owner")))]
            self.assertEqual((supervised.returncode, supervised.stdout), (0, direct.stdout), supervised.stderr)
            self.assertEqual(json.loads(direct.stdout)["state"], state)
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()), [self.path.name])

    def test_operations_lists_ledgers_that_normal_use_leaves_behind(self):
        """Shared and released reservations, other scopes and withdrawn history are no damage."""
        self.ctrl.limit(self.t, 10)
        peer = replace(self.t, actor="peer")  # A handoff keeps the operation and its reservation.
        other = replace(self.t, project="elsewhere")
        sharing = replace(self.t, operation="sharing")
        for t in (peer, other, sharing, replace(self.t, operation="idle", reservation="lease-idle")):
            self.ctrl.register(t)
        self.ctrl.register(self.t)
        self.ctrl.set_history(peer, readable=False)
        self.ctrl.set_history(other, readable=False)
        self.ctrl.set_history(other, readable=True)
        with patch.dict(r.COMMANDS, test=("-c", "pass")):
            self.assertEqual(self.rec.dispatch("op")["state"], "finished")
            self.allow(sharing)
            self.assertEqual(self.rec.dispatch("sharing"), {"state": "held", "reason": "reservation"})
            held = replace(self.t, operation="withdrawn", reservation="lease-withdrawn")
            self.allow(held)
            changed = r.Receiver(self.path, *self.ids, verify=lambda: "changed")
            self.assertEqual(changed.dispatch("withdrawn"), {"state": "held", "reason": "target_changed"})
        self.assertEqual(self.summary(self.rec.operations()), {
            "unprocessed": [(name, "unprocessed") for name in ("idle", "sharing", "withdrawn")],
            "confirmed": [("op", "finished")], "unresolved": []})
        empty = {"state": "listed", "unprocessed": [], "confirmed": [], "unresolved": []}
        self.assertEqual(r.Receiver(self.path, *self.ids[:3], "peer").operations(), empty)
        elsewhere = r.Receiver(self.path, *self.ids[:2], "elsewhere", "worker").operations()
        self.assertEqual([x["operation"] for x in elsewhere["unprocessed"]], ["op"])

    def test_operations_pins_scope_to_the_supplied_verifier(self):
        import handoff as ho
        scope = ho.Scope("p", "r", "sub", "dep", ho.platform.python_version(), r.COMMANDS["test"], ("alice",))
        scoped = replace(self.t, operation="scoped", reservation="lease-scoped", target=ho.pin(scope, 1, "host-base"))
        self.ctrl.register(scoped)
        ho.observe(self.path, scoped, scope, 1)
        for base, current in (("host-base", True), ("other-base", False)):
            listed = r.Receiver(self.path, *self.ids, verify=lambda: base).operations()
            self.assertEqual({x["operation"]: x["current"] for x in listed["unprocessed"]},
                             {"op": False, "scoped": current})
        with r.closing(r.sqlite3.connect(self.path)) as db:  # Which of two observations is current depends on row order.
            for statement in ("CREATE TABLE loose AS SELECT * FROM observed", "INSERT INTO loose SELECT * FROM observed",
                              "DROP TABLE observed", "ALTER TABLE loose RENAME TO observed"):
                db.execute(statement)
            db.commit()
        self.assertEqual(r.Receiver(self.path, *self.ids, verify=lambda: "host-base").operations(), {"state": "reconcile"})

    def test_operations_reconciles_any_verifier_failure_or_unusable_ledger(self):
        for error in (IndexError, LookupError, ZeroDivisionError, OverflowError, AssertionError, ImportError, MemoryError):
            with self.subTest(error=error.__name__):
                def verify():
                    raise error("unavailable")
                self.assertEqual(r.Receiver(self.path, *self.ids, verify=verify).operations(), {"state": "reconcile"})
        nobody = r.Receiver(self.path, *self.ids[:3], "nobody")
        self.assertEqual(nobody.operations(), {"state": "listed", "unprocessed": [], "confirmed": [], "unresolved": []})
        with r.closing(r.sqlite3.connect(self.path)) as db:
            db.execute("ALTER TABLE launches DROP COLUMN code")
        self.assertEqual(nobody.operations(), {"state": "reconcile"})
        # The ledger disappears between the check and the connection.
        gone = self.path.with_name("gone.sqlite")
        with patch.object(Path, "is_file", return_value=True):
            self.assertEqual(r.Receiver(gone, *self.ids).operations(), {"state": "reconcile"})
        self.assertFalse(gone.exists())

    def test_operations_opens_any_file_name_and_recovers_an_interrupted_write(self):
        path = self.path.with_name("a b%20#é.sqlite")
        path.write_bytes(self.path.read_bytes())
        expected = self.rec.operations()
        self.assertEqual([x["operation"] for x in expected["unprocessed"]], ["op"])
        self.assertEqual(r.Receiver(path, *self.ids).operations(), expected)
        # A killed writer leaves changed pages and a journal. Listing must still roll them back.
        subprocess.run([sys.executable, "-c", """import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute("PRAGMA cache_size=1")
db.execute("BEGIN IMMEDIATE")
db.execute("DELETE FROM tasks")
for i in range(300):
    db.execute("INSERT INTO plans VALUES(?,'r',?,'')", (str(i), "x" * 2000))
os._exit(0)""", str(path)], check=True)
        self.assertTrue(path.with_name(path.name + "-journal").exists())
        self.assertEqual(r.Receiver(path, *self.ids).operations(), expected)

    def test_operations_rejects_incomplete_or_inconsistent_launches_and_reads_snapshot(self):
        self.ctrl.limit(self.t, 10)
        bad_launches = {
            "no-started": ("finished", None, 2, 0),
            "no-finished": ("finished", 1, None, 0),
            "no-code": ("finished", 1, 2, None),
            "reversed-time": ("finished", 5, 2, 0),
            "null-state": (None, 1, 2, 0),
            "upper-state": ("FINISHED", 1, 2, 0),
            "blob-code": ("stopped", 1, 2, b"\xff"),
        }
        for name, (state, started, finished, code) in bad_launches.items():
            t = replace(self.t, operation=name, reservation=f"lease-{name}")
            self.ctrl.register(t)
            with r.transaction(self.path) as db:
                db.execute("INSERT INTO launches VALUES(?,?,?,?,?,?,?,?,?)",
                           (t.namespace, t.actor, name, t.pool, t.reservation, state, started, finished, code))
        listed = self.rec.operations()
        self.assertEqual(listed["confirmed"], [])
        self.assertEqual([x["operation"] for x in listed["unprocessed"]], ["op"])
        unresolved = {x["operation"]: x["state"] for x in listed["unresolved"]}
        self.assertEqual(unresolved, {name: "reconcile" for name in bad_launches})

        # Same-timestamp receipt (finished == started) must be confirmed;
        # another actor's finished receipt with the same operation ID must not leak in.
        same_ts = replace(self.t, operation="same-ts", reservation="lease-same-ts")
        self.ctrl.register(same_ts)
        self.ctrl.register(replace(self.t, actor="other-actor", reservation="lease-other"))
        with r.transaction(self.path) as db:
            db.execute("INSERT INTO launches VALUES(?,?,?,?,?,?,?,?,?)",
                       (same_ts.namespace, same_ts.actor, "same-ts", same_ts.pool,
                        same_ts.reservation, "finished", 5, 5, 0))
            db.execute("INSERT INTO launches VALUES(?,?,?,?,?,?,?,?,?)",
                       (self.t.namespace, "other-actor", "op", self.t.pool,
                        "lease-other", "finished", 1, 2, 0))
        res_ts = self.rec.operations()
        self.assertEqual([x["operation"] for x in res_ts["confirmed"]], ["same-ts"])
        self.assertEqual([x["operation"] for x in res_ts["unprocessed"]], ["op"])

        # Uncommitted BEGIN IMMEDIATE write must not block or leak into operations().
        with r.closing(r.sqlite3.connect(self.path, isolation_level=None, timeout=3)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("INSERT INTO tasks VALUES(?,?,?,?)",
                           (self.t.namespace, self.t.actor, "uncommitted",
                            replace(self.t, operation="uncommitted", reservation="lease-u").encode()))
            snap = self.rec.operations()
            writer.execute("ROLLBACK")
        self.assertEqual([x["operation"] for x in snap["unprocessed"]], ["op"])

        # A commit from another connection after BEGIN must not leak into the same WAL read snapshot.
        with r.closing(r.sqlite3.connect(self.path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
        orig_check_pair = r.check_pair
        def inject_commit(db, **options):
            res = orig_check_pair(db, **options)
            with self.assertRaises(r.OperationalError):
                db.execute("DELETE FROM tasks")  # The list cannot write, even by mistake.
            late = replace(self.t, operation="late-commit", reservation="lease-late")
            with r.closing(r.sqlite3.connect(self.path, isolation_level=None, timeout=3)) as other:
                other.execute("INSERT INTO tasks VALUES(?,?,?,?)",
                              (late.namespace, late.actor, late.operation, late.encode()))
            return res
        with patch.object(r, "check_pair", side_effect=inject_commit):
            snap_mid = self.rec.operations()
        self.assertEqual([x["operation"] for x in snap_mid["unprocessed"]], ["op"])


def _find_json_load_recursion_depth(max_depth=1_000_000):
    """Find the smallest bracket nesting depth that triggers RecursionError in json.loads here."""
    lo, hi = 1, 1024
    while True:
        try:
            r.json.loads("[" * hi + "]" * hi)
        except RecursionError:
            break
        if hi >= max_depth:
            raise RuntimeError(f"json.loads did not raise RecursionError up to depth {max_depth}")
        lo, hi = hi, min(hi * 2, max_depth)
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        try:
            r.json.loads("[" * mid + "]" * mid)
            lo = mid
        except RecursionError:
            hi = mid
    return hi


def _build_nested(depth):
    node = "leaf"
    for _ in range(depth):
        node = [node]
    return node


def _find_safe_plan_depth(load_limit):
    """Find a deep valid nesting depth near the current runtime's json dump/load limit."""
    lo, hi = 1, load_limit
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        try:
            plan = {"plan": "p-probe", "note": _build_nested(mid)}
            encoded = r.json.dumps(plan, sort_keys=True, separators=(",", ":"))
            r.json.loads(encoded)
            lo = mid
        except RecursionError:
            hi = mid
    return max(10, lo - 30)


class DeepNestingIsolation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.LOAD_LIMIT = _find_json_load_recursion_depth()
        fail_depth = cls.LOAD_LIMIT + 64
        cls.DEEP_LIST = "[" * fail_depth + "]" * fail_depth
        cls.DEEP_OBJ = '{"x":' + cls.DEEP_LIST + "}"
        cls.SAFE_DEPTH = _find_safe_plan_depth(cls.LOAD_LIMIT)

    def _setup_ledger(self, tmp):
        path = Path(tmp) / "ledger.db"
        ctrl = r.Control(path)
        plan = {"plan": "p1"}
        snap = {"run": "r1", "plan": r.revision(plan), "as_of": 1}
        t = r.Ticket("tenant", "terms", "project", "worker", "bad-op", "r1",
                     r.revision(plan), "base", "test", "route-1", "res-bad", "pool")
        ctrl.register(t)
        ctrl.publish(t, plan, snap)
        ctrl.grant(t, enabled=True, expires=r.now_ms() + 60000)
        ctrl.limit(t, 2)
        ok_plan = {"plan": "p-ok"}
        ok_snap = {"run": "r-ok", "plan": r.revision(ok_plan), "as_of": 1}
        ok = replace(t, operation="ok-op", run="r-ok", plan=r.revision(ok_plan), reservation="res-ok")
        ctrl.register(ok)
        ctrl.publish(ok, ok_plan, ok_snap)
        ctrl.grant(ok, enabled=True, expires=r.now_ms() + 60000)
        rec = r.Receiver(path, "tenant", "terms", "project", "worker",
                         verify=lambda: "base", commands={"test": ("-c", "pass")})
        return path, ctrl, t, ok, rec

    def test_deep_plan_or_ticket_before_start_returns_reconcile_without_spending_budget(self):
        cases = (
            ("plans.contract", lambda db, t: db.execute(
                "UPDATE plans SET contract=? WHERE ns=? AND run=?", (self.DEEP_LIST, t.namespace, t.run))),
            ("plans.snap", lambda db, t: db.execute(
                "UPDATE plans SET snap=? WHERE ns=? AND run=?", (self.DEEP_OBJ, t.namespace, t.run))),
            ("tasks.ticket", lambda db, t: db.execute(
                "UPDATE tasks SET ticket=? WHERE ns=? AND actor=? AND op=?",
                (self.DEEP_OBJ, t.namespace, t.actor, t.operation))),
        )
        for label, corrupt in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                path, _, t, ok, rec = self._setup_ledger(tmp)
                with r.transaction(path) as db:
                    corrupt(db, t)
                with patch.object(r.subprocess, "Popen") as spawn:
                    self.assertEqual(rec.dispatch(t.operation), {"state": "reconcile"})
                    spawn.assert_not_called()
                # No launch claim or budget consumed, lock is free, and sibling operation succeeds.
                with r.transaction(path) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone()[0], 0)
                with patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}):
                    good = rec.dispatch(ok.operation)
                self.assertEqual((good["state"], good["code"]), ("finished", 0))

    def test_deep_plan_after_start_and_deferred_resume_never_relaunches(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, _, t, _, rec = self._setup_ledger(tmp)
            orig_wait = rec._wait

            def corrupt_during_run(child, ticket):
                out = orig_wait(child, ticket)
                with r.transaction(path) as db:
                    db.execute("UPDATE plans SET contract=? WHERE ns=? AND run=?",
                               (self.DEEP_LIST, ticket.namespace, ticket.run))
                return out

            with (patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}),
                  patch.object(rec, "_wait", side_effect=corrupt_during_run)):
                res = rec.dispatch(t.operation)
            self.assertEqual(res, {"state": "reconcile"})
            with patch.object(r.subprocess, "Popen") as spawn:
                replay = rec.dispatch(t.operation)
                self.assertEqual(replay["state"], "running")
                # Deferred exit settlement hitting RecursionError also returns reconcile without relaunch
                # even when _resume_deferred is called directly (as ProjectReceiver.dispatch does).
                rec._deferred[(r.os.getpid(), *rec.identity, t.operation)] = (
                    r.Receiver._record_exit, (t, replay["started"], 0, "finished"))
                self.assertEqual(rec._resume_deferred(t.operation), {"state": "reconcile"})
                spawn.assert_not_called()

    def test_supervised_recover_skips_only_deeply_nested_record(self):
        import supervised
        from types import SimpleNamespace

        for mode in ("ticket", "plan"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                path, _, bad, ok, _ = self._setup_ledger(tmp)
                watch = supervised.Watch(path, owner="supervisor", receiver=4321)
                with r.transaction(path) as db:
                    watch.claim(db, bad)
                    watch.claim(db, ok)
                    for t, started in ((bad, 100), (ok, 100)):
                        db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'running',?,NULL,NULL)",
                                   (t.namespace, t.actor, t.operation, t.pool, t.reservation, started))
                        watch.write(db, t, "phase='exited',child=?,started=?,ended=?,code=0,outcome='finished'",
                                    5555, started, started + 10)
                    if mode == "ticket":
                        watch.write(db, bad, "ticket=?", self.DEEP_OBJ)
                    else:
                        db.execute("UPDATE plans SET contract=? WHERE ns=? AND run=?",
                                   (self.DEEP_LIST, bad.namespace, bad.run))
                proc = SimpleNamespace(pid=4321, wait=lambda: 75)
                with (patch.object(supervised.signal, "SIGKILL", 9, create=True),
                      patch.object(r, "baseline", return_value="base"),
                      patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}})):
                    watch.recover(proc, set())
                with r.transaction(path) as db:
                    states = {row["op"]: row["state"] for row in db.execute("SELECT op, state FROM launches").fetchall()}
                self.assertEqual(states["bad-op"], "running")
                self.assertEqual(states["ok-op"], "finished")

    def test_deep_plan_in_mcp_project_isolates_one_op_and_other_repo(self):
        import mcp_project
        import project_manifest as manifest

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            entries = []
            for name in ("alpha", "beta"):
                folder = root / name
                folder.mkdir()
                (folder / "manifest.json").write_bytes(b"{}")
                db = root / f"{name}.db"
                ctrl = r.Control(db)
                mcp_project.bind_repository(db, "tenant", "terms", name, str(folder))
                target = manifest.target(folder)
                for op, run in (("bad-op", "r-bad"), ("ok-op", "r-ok")):
                    if name == "beta" and op == "bad-op":
                        continue
                    plan = {"plan": run}
                    snap = {"run": run, "plan": r.revision(plan), "as_of": 1}
                    t = r.Ticket("tenant", "terms", name, "worker", op, run,
                                 r.revision(plan), target, "test", "route", f"res-{op}", "pool")
                    ctrl.register(t)
                    ctrl.publish(t, plan, snap)
                    ctrl.grant(t, enabled=True, expires=r.now_ms() + 60000)
                    ctrl.limit(t, 2)
                entries.append(dict(db=str(db), directory=str(folder), tenant="tenant",
                                    contract="terms", project=name, actor="worker"))
            with r.transaction(root / "alpha.db") as db:
                db.execute("UPDATE plans SET contract=? WHERE run='r-bad'", (self.DEEP_LIST,))
            repos = mcp_project.Repositories(entries)
            with patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}):
                self.assertEqual(repos.dispatch("alpha", "bad-op"),
                                 {"state": "reconcile", "repository": "alpha"})
                self.assertEqual(repos.status("alpha", "bad-op"),
                                 {"state": "not_found", "repository": "alpha"})
                self.assertEqual(repos.dispatch("alpha", "ok-op")["verdict"], "pass")
                self.assertEqual(repos.dispatch("beta", "ok-op")["verdict"], "pass")
            with r.transaction(root / "alpha.db") as db:
                self.assertEqual([row["op"] for row in db.execute("SELECT op FROM launches").fetchall()], ["ok-op"])

    def test_valid_plan_near_recursion_limit_still_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ledger.db"
            ctrl = r.Control(path)
            self.assertGreater(self.SAFE_DEPTH, 300)
            plan = {"plan": "p-deep-valid", "note": _build_nested(self.SAFE_DEPTH)}
            snap = {"run": "r-deep", "plan": r.revision(plan), "as_of": 1}
            t = r.Ticket("tenant", "terms", "project", "worker", "deep-ok", "r-deep",
                         r.revision(plan), "base", "test", "route-1", "res-deep", "pool")
            ctrl.register(t)
            ctrl.publish(t, plan, snap)
            ctrl.grant(t, enabled=True, expires=r.now_ms() + 60000)
            ctrl.limit(t, 1)
            rec = r.Receiver(path, "tenant", "terms", "project", "worker",
                             verify=lambda: "base", commands={"test": ("-c", "pass")})
            with patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}):
                res = rec.dispatch("deep-ok")
            self.assertEqual((res["state"], res.get("code")), ("finished", 0), res)

    def test_depth_search_aborts_when_limit_not_reached(self):
        with patch.object(r.json, "loads", return_value=[]):
            with self.assertRaisesRegex(RuntimeError, "up to depth"):
                _find_json_load_recursion_depth(max_depth=4096)

    def test_damaged_observed_data_before_start_never_spends_budget(self):
        import handoff
        import platform

        scope = handoff.Scope("prod", "repo", "src", "dep", platform.python_version(), r.COMMANDS["test"], ("worker",))
        valid_target = handoff.pin(scope, 1, "base")

        def setup_scope_db(tmp):
            path = Path(tmp) / "scope.db"
            ctrl = r.Control(path)
            p1 = {"plan": "p-s1"}
            s1 = {"run": "r-s1", "plan": r.revision(p1), "as_of": 1, "origin_ms": r.now_ms() - 5000}
            t1 = r.Ticket("tenant", "terms", "project", "worker", "op-s1", "r-s1",
                          r.revision(p1), valid_target, "test", "route-1", "res-s1", "pool")
            p2 = {"plan": "p-s2"}
            s2 = {"run": "r-s2", "plan": r.revision(p2), "as_of": 1, "origin_ms": r.now_ms() - 5000}
            t2 = r.Ticket("tenant", "terms", "project", "worker", "op-s2", "r-s2",
                          r.revision(p2), valid_target, "test", "route-1", "res-s2", "pool")
            for t, p, s in ((t1, p1, s1), (t2, p2, s2)):
                ctrl.register(t)
                ctrl.publish(t, p, s)
                ctrl.grant(t, enabled=True, expires=r.now_ms() + 60000)
            ctrl.limit(t1, 1)
            handoff.observe(path, t1, scope, 1)
            handoff.observe(path, t2, scope, 1)
            return path, ctrl, t1, t2

        # (a) Damaged observed.data before launch returns reconcile without claiming budget/ID or calling verify.
        damaged_cases = (
            ("broken_json", "UPDATE observed SET data='{' WHERE run='r-s1'"),
            ("deep_nesting", None),
            ("null_json", "UPDATE observed SET data='null' WHERE run='r-s1'"),
            ("empty_string", "UPDATE observed SET data='' WHERE run='r-s1'"),
            ("wrong_type", "UPDATE observed SET data='123' WHERE run='r-s1'"),
            ("missing_keys", "UPDATE observed SET data='{}' WHERE run='r-s1'"),
            ("invalid_utf8", "UPDATE observed SET data=CAST(X'7bff' AS TEXT) WHERE run='r-s1'"),
            ("invalid_utf8_in_string", "UPDATE observed SET data=CAST(X'7b2273223a22ff227d' AS TEXT) WHERE run='r-s1'"),
            ("missing_observed_table", "DROP TABLE observed"),
        )
        for label, sql in damaged_cases:
            with self.subTest(damaged=label), tempfile.TemporaryDirectory() as tmp:
                path, _, t1, t2 = setup_scope_db(tmp)
                with r.transaction(path) as db:
                    if sql is None:
                        db.execute("UPDATE observed SET data=? WHERE run='r-s1'", (self.DEEP_LIST,))
                    else:
                        db.execute(sql)
                verify_calls = []
                rec = r.Receiver(path, "tenant", "terms", "project", "worker",
                                 verify=lambda: (verify_calls.append(1), "base")[1],
                                 commands={"test": ("-c", "pass")})
                with (patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}),
                      patch.object(r.subprocess, "Popen") as spawn):
                    self.assertEqual(rec.dispatch("op-s1"), {"state": "reconcile"})
                    spawn.assert_not_called()
                self.assertEqual(verify_calls, [])
                with r.transaction(path) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone()[0], 0)
                if label != "missing_observed_table":
                    # Sibling operation in the same ledger is unaffected and can still use the unspent slot.
                    with patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}):
                        ok = rec.dispatch("op-s2")
                    self.assertEqual((ok["state"], ok["code"]), ("finished", 0))

        # (d) Supervised receiver also rejects damaged/missing observed before claiming budget or watch records.
        from supervised import Watch
        for label, sql in (
            ("supervised_broken_json", "UPDATE observed SET data='{' WHERE run='r-s1'"),
            ("supervised_missing_table", "DROP TABLE observed"),
        ):
            with self.subTest(supervised=label), tempfile.TemporaryDirectory() as tmp:
                path, _, _, _ = setup_scope_db(tmp)
                with r.transaction(path) as db:
                    db.execute(sql)
                watch = Watch(path, "owner", r.os.getpid())
                rec = r.Receiver(path, "tenant", "terms", "project", "worker",
                                 verify=lambda: "base", commands={"test": ("-c", "pass")}, witness=watch)
                with (patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}),
                      patch.object(r.subprocess, "Popen") as spawn):
                    self.assertEqual(rec.dispatch("op-s1"), {"state": "reconcile"})
                    spawn.assert_not_called()
                with r.transaction(path) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone()[0], 0)
                self.assertFalse(watch.side.exists())

        # (b) Missing or stale observation (non-damaged) keeps original held/target_changed behavior.
        for label in ("missing_row", "stale_seq"):
            with self.subTest(non_damaged=label), tempfile.TemporaryDirectory() as tmp:
                path, _, t1, _ = setup_scope_db(tmp)
                with r.transaction(path) as db:
                    if label == "missing_row":
                        db.execute("DELETE FROM observed WHERE run='r-s1'")
                    else:
                        db.execute("UPDATE observed SET seq=2 WHERE run='r-s1'")
                rec = r.Receiver(path, "tenant", "terms", "project", "worker",
                                 verify=lambda: "base", commands={"test": ("-c", "pass")})
                with patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}):
                    self.assertEqual(rec.dispatch("op-s1"), {"state": "held", "reason": "target_changed"})
                with r.transaction(path) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone()[0], 0)

        # (c) Damage occurring AFTER phase-1 check keeps original claimed + no-relaunch behavior.
        with tempfile.TemporaryDirectory() as tmp:
            path, _, t1, _ = setup_scope_db(tmp)
            rec = r.Receiver(path, "tenant", "terms", "project", "worker",
                             verify=lambda: "base", commands={"test": ("-c", "pass")})
            orig_reason = r.reason

            def corrupt_on_owned(db, t, owned=False, *args, **kwargs):
                if owned:
                    db.execute("UPDATE observed SET data='{' WHERE run='r-s1'")
                return orig_reason(db, t, owned=owned, *args, **kwargs)

            with (patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}),
                  patch.object(r, "reason", side_effect=corrupt_on_owned),
                  patch.object(r.subprocess, "Popen") as spawn):
                self.assertEqual(rec.dispatch("op-s1"), {"state": "reconcile"})
                self.assertEqual(rec.dispatch("op-s1")["state"], "claimed")
                spawn.assert_not_called()

    def test_broken_plan_reconcile_migration_procedure(self):
        """Verify the documented RUNTIME.md procedure: check launches, observe publish refusal, migrate to new run/op."""
        with tempfile.TemporaryDirectory() as tmp:
            path, ctrl, bad, _, rec = self._setup_ledger(tmp)
            with r.transaction(path) as db:
                db.execute("UPDATE plans SET snap='{' WHERE ns=? AND run=?", (bad.namespace, bad.run))
            # 1. Repeated dispatch stays reconcile; launches confirms not started.
            self.assertEqual(rec.dispatch(bad.operation), {"state": "reconcile"})
            self.assertEqual(rec.dispatch(bad.operation), {"state": "reconcile"})
            with r.transaction(path) as db:
                self.assertEqual(db.execute("SELECT count(*) FROM launches WHERE op=?", (bad.operation,)).fetchone()[0], 0)
            # 2. Control.publish refuses to overwrite the broken plan in place.
            plan_new = {"plan": "p-migrated"}
            with self.assertRaises(ValueError):
                ctrl.publish(bad, {"plan": "p1"}, {"run": bad.run, "plan": bad.plan, "as_of": 99})
            # 3. Migrate to a new run and new operation ID while keeping the broken record as evidence.
            snap_new = {"run": "r-migrated", "plan": r.revision(plan_new), "as_of": 1}
            migrated = replace(bad, operation="op-migrated", run="r-migrated",
                               plan=r.revision(plan_new), reservation="res-migrated")
            ctrl.register(migrated)
            ctrl.publish(migrated, plan_new, snap_new)
            ctrl.grant(migrated, enabled=True, expires=r.now_ms() + 60000)
            with patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}):
                res = rec.dispatch(migrated.operation)
            self.assertEqual((res["state"], res["code"]), ("finished", 0))
            with r.transaction(path) as db:
                kept = db.execute("SELECT snap FROM plans WHERE ns=? AND run=?", (bad.namespace, bad.run)).fetchone()
            self.assertEqual(kept[0], "{")

    def test_documented_new_run_migration_across_plans_tasks_and_observed(self):
        """Follow RUNTIME.md new-run migration steps across plans, tasks, and observed (including scope-v1:)."""
        import platform
        import handoff

        scope = handoff.Scope("prod", "repo", "sub/root", "dep-1", platform.python_version(),
                              r.COMMANDS["test"], ("alice",))
        cases = (
            ("plans_plain", False, "plans"),
            ("plans_scope_v1", True, "plans"),
            ("tasks_plain", False, "tasks"),
            ("observed_scope_v1", True, "observed"),
        )
        for label, use_scope, damage_table in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / f"{label}.db"
                ctrl = r.Control(path)
                plan_old = {"plan": f"p-old-{label}"}
                target_old = handoff.pin(scope, 1, "base") if use_scope else "base"
                snap_old = {"run": "r-old", "plan": r.revision(plan_old), "as_of": 1}
                if use_scope:
                    snap_old["origin_ms"] = 1000
                t_old = r.Ticket("tenant", "terms", "project", "worker", "op-old", "r-old",
                                 r.revision(plan_old), target_old, "test", "route-1", "res-shared", "pool")
                ctrl.register(t_old)
                ctrl.publish(t_old, plan_old, snap_old)
                if use_scope:
                    handoff.observe(path, t_old, scope, 1)
                ctrl.grant(t_old, enabled=True, expires=r.now_ms() + 60000)
                ctrl.limit(t_old, 1)

                # Save original valid row content for post-migration repair test, then corrupt it.
                with r.transaction(path) as db:
                    if damage_table == "plans":
                        orig_val, = db.execute("SELECT snap FROM plans WHERE ns=? AND run=?",
                                               (t_old.namespace, t_old.run)).fetchone()
                        db.execute("UPDATE plans SET snap='{' WHERE ns=? AND run=?", (t_old.namespace, t_old.run))
                    elif damage_table == "tasks":
                        orig_val, = db.execute("SELECT ticket FROM tasks WHERE ns=? AND actor=? AND op=?",
                                               (t_old.namespace, t_old.actor, t_old.operation)).fetchone()
                        db.execute("UPDATE tasks SET ticket='{' WHERE ns=? AND actor=? AND op=?",
                                   (t_old.namespace, t_old.actor, t_old.operation))
                    else:
                        orig_val, = db.execute("SELECT data FROM observed WHERE ns=? AND run=? AND step=?",
                                               (t_old.namespace, t_old.run, t_old.step)).fetchone()
                        db.execute("UPDATE observed SET data='{' WHERE ns=? AND run=? AND step=?",
                                   (t_old.namespace, t_old.run, t_old.step))

                rec = r.Receiver(path, "tenant", "terms", "project", "worker",
                                 verify=lambda: "base", commands={"test": ("-c", "pass")})
                route_ok = {"steps": {"test": {"state": "unstarted", "action": "candidate"}}}
                with patch.object(r, "route", return_value=route_ok):
                    self.assertEqual(rec.dispatch("op-old"), {"state": "reconcile"})
                with r.transaction(path) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone()[0], 0)

                # Follow RUNTIME.md steps (1)-(4): inherit original reservation "res-shared" into a new run.
                plan_new = {"plan": f"p-new-{label}"}
                target_new = handoff.pin(scope, 1, "base") if use_scope else "base"
                snap_new = {"run": "r-new", "plan": r.revision(plan_new), "as_of": 1}
                if use_scope:
                    snap_new["origin_ms"] = 1000
                t_new = replace(t_old, operation="op-new", run="r-new", plan=r.revision(plan_new),
                                target=target_new, reservation=t_old.reservation)
                ctrl.publish(t_new, plan_new, snap_new)
                if use_scope:
                    handoff.observe(path, t_new, scope, 1)
                ctrl.register(t_new)
                ctrl.grant(t_new, enabled=True, expires=r.now_ms() + 60000)

                with patch.object(r, "route", return_value=route_ok):
                    res_new = rec.dispatch("op-new")
                self.assertEqual((res_new["state"], res_new["code"]), ("finished", 0), res_new)
                with r.transaction(path) as db:
                    launches = db.execute("SELECT op, reservation, state, code FROM launches").fetchall()
                    self.assertEqual([tuple(row) for row in launches], [("op-new", "res-shared", "finished", 0)])
                    if damage_table == "plans":
                        kept, = db.execute("SELECT snap FROM plans WHERE ns=? AND run=?",
                                           (t_old.namespace, t_old.run)).fetchone()
                    elif damage_table == "tasks":
                        kept, = db.execute("SELECT ticket FROM tasks WHERE ns=? AND actor=? AND op=?",
                                           (t_old.namespace, t_old.actor, t_old.operation)).fetchone()
                    else:
                        kept, = db.execute("SELECT data FROM observed WHERE ns=? AND run=? AND step=?",
                                           (t_old.namespace, t_old.run, t_old.step)).fetchone()
                    self.assertEqual(kept, "{")

                # Repair the old damaged row and replay op-old: inherited reservation prevents double launch.
                with r.transaction(path) as db:
                    if damage_table == "plans":
                        db.execute("UPDATE plans SET snap=? WHERE ns=? AND run=?",
                                   (orig_val, t_old.namespace, t_old.run))
                    elif damage_table == "tasks":
                        db.execute("UPDATE tasks SET ticket=? WHERE ns=? AND actor=? AND op=?",
                                   (orig_val, t_old.namespace, t_old.actor, t_old.operation))
                    else:
                        db.execute("UPDATE observed SET data=? WHERE ns=? AND run=? AND step=?",
                                   (orig_val, t_old.namespace, t_old.run, t_old.step))
                ctrl.limit(t_old, 2)  # Even with extra budget, inherited reservation blocks op-old.
                with (patch.object(r, "route", return_value=route_ok),
                      patch.object(r.subprocess, "Popen") as spawn):
                    replay_old = rec.dispatch("op-old")
                    spawn.assert_not_called()
                self.assertEqual(replay_old, {"state": "held", "reason": "reservation"})
                with r.transaction(path) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone()[0], 1)

    def test_plan_encoding_blob_and_strict_decode(self):
        # (a) UTF-16le and UTF-16be ledgers keep normal plans working; invalid UTF-16 surrogates reconcile.
        for enc in ("UTF-16le", "UTF-16be"):
            with self.subTest(encoding=enc), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / f"{enc}.db"
                conn = r.sqlite3.connect(path)
                conn.execute(f"PRAGMA encoding='{enc}'")
                conn.execute("CREATE TABLE seed(id INTEGER)")
                conn.commit()
                conn.close()
                ctrl = r.Control(path)
                plan = {"plan": "p-utf16"}
                snap = {"run": "r-utf16", "plan": r.revision(plan), "as_of": 1}
                t = r.Ticket("tenant", "terms", "project", "worker", "op-utf16", "r-utf16",
                             r.revision(plan), "base", "test", "route-1", "res-utf16", "pool")
                ctrl.register(t)
                ctrl.publish(t, plan, snap)
                ctrl.grant(t, enabled=True, expires=r.now_ms() + 60000)
                ctrl.limit(t, 1)
                rec = r.Receiver(path, "tenant", "terms", "project", "worker",
                                 verify=lambda: "base", commands={"test": ("-c", "pass")})
                with patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}):
                    res = rec.dispatch("op-utf16")
                self.assertEqual((res["state"], res.get("code")), ("finished", 0), res)

        for enc, codec, bad_surrogate in (
            ("UTF-16le", "utf-16-le", b"\x00\xd8"),
            ("UTF-16be", "utf-16-be", b"\xd8\x00"),
        ):
            with self.subTest(encoding=f"{enc}-invalid-surrogate"), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / f"{enc}-bad.db"
                conn = r.sqlite3.connect(path)
                conn.execute(f"PRAGMA encoding='{enc}'")
                conn.execute("CREATE TABLE seed(id INTEGER)")
                conn.commit()
                conn.close()
                ctrl = r.Control(path)
                plan = {"plan": f"p-{enc}-bad"}
                snap = {"run": f"r-{enc}-bad", "plan": r.revision(plan), "as_of": 1, "note": "Z"}
                t = r.Ticket("tenant", "terms", "project", "worker", f"op-{enc}-bad", f"r-{enc}-bad",
                             r.revision(plan), "base", "test", "route-1", f"res-{enc}-bad", "pool")
                ctrl.register(t)
                ctrl.publish(t, plan, snap)
                ctrl.grant(t, enabled=True, expires=r.now_ms() + 60000)
                ctrl.limit(t, 1)
                # Patch the stored UTF-16 TEXT marker in place with a lone high surrogate U+D800:
                # errors="replace" would still parse valid snap JSON and finish, while strict decode reconciles.
                needle = '"note":"Z"'.encode(codec)
                patched = '"note":"'.encode(codec) + bad_surrogate + '"'.encode(codec)
                raw_db = path.read_bytes()
                if needle not in raw_db:
                    needle = '"note": "Z"'.encode(codec)
                    patched = '"note": "'.encode(codec) + bad_surrogate + '"'.encode(codec)
                self.assertEqual(raw_db.count(needle), 1)
                path.write_bytes(raw_db.replace(needle, patched, 1))
                rec = r.Receiver(path, "tenant", "terms", "project", "worker",
                                 verify=lambda: "base", commands={"test": ("-c", "pass")})
                with patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}):
                    self.assertEqual(rec.dispatch(t.operation), {"state": "reconcile"})
                with r.transaction(path) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone()[0], 0)

        # (b) BLOB plans (UTF-8, UTF-8 with BOM, UTF-16) keep pre-change compatibility.
        for col in ("contract", "snap"):
            for codec in ("utf-8", "utf-8-sig", "utf-16"):
                with self.subTest(blob_col=col, codec=codec), tempfile.TemporaryDirectory() as tmp:
                    path, _, bad, _, rec = self._setup_ledger(tmp)
                    with r.transaction(path) as db:
                        text = db.execute(f"SELECT {col} FROM plans WHERE ns=? AND run=?",
                                          (bad.namespace, bad.run)).fetchone()[0]
                        db.execute(f"UPDATE plans SET {col}=? WHERE ns=? AND run=?",
                                   (text.encode(codec), bad.namespace, bad.run))
                    with patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}):
                        res = rec.dispatch(bad.operation)
                    self.assertEqual((res["state"], res.get("code")), ("finished", 0), res)

        # (c) Strict decode rejects invalid UTF-8 and UTF-8 encoded surrogates even inside JSON strings, and rejects NULL.
        for label, bad_bytes in (
            ("invalid_byte_ff", b"\xff"),
            ("encoded_surrogate_eda080", b"\xed\xa0\x80"),
        ):
            with self.subTest(strict_utf8_in_snap=label), tempfile.TemporaryDirectory() as tmp:
                path, _, bad, _, rec = self._setup_ledger(tmp)
                with r.transaction(path) as db:
                    # errors="replace" or "surrogatepass" would parse valid snap JSON and finish; strict decode reconciles.
                    raw_snap = (f'{{"run":"{bad.run}","plan":"{bad.plan}","as_of":1,"note":"').encode("utf-8") + bad_bytes + b'"}'
                    db.execute("UPDATE plans SET snap=CAST(? AS TEXT) WHERE ns=? AND run=?",
                               (raw_snap, bad.namespace, bad.run))
                with patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}):
                    self.assertEqual(rec.dispatch(bad.operation), {"state": "reconcile"})
                with r.transaction(path) as db:
                    self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone()[0], 0)

        # (e) Non-scope-v1 tickets are unaffected by missing or damaged observed table/rows.
        for label, sql in (
            ("missing_observed_table", "DROP TABLE observed"),
            ("damaged_observed_row", None),
        ):
            with self.subTest(non_scope_observed=label), tempfile.TemporaryDirectory() as tmp:
                path, _, bad, _, rec = self._setup_ledger(tmp)
                with r.transaction(path) as db:
                    if sql is None:
                        db.execute("INSERT INTO observed VALUES(?,?,?,1,'{')", (bad.namespace, bad.run, bad.step))
                    else:
                        db.execute(sql)
                with patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}):
                    res = rec.dispatch(bad.operation)
                self.assertEqual((res["state"], res.get("code")), ("finished", 0), res)

        for label, sql, param in (
            ("contract_null", "UPDATE plans SET contract=NULL WHERE ns=? AND run=?", ()),
            ("snap_null", "UPDATE plans SET snap=NULL WHERE ns=? AND run=?", ()),
        ):
            with self.subTest(plan_type=label), tempfile.TemporaryDirectory() as tmp:
                path, _, bad, _, rec = self._setup_ledger(tmp)
                with r.transaction(path) as db:
                    db.execute(sql, (*param, bad.namespace, bad.run))
                with patch.object(r, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}}):
                    self.assertEqual(rec.dispatch(bad.operation), {"state": "reconcile"})

        # (d) Real sqlite3.OperationalError inside plan_gap propagates without turning into ValueError.
        with tempfile.TemporaryDirectory() as tmp:
            path, _, bad, _, _ = self._setup_ledger(tmp)
            with r.transaction(path) as db:
                db.execute("DROP TABLE plans")
                with self.assertRaises(r.sqlite3.OperationalError):
                    r.plan_gap(db, bad)
