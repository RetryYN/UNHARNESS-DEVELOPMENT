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
