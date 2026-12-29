"""Isolated GUI peers, disposable clones, real SQLite bookings and receipts."""
from dataclasses import replace
import os
from threading import Event
import unittest
from unittest.mock import patch

import development_supervisor as supervisor
import test_development_gui as fixture


class HostLoop(unittest.TestCase):
    def setUp(self):
        self.case = fixture.DevelopmentGUI()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.enterContext(patch.dict(os.environ, XDG_CONFIG_HOME=str(self.case.repo.root)))
        self.g = self.case.g
        self.stop = Event()
        self.permits = {}

    def queue(self, keys="A"):
        self.case.queue(["ag", "claude"], keys)
        for key in keys:
            self.case.data["live"][key]["snapshot"].update(origin_ms=0, as_of=0)
        self.case.save()

    def allow(self, key, step="scope", actors=("ag", "claude")):
        gui = fixture.gui
        op = key + "-" + step
        run = self.case.data["live"][key]["snapshot"]["run"]
        task = gui.task_for(op, target=self.case.repo.base)
        routes = tuple((self.g.ui[a].peer, gui.candidate(a, task)) for a in actors)
        self.permits[op] = supervisor.Permit(key, run, step, "q1", 400, routes)
        return task

    def loop(self):
        return supervisor.serve(self.g.reopen(), self.g.source.peer, self.permits, self.stop, interval=1)

    @staticmethod
    def new(result):
        return {item["operation"]: actor for actor, item in result["assigned"].items()
                if result["scheduled"][actor]["state"] == "reserved"}

    def test_parallel_then_remaining_after_restart_without_reissuing(self):
        self.queue("ABC")
        tasks = {key + "-scope": self.allow(key) for key in "ABC"}
        first = self.new(next(self.loop()))
        self.assertEqual(set(first), {"A-scope", "B-scope"})
        self.assertEqual(set(first.values()), {"ag", "claude"})
        self.assertEqual(self.new(next(self.loop())), {})
        for op, actor in first.items():
            # complete() requires a single notification and generation 1.
            self.g.complete(actor, tasks[op], "done")
        last = self.new(next(self.loop()))
        self.assertEqual(set(last), {"C-scope"})
        self.g.complete(last["C-scope"], tasks["C-scope"], "done")
        self.assertEqual({self.g.host.status(op)["phase"] for op in tasks}, {"received"})

    def test_only_receipt_advances_loop_without_rewriting_order(self):
        self.queue()
        scope, spec = self.allow("A", actors=("ag",)), self.allow("A", "spec", ("ag",))
        before = self.case.path.read_bytes()
        loop = self.loop()
        with patch.object(self.stop, "wait", return_value=False):
            self.assertEqual(self.new(next(loop)), {"A-scope": "ag"})
            self.assertEqual(self.new(next(loop)), {})
            self.g.complete("ag", scope, "done")
            self.assertEqual(self.new(next(loop)), {"A-spec": "ag"})
            self.g.complete("ag", spec, "done")
            self.stop.set()
            self.assertEqual(list(loop), [])
        self.assertEqual(self.case.path.read_bytes(), before)

    def test_missing_or_changed_permission_is_local(self):
        self.queue("ABC")
        self.allow("A")
        self.allow("C")
        op = "A-scope"
        permit = self.permits[op]
        peer, candidate = permit.routes[0]
        wrong = replace(candidate, task=replace(candidate.task, target="old"))
        for field, value in (("run", "old"), ("question", "changed"), ("deadline", self.g.now),
                             ("routes", ((peer, wrong),)), ("routes", ((peer, replace(candidate, approved_until=1)),)),
                             ("routes", ()), ("step", "spec")):
            self.permits[op] = replace(permit, **{field: value})
            supplied = supervisor.offers(self.g.host, self.permits)
            self.assertIsInstance(supplied[op], str)
            self.assertNotIn("B-scope", supplied)
        result = next(self.loop())
        self.assertEqual(set(self.new(result)), {"C-scope"})
        self.assertEqual(set(result["held"]), {"A", "B"})

    def test_peer_replaced_after_planning_cannot_take_old_grant(self):
        self.queue()
        self.allow("A", actors=("ag",))
        supply = supervisor.offers
        def rebound(host, catalog):
            offers = supply(host, catalog)
            peer, candidate = catalog["A-scope"].routes[0]
            host.bind(replace(peer, epoch=2), candidate.route, "gemini", 600)
            return offers
        with patch.object(supervisor, "offers", rebound):
            self.assertFalse(self.new(next(self.loop())))
        self.assertFalse(self.g.source.active())
        self.assertIsInstance(supply(self.g.host, self.permits)["A-scope"], str)

    def test_host_verification_still_required(self):
        self.queue()
        self.allow("A")
        self.g.current = False
        self.assertFalse(self.new(next(self.loop())))
        self.assertFalse(self.g.source.active())

    def test_only_investigate_the_preapproved_failed_attempt(self):
        self.queue()
        task = self.allow("A")
        failure = supervisor.Incident("sample/repo", 3, "b"*40, task.target, "design", 7)
        self.permits["A-scope"] = replace(self.permits["A-scope"], incident=failure)
        with patch.object(supervisor, "ci_route") as signal:
            signal.return_value = dict(action="investigate", jobs={"design": 8})
            self.assertFalse(self.new(next(self.loop())))
            signal.return_value = dict(action="investigate", jobs={"design": 7})
            tick = next(self.loop())
            self.assertEqual(set(self.new(tick)), {"A-scope"})
            self.assertIn("F-017", tick["roadmap"]["unplanned"])


if __name__ == "__main__":
    unittest.main()
