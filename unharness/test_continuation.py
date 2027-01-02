"""Real SQLite grants and local checks with offline provider envelopes."""
from copy import deepcopy
from dataclasses import replace
from itertools import permutations
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from continuation import Continuation, Route, screen
import runtime as rt
from route import SAMPLE, read, compile_plan, demo
from test_provider_tools import samples


def unwrap(name, reply):
    if name == "gemini":
        return reply["functionResponse"]["response"]
    return json.loads(reply["output" if name == "openai" else "content"])


class Operations(unittest.TestCase):
    def prepare(self, name="openai", *, encoding=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "ledger"
        if encoding is not None:
            conn = rt.sqlite3.connect(self.db)
            conn.execute(f"PRAGMA encoding='{encoding}'")
            conn.execute("CREATE TABLE seed(id INTEGER)")
            conn.commit()
            conn.close()
        self.ctrl = rt.Control(self.db)
        self.plan = compile_plan(read(SAMPLE))
        self.snap = demo(self.plan)
        self.evidence = deepcopy(self.snap["inquiries"]["cap"]["records"][1])
        self.evidence["target"][1] = "r2"
        route = Route(name, "observed-model", "adapter-1", "approved-tools-1", "1")
        t = rt.Ticket("tenant", "terms", "project", "worker1", "local-op", self.snap["run"],
                      rt.revision(self.plan), rt.baseline(), "integrate", route.key(), "once", "shared")
        self.ctrl.register(t)
        self.ctrl.publish(t, self.plan, self.snap)
        self.expires = rt.now_ms() + 60000
        self.ctrl.grant(t, enabled=True, expires=self.expires)
        self.ctrl.limit(t, 1)
        return Continuation(self.db, t, route)

    def transfer(self, old, name, epoch, **change):
        route = replace(old.route, provider=name, epoch=epoch)
        new = replace(old.t, actor="worker" + epoch, assignment=route.key())
        options = dict(approved=route, observed=route, expires=self.expires, expected_time=60,
                       refresh=self.snap["inquiries"])
        options.update(change)
        return old.switch(new, **options), Continuation(self.db, new, route)

    def test_all_six_orders_resume_only_missing_source(self):
        for a, b, c in permutations(samples()):
            with self.subTest(order=(a, b, c)):
                first = self.prepare(a)
                result = unwrap(a, first.receive(first.route, samples()[a]))
                self.assertEqual(result["gap"]["questions"]["cap"]["missing"], ["receiver"])
                self.assertNotIn("term", result["gap"]["questions"])
                taken, second = self.transfer(first, b, "2")
                self.assertTrue(taken["transfer"])
                self.assertEqual(first.wake()["reason"], "assignment")
                self.assertEqual(first.status("local-op")["state"], "not_found")
                self.assertEqual(unwrap(b, second.receive(second.route, samples()[b])), result)
                _, third = self.transfer(second, c, "3")
                out = third.observe(expected_time=60, at=61, question="cap", record=self.evidence)
                self.assertEqual((out["state"], out["code"]), ("finished", 0))
                self.assertEqual(unwrap(c, third.receive(third.route, samples()[c])), out)
                held, _ = self.transfer(third, a, "4")
                self.assertEqual(held, {"transfer": False, "receipt": {"state": "finished", "code": 0}})
                with rt.transaction(self.db) as conn:
                    self.assertEqual(conn.execute("SELECT count(*) FROM launches").fetchone()[0], 1)

    def test_codex_to_claude_with_ag_review_preview_and_a_lost_reply(self):
        from allowance import Ledger, Policy, Reading
        from placement import ReviewPlan, place
        from test_placement import TASK, WEEK, option

        old = self.prepare("openai")
        t = old.t
        job = replace(TASK, tenant=t.tenant, contract=t.contract, project=t.project,
                      target=t.target, operation=t.operation)
        review = replace(job, purpose="review", operation="check", suite=replace(job.suite, stage="review"))
        ledger = Ledger(self.db)
        shared = replace(WEEK, tenant=t.tenant, contract=t.contract)
        limited = replace(shared, source="codex")
        ledger.configure(limited, Policy(protect=True))
        ledger.observe(limited, Reading(1, 500, 0, blocked=True))
        ledger.configure(shared, Policy(cap=6, review=3))
        codex = option(limited, task=job)
        codex = replace(codex, route=old.route, proof=replace(
            codex.proof, route_key=old.route.key(), actual_model=old.route.model))
        claude = option(shared, task=job, name="model-b", provider="anthropic")
        ag = option(shared, task=review, name="model-c", provider="gemini")
        identities = {codex.route.key(): (t.actor, "a"), claude.route.key(): ("claude", "b"),
                      ag.route.key(): ("ag", "c")}
        plan = ReviewPlan(review, (ag,), identities, ((t.actor, "a"),))
        out = place(ledger, job, [codex, claude], 10, review_plan=plan, reserve=True)
        self.assertEqual(out["reasons"][old.route.key()], "provider")
        self.assertEqual(out["route"], claude.route.key())
        self.assertEqual(out["reviews"][out["route"]]["preview"], ag.route.key())
        new = replace(t, actor="claude", assignment=out["route"])
        result = old.switch(new, approved=claude.route, observed=claude.route, expires=self.expires,
                            expected_time=60, refresh=self.snap["inquiries"])
        self.assertTrue(result["transfer"])
        current = Continuation(self.db, new, claude.route)
        self.assertEqual(old.wake()["reason"], "assignment")
        with patch.object(rt.subprocess, "Popen", side_effect=OSError("no response")) as launch:
            pending = current.observe(expected_time=60, at=61, question="cap", record=self.evidence)
            self.assertEqual(pending["state"], "reconcile")
            self.assertEqual(current.wake()["state"], "claimed")
            alternate = replace(ag.route, epoch="3")
            refused = current.switch(replace(new, actor="ag", assignment=alternate.key()),
                                     approved=alternate, observed=alternate, expires=self.expires,
                                     expected_time=61, refresh=self.snap["inquiries"])
            self.assertFalse(refused["transfer"])
            launch.assert_called_once()
        self.assertEqual(place(ledger, job, [], 11, reserve=True)["receipt"], "unconfirmed")
        self.assertEqual(ledger.balance(shared, 11).unreflected, 3)

    def test_active_route_cannot_redisclose_a_hidden_receipt(self):
        work = self.prepare()
        with patch.dict(rt.COMMANDS, integrate=("-c", "pass")):
            result = work.observe(expected_time=60, at=61, question="cap", record=self.evidence)
        self.assertEqual(result["state"], "finished")
        self.ctrl.set_history(work.t, readable=False)
        self.assertEqual(work.status("local-op"), {"state": "not_found"})
        self.assertEqual(unwrap("openai", work.receive(work.route, samples()["openai"])),
                         {"state": "not_found"})
        # The host still sees that transferring this reservation could run it twice.
        taken, _ = self.transfer(work, "gemini", "2")
        self.assertFalse(taken["transfer"])
        self.ctrl.revoke(work.t)
        self.assertEqual(work.dispatch("local-op"), {"state": "not_found"})

    def test_reissued_grant_with_changed_input_cannot_replay(self):
        work = self.prepare()
        with patch.dict(rt.COMMANDS, integrate=("-c", "pass")):
            result = work.observe(expected_time=60, at=61, question="cap", record=self.evidence)
        self.assertEqual(result["state"], "finished")
        changed = replace(work.t, target="other")
        self.ctrl.grant(changed, enabled=True, expires=self.expires)
        new = Continuation(self.db, changed, work.route)
        for action in (new.status, new.dispatch):
            self.assertEqual(action("local-op"), {"state": "not_found"})

    def test_scope_and_deadline(self):
        old = self.prepare()
        for key in ("model", "adapter", "constraints", "epoch", "provider"):
            with self.assertRaises(ValueError):
                old.receive(replace(old.route, **{key: "changed"}), samples()["openai"])
        for change in (dict(refresh={}), dict(expected_time=59), dict(expires=self.expires+1),
                       dict(observed=old.route)):
            with self.assertRaises(ValueError):
                self.transfer(old, "gemini", "2", **change)
        self.assertEqual(old.dispatch("foreign"), {"state": "not_found"})
        self.ctrl.revoke(old.t)
        with self.assertRaises(ValueError):
            self.transfer(old, "gemini", "2")
        self.assertEqual(old.wake()["reason"], "assignment")

    def test_changed_pool_reservation_target_or_assignment(self):
        old = self.prepare()
        dest = replace(old.route, provider="anthropic", epoch="2")
        n = replace(old.t, actor="worker2", assignment=dest.key())
        for field in ("operation", "pool", "reservation", "run", "target", "project", "contract",
                      "tenant", "unit", "step", "plan", "assignment"):
            with self.assertRaises(ValueError):
                old.switch(replace(n, **{field: "other"}), approved=dest, observed=dest,
                           expires=self.expires, expected_time=60, refresh=self.snap["inquiries"])

    def test_changed_source_unit_or_revision_and_gap(self):
        old = self.prepare()
        for patch_data in ({"current": False}, {"source": "unknown"}, {"measure": {"unit": "turn"}},
                           {"claim": "different"}, {"target": ["fixture","r1","linux"]}):
            with self.assertRaises(ValueError):
                old.observe(expected_time=60, at=61, question="cap", record=dict(self.evidence, **patch_data))
        self.assertEqual(old.status("local-op")["state"], "not_found")
        self.ctrl.limit(old.t, 0)
        self.assertEqual(old.observe(expected_time=60, at=61, question="cap",
                                     record=self.evidence)["reason"], "budget")
        with self.assertRaises(ValueError):
            old.observe(expected_time=60, at=62, question="cap", record=self.evidence)

    def test_another_operation_in_the_same_reservation_is_not_our_receipt(self):
        original = self.prepare()
        other = replace(original.t, operation="separate", step="test")
        self.ctrl.register(other)
        self.ctrl.grant(other, enabled=True, expires=self.expires)
        self.assertEqual(original.local.dispatch("separate")["code"], 0)
        output, _ = self.transfer(original, "gemini", "2")
        self.assertEqual(output, {"transfer": False, "reason": "reservation"})

    def test_unread_material_never_counts_as_an_observation(self):
        work = self.prepare()
        pending = dict(self.evidence, measured=None)
        with self.assertRaises(ValueError):
            work.observe(expected_time=60, at=61, question="cap", record=pending)
        self.snap["as_of"] = 61
        self.snap["inquiries"]["cap"]["records"].append(pending)
        self.ctrl.publish(work.t, self.plan, self.snap)
        self.assertEqual(work.wake()["state"], "held")
        result = work.observe(expected_time=61, at=62, question="cap", record=self.evidence)
        self.assertEqual(result["state"], "finished")

    def test_contrary_observation_is_not_ignored(self):
        old = self.prepare()
        wrong = dict(self.evidence, measured=False)
        for i, row in enumerate((wrong, self.evidence)):
            response = old.observe(expected_time=60+i, at=61+i, question="cap", record=row)
            self.assertEqual(response["gap"]["questions"]["cap"]["finding"], "conflict")
        self.assertEqual(old.status("local-op")["state"], "not_found")

    def test_no_auto_reissue_when_start_unknown(self):
        old = self.prepare()
        with patch.object(rt.subprocess, "Popen", side_effect=OSError("indeterminate")):
            result = old.observe(expected_time=60, at=61, question="cap", record=self.evidence)
        self.assertEqual(result["state"], "reconcile")
        taken, _ = self.transfer(old, "gemini", "2")
        self.assertEqual(taken["receipt"]["state"], "claimed")
        self.assertFalse(taken["transfer"])

    def test_counterevidence_during_launch_keeps_history_only(self):
        work = self.prepare()
        wait = work.local._wait

        def conflict(child, t):
            changed = work.observe(expected_time=61, at=62, question="cap",
                                   record=dict(self.evidence, measured=False, locator="other#1"))
            self.assertEqual(changed["state"], "running")
            return wait(child, t)

        with patch.object(work.local, "_wait", side_effect=conflict):
            result = work.observe(expected_time=60, at=61, question="cap", record=self.evidence)
        self.assertEqual(result["state"], "historical")
        self.assertEqual(work.wake(), result)

    def test_new_counterevidence_after_finish_invalidates_only_current_use(self):
        work = self.prepare()
        response = work.observe(expected_time=60, at=61, question="cap", record=self.evidence)
        self.assertEqual(response["state"], "finished")
        later = work.observe(expected_time=61, at=62, question="cap",
                             record=dict(self.evidence, measured=False, locator="other#1"))
        self.assertEqual(later["state"], "historical")
        self.assertEqual(later["gap"]["questions"]["cap"]["finding"], "conflict")
        self.assertEqual(work.status("local-op"), later)
        self.assertEqual(work.local.status("local-op"), response)
        self.assertEqual(work.wake(), later)

    def test_suggestion_is_not_authorization(self):
        old = self.prepare()
        self.assertEqual(screen("yes", False, True), "proceed")
        self.assertEqual(old.wake()["state"], "held")
        self.assertEqual(screen("?", False, True), "check")
        self.assertEqual(screen("yes", True, True), "defer")
        self.assertEqual(screen("no", False, False), "defer")
        with self.assertRaises(ValueError):
            screen("yes", 0, True)

    def test_deeply_nested_plan_returns_reconcile_across_dispatch_and_status(self):
        # Dynamically exceed this interpreter's json.loads recursion limit with an explicit upper bound.
        depth, max_depth = 1024, 1_000_000
        while True:
            try:
                json.loads("[" * depth + "]" * depth)
            except RecursionError:
                break
            if depth >= max_depth:
                self.fail(f"json.loads did not raise RecursionError up to depth {max_depth}")
            depth = min(depth * 2, max_depth)
        deep = "[" * (depth + 64) + "]" * (depth + 64)
        # Before launch: dispatch/wake returns reconcile without claiming or consuming budget.
        work = self.prepare()
        with rt.transaction(self.db) as db:
            db.execute("UPDATE plans SET contract=? WHERE ns=? AND run=?", (deep, work.t.namespace, work.t.run))
        with patch.object(rt.subprocess, "Popen") as spawn:
            self.assertEqual(work.dispatch("local-op"), {"state": "reconcile"})
            self.assertEqual(work.wake(), {"state": "reconcile"})
            spawn.assert_not_called()
        with rt.transaction(self.db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM launches").fetchone()[0], 0)

        # After finish: status and dispatch/wake agree on reconcile for RecursionError, ValueError, TypeError,
        # KeyError, and invalid UTF-8 in either contract or snap.
        for label, col, sql_expr, param in (
            ("deep_nesting", "snap", "?", deep),
            ("invalid_json", "snap", "?", "{"),
            ("null_snap", "snap", "?", None),
            ("missing_keys", "snap", "?", "{}"),
            ("invalid_utf8_snap", "snap", "CAST(X'7bff' AS TEXT)", None),
            ("invalid_utf8_contract", "contract", "CAST(X'7bff' AS TEXT)", None),
        ):
            with self.subTest(case=label):
                done_work = self.prepare()
                with patch.dict(rt.COMMANDS, integrate=("-c", "pass")):
                    finished = done_work.observe(expected_time=60, at=61, question="cap", record=self.evidence)
                self.assertEqual(finished["state"], "finished")
                with rt.transaction(self.db) as db:
                    if sql_expr == "?":
                        db.execute(f"UPDATE plans SET {col}=? WHERE ns=? AND run=?",
                                   (param, done_work.t.namespace, done_work.t.run))
                    else:
                        db.execute(f"UPDATE plans SET {col}={sql_expr} WHERE ns=? AND run=?",
                                   (done_work.t.namespace, done_work.t.run))
                with patch.object(rt.subprocess, "Popen") as spawn:
                    self.assertEqual(done_work.status("local-op"), {"state": "reconcile"})
                    self.assertEqual(done_work.dispatch("local-op"), {"state": "reconcile"})
                    self.assertEqual(done_work.wake(), {"state": "reconcile"})
                    spawn.assert_not_called()

        # Lock timeout, I/O error, and ledger corruption must stay distinguishable (never collapsed into reconcile).
        err_work = self.prepare()
        with patch.dict(rt.COMMANDS, integrate=("-c", "pass")):
            self.assertEqual(err_work.observe(expected_time=60, at=61, question="cap", record=self.evidence)["state"], "finished")
        for label, exc_cls, code in (
            ("busy", rt.sqlite3.OperationalError, rt.sqlite3.SQLITE_BUSY),
            ("ioerr", rt.sqlite3.OperationalError, rt.sqlite3.SQLITE_IOERR),
            ("corrupt", rt.sqlite3.DatabaseError, rt.sqlite3.SQLITE_CORRUPT),
        ):
            with self.subTest(db_error=label):
                err = exc_cls(label)
                err.sqlite_errorcode = code
                with patch.object(rt, "plan_gap", side_effect=err):
                    with self.assertRaises(exc_cls) as caught:
                        err_work.status("local-op")
                self.assertEqual(caught.exception.sqlite_errorcode, code)

    def test_utf16_blob_context_and_observed_decoding(self):
        import handoff
        import platform

        # (a) UTF-16le and UTF-16be ledgers keep Continuation execution and status working.
        for enc in ("UTF-16le", "UTF-16be"):
            with self.subTest(encoding=enc):
                work = self.prepare(encoding=enc)
                with patch.dict(rt.COMMANDS, integrate=("-c", "pass")):
                    finished = work.observe(expected_time=60, at=61, question="cap", record=self.evidence)
                self.assertEqual(finished["state"], "finished")
                self.assertEqual(work.status("local-op")["state"], "finished")

        # (b) BLOB plans (UTF-8, UTF-8 with BOM, UTF-16) keep finished status compatible.
        for col in ("contract", "snap"):
            for codec in ("utf-8", "utf-8-sig", "utf-16"):
                with self.subTest(blob_col=col, codec=codec):
                    work = self.prepare()
                    with patch.dict(rt.COMMANDS, integrate=("-c", "pass")):
                        self.assertEqual(
                            work.observe(expected_time=60, at=61, question="cap", record=self.evidence)["state"],
                            "finished",
                        )
                    with rt.transaction(self.db) as db:
                        text = db.execute(f"SELECT {col} FROM plans WHERE ns=? AND run=?",
                                          (work.t.namespace, work.t.run)).fetchone()[0]
                        db.execute(f"UPDATE plans SET {col}=? WHERE ns=? AND run=?",
                                   (text.encode(codec), work.t.namespace, work.t.run))
                    self.assertEqual(work.status("local-op")["state"], "finished")

        # (c) Direct _context path in _view catches invalid UTF-8 (strict) and non-text/blob types.
        for label, col, sql, params in (
            ("invalid_utf8_in_snap_string", "snap", "UPDATE plans SET snap=CAST(? AS TEXT) WHERE ns=? AND run=?", None),
            ("invalid_utf8_in_contract_string", "contract", "UPDATE plans SET contract=CAST(X'7b2270223a22ff227d' AS TEXT) WHERE ns=? AND run=?", ()),
            ("contract_null", "contract", "UPDATE plans SET contract=NULL WHERE ns=? AND run=?", ()),
            ("snap_null", "snap", "UPDATE plans SET snap=NULL WHERE ns=? AND run=?", ()),
        ):
            with self.subTest(context_case=label):
                work = self.prepare()
                with rt.transaction(self.db) as db:
                    if params is None:
                        raw_snap = db.execute("SELECT snap FROM plans WHERE ns=? AND run=?",
                                              (work.t.namespace, work.t.run)).fetchone()[0]
                        obj = json.loads(raw_snap)
                        obj["note"] = "PLACEHOLDER"
                        raw_bytes = json.dumps(obj).encode("utf-8").replace(b"PLACEHOLDER", b"\xff")
                        db.execute(sql, (raw_bytes, work.t.namespace, work.t.run))
                    else:
                        db.execute(sql, (*params, work.t.namespace, work.t.run))
                    # Exercises Continuation._view -> _context directly (skipping plan_gap).
                    self.assertEqual(work._view(db, {"state": "held", "reason": "review_question"}),
                                     {"state": "reconcile"})

        # (d) Real sqlite3.OperationalError through plan_gap and _context (no mocking) propagates out.
        work = self.prepare()
        with patch.dict(rt.COMMANDS, integrate=("-c", "pass")):
            self.assertEqual(
                work.observe(expected_time=60, at=61, question="cap", record=self.evidence)["state"],
                "finished",
            )
        with rt.transaction(self.db) as db:
            db.execute("DROP TABLE plans")
        with self.assertRaises(rt.sqlite3.OperationalError):
            work.status("local-op")
        with rt.transaction(self.db) as db:
            with self.assertRaises(rt.sqlite3.OperationalError):
                work._view(db, {"state": "held", "reason": "review_question"})

        # (e) After a scope-v1 finish, invalid UTF-8 in observed.data returns reconcile (distinct from DB errors).
        work = self.prepare()
        with patch.dict(rt.COMMANDS, integrate=("-c", "pass")):
            scope = handoff.Scope("prod", "repo", "src", "dep",
                                  platform.python_version(), rt.COMMANDS["integrate"], ("worker",))
            scoped_target = handoff.pin(scope, 1, "base")
            scoped_ticket = replace(work.t, operation="scoped-op", reservation="scoped-res", target=scoped_target)
            self.ctrl.register(scoped_ticket)
            self.ctrl.grant(scoped_ticket, enabled=True, expires=self.expires)
            self.ctrl.limit(scoped_ticket, 2)
            handoff.observe(self.db, scoped_ticket, scope, 1)
            with rt.transaction(self.db) as db:
                snap = json.loads(db.execute("SELECT snap FROM plans WHERE ns=? AND run=?",
                                             (scoped_ticket.namespace, scoped_ticket.run)).fetchone()[0])
                snap["origin_ms"] = rt.now_ms() - 5000
                db.execute("UPDATE plans SET snap=? WHERE ns=? AND run=?",
                           (json.dumps(snap), scoped_ticket.namespace, scoped_ticket.run))
            scoped_work = Continuation(self.db, scoped_ticket, work.route, verify=lambda: "base")
            done = scoped_work.observe(expected_time=60, at=61, question="cap", record=self.evidence)
            self.assertEqual(done["state"], "finished")
            with rt.transaction(self.db) as db:
                db.execute("UPDATE observed SET data=CAST(X'7b2273223a22ff227d' AS TEXT) WHERE ns=? AND run=? AND step=?",
                           (scoped_ticket.namespace, scoped_ticket.run, scoped_ticket.step))
            self.assertEqual(scoped_work.status("scoped-op"), {"state": "reconcile"})
            self.assertEqual(scoped_work.dispatch("scoped-op"), {"state": "reconcile"})
            self.assertEqual(scoped_work.wake(), {"state": "reconcile"})
            with rt.transaction(self.db) as db:
                db.execute("DROP TABLE observed")
            with self.assertRaises(rt.sqlite3.OperationalError):
                scoped_work.status("scoped-op")
