"""Synthetic relay and runtime sharing an actual database."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import sqlite3
import unittest

import mcp_project
import operation_links as links
import project_manifest
import runtime
import test_gui_relay as gui


class Links(unittest.TestCase):
    def setUp(self):
        g = self.g = gui.Relay()
        self.addCleanup(g.doCleanups)
        g.setUp()
        self.path = g.path
        self.control = runtime.Control(self.path)
        ids = gui.TASK.tenant, gui.TASK.contract, gui.TASK.project
        mcp_project.bind_repository(self.path, *ids, str(self.path.parent))
        self.a = runtime.Ticket(*ids, "ag", "check", "run", "plan", project_manifest.CHECK + ":" + "a"*64,
                                "test", "route", "reserve", "pool")
        self.control.register(self.a)
        g.offer()

    def rows(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT gui_op,actor,op,revoked FROM operation_links ORDER BY gui_op").fetchall()

    def test_handover_same_run(self):
        g = self.g
        links.register(self.path, "one", 1, "tree1", self.a)
        run = g.take("ag", g.job)
        g.host.record_stop("one", 1, target="tree1", run=run, observed=("ag", "gemini"), reason="limit",
                           evidence="sealed", checkpoint="tree1", remaining="rest", contributors=(),
                           actuals={replace(gui.WEEK, source="ag"): 1}, terminated=True,
                           children_terminated=True, edits_saved=True)
        g.offer(gui.task_for("two"), "claude", replace(gui.BRIEF, previous="one", remaining="rest"))
        b = replace(self.a, actor="claude", operation="next")
        self.control.register(b)
        links.register(self.path, "two", 1, "tree1", b)
        self.assertEqual(self.rows(), [("one", "ag", "check", 0), ("two", "claude", "next", 0)])

    def test_recheck_and_revoke(self):
        b = replace(self.a, operation="retry", target=project_manifest.CHECK + ":" + "b"*64)
        self.control.register(b)
        self.g.offer(gui.task_for("two", target="tree2"))
        args = self.path, "one", 1, "tree1", self.a
        links.register(*args)
        links.register(*args)
        with self.assertRaises(ValueError):
            links.register(self.path, "two", 1, "tree2", self.a)
        with self.assertRaises(ValueError):
            links.register(self.path, "one", 1, "tree1", b)
        links.register(self.path, "two", 1, "tree2", b)
        with self.assertRaises(ValueError):
            links.revoke(self.path, "one", 1, "tree1", b)
        links.revoke(*args)
        links.revoke(*args)
        with self.assertRaises(ValueError):
            links.register(*args)
        self.assertEqual(self.rows(), [("one", "ag", "check", 1), ("two", "ag", "retry", 0)])

    def test_bad_input_and_hidden(self):
        for value in (None, "", True, 0, {}, [], "1", 2):
            with self.assertRaises(ValueError):
                links.register(self.path, "one", value, "tree1", self.a)
        for field in ("operation", "project", "tenant", "contract", "run", "target", "actor"):
            with self.assertRaises(ValueError):
                links.register(self.path, "one", 1, "tree1", replace(self.a, **{field: "other"}))
        self.control.set_history(self.a, readable=False)
        with self.assertRaises(ValueError):
            links.register(self.path, "one", 1, "tree1", self.a)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name='operation_links'").fetchone())

    def test_wrong_target_actor_and_lost_source(self):
        other = replace(self.a, actor="claude")
        self.control.register(other)
        for op, target, ticket in (("missing", "tree1", self.a), ("one", "tree2", self.a),
                                   ("one", "tree1", other)):
            with self.assertRaises(ValueError):
                links.register(self.path, op, 1, target, ticket)
        args = self.path, "one", 1, "tree1", self.a
        links.register(*args)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM tasks")
        with self.assertRaises(ValueError):
            links.register(*args)
        links.revoke(*args)
        self.assertEqual(self.rows(), [("one", "ag", "check", 1)])

    def test_registration_does_not_change_either_source(self):
        def read():
            with closing(sqlite3.connect(self.path)) as db:
                return {name: db.execute('SELECT * FROM "' + name + '"').fetchall()
                        for name, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")
                        if name != "operation_links"}

        before = read()
        args = self.path, "one", 1, "tree1", self.a
        links.register(*args)
        self.assertEqual(read(), before)
        links.revoke(*args)
        self.assertEqual(read(), before)

    def test_conflicting_writers(self):
        b = replace(self.a, operation="other", run="other-run")
        self.control.register(b)
        with ThreadPoolExecutor(2) as pool:
            calls = [pool.submit(links.register, self.path, "one", 1, "tree1", t) for t in (self.a, b)]
        self.assertCountEqual([type(c.exception()) for c in calls], [type(None), ValueError])
        self.assertEqual(len(self.rows()), 1)

    def test_registration_requires_intact_inputs_in_one_transaction(self):
        import json
        from unittest.mock import patch
        args = self.path, "one", 1, "tree1", self.a
        other = replace(self.a, operation="other", step="integrate")
        self.control.register(other)
        with self.assertRaises(ValueError):
            links.register(*args[:-1], other)
        for target in ("old", self.a.target + "x"):
            t = replace(self.a, operation=target, target=target)
            self.control.register(t)
            with self.assertRaises(ValueError):
                links.register(*args[:-1], t)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DELETE FROM repository_bindings")
        with self.assertRaises(ValueError):
            links.register(*args)
        mcp_project.bind_repository(self.path, self.a.tenant, self.a.contract, self.a.project, str(self.path.parent))
        original = runtime.available_task

        def verify(db, *a, **kw):
            self.assertTrue(db.in_transaction)
            self.assertIs(db, load.call_args.args[0])
            return original(db, *a, **kw)

        with patch.object(links.gui, "_load", wraps=links.gui._load) as load, \
                patch.object(runtime, "available_task", side_effect=verify):
            links.register(*args)
        with closing(sqlite3.connect(self.path)) as db, db:
            raw, = db.execute("SELECT data FROM gui_jobs").fetchone()
            job = json.loads(raw)
            job["generation"] = 2
            db.execute("UPDATE gui_jobs SET generation=2,data=?", (json.dumps(job),))
        b = replace(self.a, operation="next")
        self.control.register(b)
        links.register(self.path, "one", 2, "tree1", b)
        self.assertEqual(len(self.rows()), 2)
        with closing(sqlite3.connect(self.path)) as db, db:
            del job["family"]
            db.execute("UPDATE gui_jobs SET data=?", (json.dumps(job),))
        with self.assertRaises(ValueError):
            links.register(self.path, "one", 2, "tree1", b)

    def test_comparison_scope_and_independent_facts(self):
        from unittest.mock import patch
        g, t = self.g, self.a
        args = "one", 1, "tree1", t
        links.register(g.path, *args)
        repos = mcp_project.Repositories([dict(db=str(g.path), directory=str(g.path.parent),
                                              tenant=t.tenant, contract=t.contract, project=t.project, actor=t.actor)])
        rx = repos.receivers[t.project]
        view = links.View(rx, *args, lambda *a: True, clock=lambda: g.now)
        repos.view = view
        run = g.take("ag", g.job)
        g.ui["ag"].report("one", 1, run, "done", "proof")
        g.host.confirm("one", 1, target="tree1", run=run, evidence="proof", decision="done",
                       actuals={replace(gui.WEEK, source="ag"): 1}, observed=("ag", "gemini"))
        with closing(sqlite3.connect(g.path)) as db, db:
            db.row_factory = sqlite3.Row
            def read():
                return view.read(db, rx, t.operation)
            self.assertIsNone(view.read(db, rx, "other"))
            self.assertIsNone(view.read(db, object(), t.operation))
            scope = [g.path, t.tenant, t.contract, t.project, "one"]
            self.assertEqual(view.for_gui(db, *scope, g.now), read())
            for index in range(len(scope)):
                other = scope.copy()
                other[index] = "other"
                self.assertIsNone(view.for_gui(db, *other, g.now))
            with patch.object(rx, "_elsewhere", return_value=True):
                self.assertIsNone(read())
            with patch.object(rx, "identity", (t.namespace, "other")):
                self.assertIsNone(read())
            with patch.object(runtime, "available_task", return_value=None):
                self.assertEqual(read()["mcp"], "invalid_ticket")
            job = links.gui._load(db, g.host.scope, "one")
            for delta, expected in [({"actor":"other"}, "assignment_changed"), ({"target":"other"}, "assignment_changed"),
                                    ({"generation":2}, "generation_changed"), ({"brief":None}, "invalid_assignment")]:
                with patch.object(links.gui, "_load", return_value=dict(job, **delta)):
                    self.assertEqual(read()["gui"], expected)
            for target, status in ((t.target, None), ("other", "changed"), (None, "unverified")):
                for receipt, result, reason in ((None, "unprocessed", None), ({"state":"running"}, "running", None),
                        ({"verdict":"pass"}, "pass", None), ({"verdict":"fail"}, "fail", None),
                        ({"state":"finished","code":99}, "unverified", "finished"),
                        ({"state":"reconcile"}, "unverified", "reconcile")):
                    with patch.object(project_manifest, "target", return_value=target), patch.object(
                            rx, "_receipt", return_value=receipt):
                        value = read()
                        self.assertEqual((value["mcp"], value.get("target_status"), value.get("reason")),
                                         (result, status, reason))
            for damage in ("UPDATE gui_peers SET epoch='x' WHERE actor='ag'",
                           "UPDATE gui_peers SET epoch=0 WHERE actor='ag'",
                           "UPDATE gui_peers SET expires='bad' WHERE actor='ag'",
                           "UPDATE gui_peers SET route=CAST(x'ff' AS TEXT) WHERE actor='ag'", "DROP TABLE gui_peers"):
                db.execute("SAVEPOINT peer")
                db.execute(damage)
                result = read()
                self.assertEqual((result["gui"], result["connection"]), ("confirmed", "unverified"))
                db.execute("ROLLBACK TO peer")
                db.execute("RELEASE peer")
            db.execute("ALTER TABLE operation_links RENAME COLUMN gui_op TO broken")
        self.assertNotIn("comparison", repos.status(t.project, t.operation))
        self.assertTrue(view.comparison_failed)

    def test_host_diagnosis_is_sticky_and_private(self):
        from unittest.mock import Mock
        g, t = self.g, self.a
        links.register(g.path, "one", 1, "tree1", t)
        repos = mcp_project.Repositories([dict(db=str(g.path), directory=str(g.path.parent),
                                              tenant=t.tenant, contract=t.contract, project=t.project, actor=t.actor)])
        rx = repos.receivers[t.project]
        baseline = repos.status(t.project, t.operation)
        def view(ticket, allowed, clock=lambda: g.now):
            repos.view = links.View(rx, "one", 1, "tree1", ticket, allowed, clock=clock)
            return repos.view
        failure = Mock(side_effect=RuntimeError("private"))
        for v in (view(t, failure), view(t, lambda *a: False)):
            repos.view = v
            self.assertEqual(repos.status(t.project, t.operation), baseline)
            self.assertFalse(v.comparison_failed)
        failure.assert_called_once()
        for ticket, clock in ((t, failure), (None, lambda: g.now)):
            v = view(ticket, lambda *a: True, clock)
            self.assertEqual(repos.status(t.project, t.operation), baseline)
            self.assertTrue(v.comparison_failed)
            self.assertIsNone(v.read(None, object(), "other"))
            self.assertTrue(v.comparison_failed)
        v = view(None, lambda *a: True)
        with self.assertRaises(AttributeError):
            v.for_gui(None, g.path, t.tenant, t.contract, t.project, "one", g.now)
        self.assertTrue(v.comparison_failed)
        with closing(sqlite3.connect(g.path)) as db, db:
            db.execute("UPDATE operation_links SET ticket='bad'")
        v = view(t, lambda *a: True)
        self.assertEqual(repos.status(t.project, t.operation), baseline)
        self.assertFalse(v.comparison_failed)

    def test_expired_assignment_is_not_a_live_connection(self):
        g, t = self.g, self.a
        links.register(g.path, "one", 1, "tree1", t)
        g.now = g.host.status("one")["expires"]
        g.host.expire("one", 1, unused_proof="unused")
        g.host.revoke(g.ui["ag"].peer)
        repos = mcp_project.Repositories([dict(db=str(g.path), directory=str(g.path.parent),
                                              tenant=t.tenant, contract=t.contract, project=t.project, actor=t.actor)])
        repos.view = links.View(repos.receivers[t.project], "one", 1, "tree1", t, lambda *a: True, clock=lambda: g.now)
        result = repos.status(t.project, t.operation)["comparison"]
        self.assertEqual(result["gui"], "expired")
        self.assertNotIn("connection", result)

    def test_phase_and_connection_are_independent(self):
        import uncode_snapshot
        from unittest.mock import patch

        g, t = self.g, self.a
        links.register(g.path, "one", 1, "tree1", t)
        repos = mcp_project.Repositories([dict(db=str(g.path), directory=str(g.path.parent),
                                              tenant=t.tenant, contract=t.contract, project=t.project, actor=t.actor)])
        repos.view = links.View(repos.receivers[t.project], "one", 1, "tree1", t, lambda *a: True, clock=lambda: g.now)
        deadline = g.host.status("one")["expires"]

        def verify(phase, state):
            for now in (deadline - 1, deadline, deadline + 1):
                for mode in ("active", "revoked", "expired", "rebound", "missing"):
                    with self.subTest(phase=phase, now=now, mode=mode):
                        with closing(sqlite3.connect(g.path)) as db, db:
                            db.execute("UPDATE gui_peers SET epoch=?, expires=? WHERE actor='ag'",
                                       (2 if mode == "rebound" else 1, {"expired": now, "revoked": 0}.get(mode, 610)))
                            if mode == "missing":
                                db.execute("DELETE FROM gui_peers WHERE actor='ag'")
                        g.now = now
                        late = phase == "offered" and now >= deadline
                        expected = dict(gui="expired-unsettled" if late else phase, mcp="unprocessed", same_revision=None)
                        if mode != "active" and phase in ("offered", "started", "submitted", "confirmed"):
                            expected["connection"] = "disconnected"
                        status = repos.status(t.project, t.operation)
                        snap = uncode_snapshot.snapshot(g.path, t.tenant, t.contract, [t.project], "pc",
                                                        clock=lambda: g.now, view=repos.view)
                        row = snap["sessions"][0]
                        self.assertEqual(status["comparison"], expected)
                        self.assertEqual(row["comparison"], expected)
                        self.assertEqual(row["state"], "reconciling" if late else state)
                        if mode == "missing":
                            g.now = 11
                            g.host.bind(gui.Peer("ag", 1), gui.candidate("ag", gui.TASK).route, "gemini", 610)

        with patch.object(project_manifest, "target", return_value=t.target):
            verify("offered", "queued")
            run = g.take("ag", g.job)
            verify("started", "running")
            g.ui["ag"].report("one", 1, run, "done", "proof")
            verify("submitted", "reconciling")
            g.host.confirm("one", 1, target="tree1", run=run, evidence="proof", decision="done",
                           actuals={replace(gui.WEEK, source="ag"): 1}, observed=("ag", "gemini"))
            verify("confirmed", "completed")
            g.source.receive("one", 1, run, "proof")
            verify("received", "completed")

    def test_both_views_and_withdrawal(self):
        import uncode_snapshot
        from unittest.mock import patch

        t = self.a
        g = self.g
        ids = t.tenant, t.contract, t.project
        repos = mcp_project.Repositories([dict(db=str(g.path), directory=str(g.path.parent),
                                              tenant=t.tenant, contract=t.contract, project=t.project, actor=t.actor)])
        receiver = repos.receivers[t.project]
        args = "one", 1, "tree1", t
        visible = True
        def policy(ns, op, generation, target, actor, check, encoded):
            return visible if ns == t.namespace and actor == t.actor and check == t.operation else False

        view = links.View(receiver, *args, policy, clock=lambda: g.now)

        def read(access):
            repos.view = access
            status = repos.status(t.project, t.operation)
            snap = uncode_snapshot.snapshot(g.path, *ids[:2], [t.project], "pc", clock=lambda: g.now, view=access)
            return status, snap["sessions"][0]

        def compare(phase, check, **detail):
            with patch.object(project_manifest, "target", return_value=t.target):
                before = read(None)
                after = read(view)
                for row in after:
                    self.assertEqual(row.pop("comparison"), dict(gui=phase, mcp=check, same_revision=None, **detail))
                self.assertEqual(before, after)

        self.assertEqual(read(view), read(None))
        links.register(g.path, *args)
        compare("offered", "unprocessed")
        original = g.now
        g.now = g.host.status("one")["expires"]
        compare("expired-unsettled", "unprocessed")
        g.now = original
        run = g.take("ag", g.job)
        compare("started", "unprocessed")
        g.now = 610
        compare("started", "unprocessed", connection="disconnected")
        g.now = original
        g.host.revoke(g.ui["ag"].peer)
        compare("started", "unprocessed", connection="disconnected")
        for visible in (False, None, 1, "yes"):
            self.assertEqual(read(view), read(None))
        def deny(*args):
            raise ValueError("unavailable")
        self.assertEqual(read(links.View(receiver, *args, deny)), read(None))
        visible = False
        self.assertEqual(read(view), read(None))
        visible = True
        self.control.set_history(t, readable=False)
        self.assertEqual(read(view), read(None))
        self.control.set_history(t, readable=True)
        g.host.record_stop("one", 1, target="tree1", run=run, observed=("ag", "gemini"), reason="limit",
                           evidence="sealed", checkpoint="tree1", remaining="rest", contributors=(),
                           actuals={replace(gui.WEEK, source="ag"): 1}, terminated=True,
                           children_terminated=True, edits_saved=True)
        compare("stopped", "unprocessed")
        with closing(sqlite3.connect(g.path)) as db, db:
            db.execute("UPDATE gui_jobs SET generation=2")
        compare("invalid_assignment", "unprocessed")
        links.revoke(g.path, *args)
        self.assertEqual(read(view), read(None))

    def test_check_during_handover(self):
        import threading
        import uncode_snapshot
        from unittest.mock import patch

        g, control = self.g, self.control
        root = g.path.parent
        manifest = root / "manifest.json"
        manifest.write_bytes(b"{}")
        plan = {"plan": "sample"}
        a = replace(self.a, operation="first", plan=runtime.revision(plan), target=project_manifest.target(root))
        b = replace(a, actor="claude", operation="second", assignment="new", reservation="new")
        control.register(a)
        control.limit(a, 5)
        control.publish(a, plan, dict(run=a.run, plan=a.plan, as_of=1))

        def connect(t, op):
            control.grant(t, enabled=True, expires=runtime.now_ms()+60000)
            links.register(g.path, op, 1, "tree1", t)
            repos = mcp_project.Repositories([dict(db=str(g.path), directory=str(root), tenant=t.tenant,
                                                  contract=t.contract, project=t.project, actor=t.actor)])
            repos.view = links.View(repos.receivers[t.project], op, 1, "tree1", t, lambda *key: True, clock=lambda: g.now)
            return repos

        def check(repos, t, op, phase, result, **detail):
            row = repos.status(t.project, t.operation)
            snap = uncode_snapshot.snapshot(g.path, t.tenant, t.contract, [t.project], "pc",
                                            clock=lambda: g.now, view=repos.view)
            shown = next(item for item in snap["sessions"] if item["title"] == op)
            self.assertEqual(row["comparison"], dict(gui=phase, mcp=result, same_revision=None, **detail))
            self.assertEqual(row["comparison"], shown["comparison"])

        first = connect(a, "one")
        original = g.take("ag", g.job)
        rx = first.receivers[a.project]
        entered = threading.Event()
        wait = rx._wait

        def started(child, ticket):
            entered.set()
            return wait(child, ticket)

        route = {"steps": {"test": {"state": "unstarted", "action": "candidate"}}}
        with patch.object(runtime, "route", return_value=route):
            with patch.object(rx, "_command", return_value=("-c", "import time; time.sleep(15)")), \
                    patch.object(rx, "_wait", side_effect=started), ThreadPoolExecutor(1) as pool:
                future = pool.submit(first.dispatch, a.project, a.operation)
                self.assertTrue(entered.wait(10))
                check(first, a, "one", "started", "running")
                control.register(b)
                control.grant(b, enabled=True, expires=runtime.now_ms()+60000)
                self.assertEqual(future.result(timeout=20)["state"], "stopped")
            check(first, a, "one", "started", "stopped")
            g.host.revoke(g.ui["ag"].peer)
            g.host.record_stop("one", 1, target="tree1", run=original, observed=("ag", "gemini"), reason="limit",
                               evidence="sealed", checkpoint="tree1", remaining="rest", contributors=(),
                               actuals={replace(gui.WEEK, source="ag"): 1}, terminated=True,
                               children_terminated=True, edits_saved=True)
            check(first, a, "one", "stopped", "stopped")
            g.offer(gui.task_for("two"), "claude", replace(gui.BRIEF, previous="one", remaining="rest"))
            second = connect(b, "two")
            task = gui.task_for("two")
            run = g.take("claude", task)
            check(second, b, "two", "started", "unprocessed")
            self.check_board(second, b)
            second.dispatch(b.project, b.operation)
            check(second, b, "two", "started", "pass")
            g.ui["claude"].report("two", 1, run, "done", "proof")
            g.host.confirm("two", 1, target="tree1", run=run, evidence="proof", observed=("claude", "claude"),
                           decision="done", actuals={replace(gui.WEEK, source="claude"): 2})
            g.source.receive("two", 1, run, "proof")
            check(second, b, "two", "received", "pass")
            self.assertFalse(second.view.comparison_failed)
            with patch.object(links, "observation", side_effect=ValueError("unavailable")):
                status = second.status(b.project, b.operation)
                self.assertTrue(second.view.comparison_failed)
                self.assertEqual(status["verdict"], "pass")
                self.assertNotIn("comparison", status)
                snap = uncode_snapshot.snapshot(g.path, b.tenant, b.contract, [b.project], "pc",
                                                clock=lambda: g.now, view=second.view)
                self.assertEqual(len(snap["sessions"]), 2)
                self.assertFalse(any("comparison" in row for row in snap["sessions"]))
            with patch.object(second.view, "for_gui", side_effect=[ValueError("unavailable"), {"gui":"received"}]):
                snap = uncode_snapshot.snapshot(g.path, b.tenant, b.contract, [b.project], "pc",
                                                clock=lambda: g.now, view=second.view)
                self.assertEqual(snap["sessions"][1]["comparison"], {"gui":"received"})
            manifest.write_bytes(b'{"changed":true}')
            check(second, b, "two", "received", "pass", target_status="changed")
            manifest.unlink()
            check(second, b, "two", "received", "pass", target_status="unverified")

    def check_board(self, repos, t):
        import json
        from pathlib import Path
        import shutil
        import subprocess
        from unittest.mock import patch
        import uncode_snapshot

        g = self.g
        images = []
        for receipt, reason in (({"state":"other"}, "unknown"), ({"state":"finished"}, "finished"),
                                ({"state":"reconcile"}, "reconcile"), (None, "unreadable")):
            with (patch.object(links.gui, "_current", side_effect=TypeError),
                  patch.object(project_manifest, "target", return_value="other"),
                  patch.object(repos.receivers[t.project], "_receipt", return_value=receipt,
                                 side_effect=ValueError if receipt is None else None)):
                image = uncode_snapshot.snapshot(g.path, t.tenant, t.contract, [t.project], "pc",
                                                 clock=lambda: g.now, view=repos.view)
                self.assertEqual([r["comparison"] for r in image["sessions"] if "comparison" in r],
                                 [dict(gui="started", mcp="unverified", same_revision=None,
                                       connection="unverified", target_status="changed", reason=reason)])
                images.append(image)
        root = Path(__file__).resolve().parents[1]
        if shutil.which("node") and (root / "uncode/board.mjs").exists():
            subprocess.run(["node", "--input-type=module", "-e", '''
                import {readBoard, render} from "./uncode/board.mjs";
                import {readFileSync} from "node:fs";
                import assert from "node:assert/strict";
                for (const image of JSON.parse(readFileSync(0, "utf8"))) {
                  const board = readBoard(image, key => Buffer.from(key).toString("hex"));
                  assert.equal(board.rows.length, 2);
                  const html = render(board, {timeZone:"UTC"});
                  for (const title of ["one","two"]) assert.ok(html.includes(title));
                }
            '''], cwd=root, input=json.dumps(images), text=True, check=True, timeout=20)
