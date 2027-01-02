"""Real GUI ledger and disposable Git tree. Only the host controls the development file."""
from contextlib import closing
from dataclasses import replace
from itertools import product
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

import development as dev
import test_development as cases
import test_work_scope
from test_workers import in_workers

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "unharness"), *sys.path]):
    import test_gui_relay as gui


class Lineage(unittest.TestCase):
    def test_missing_root_is_local(self):
        data = {"orders": {"A": {"root": "gone"}, "B": {"root": "here"}}}
        def check(root, path):
            if root.name == "gone":
                raise FileNotFoundError(root)
        with (patch.object(dev, "git_options", side_effect=check),
              patch.object(dev, "control_path", return_value=Path("control")),
              patch.object(dev, "read", return_value=data)):
            dev.check_location(Path("control"))
            self.assertEqual(dev.git_options.call_count, 2)
            self.assertEqual(dev.check_roots(data, Path("control")), ["A"])
            with self.assertRaises(dev.OutputOverlap):
                dev.check_roots(data, Path("here/control").resolve())
        with patch.object(dev, "git_options", side_effect=dev.OutputOverlap), self.assertRaises(dev.OutputOverlap):
            dev.check_roots(data, Path("control"))


class DevelopmentGUI(unittest.TestCase):
    def setUp(self):
        self.g = gui.Relay()
        self.repo = test_work_scope.Scope()
        for fixture in (self.g, self.repo):
            self.addCleanup(fixture.doCleanups)
            fixture.setUp()
        self.path = self.g.path.with_name("supervisor.json").resolve()
        self.data = cases.batch("A", self.repo.root, self.repo.base)
        self.live = self.data["live"]["A"]
        self.task = gui.task_for("A-scope", target=self.repo.base)
        self.brief = replace(gui.BRIEF, request="A", reference="issue-1", remaining="scope",
                             scope=self.live["snapshot"]["run"])
        self.worker = self.g.ui["ag"]
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.data), encoding="utf-8")

    def add_task(self, key, head, *completed, base=None, workers=("ag", "claude")):
        task, order, live = cases.case(key, self.repo.root, head)
        if base is not None:
            order["base"] = base
        board = self.data["board"]
        board["workers"] = self.data["free"] = task["owners"] = list(workers)
        board["tasks"].append(task)
        live["snapshot"]["run"] = dev.identity(task, order)["run"]
        for grant in live["grants"].values():
            grant["workers"] = task["owners"]
        self.data["orders"][key], self.data["live"][key] = order, live
        cases.receipts(self.data, *completed, key=key)
        self.save()
        return replace(self.brief, request=key, scope=live["snapshot"]["run"])

    def shared_workers(self, free):
        self.data["board"]["tasks"].clear()
        judge = self.add_task("A", self.repo.base, "scope", "spec", "red", "build", "test", "observe")
        self.add_task("B", self.repo.base)
        scope = self.move_order("B", self.clone("parallel"))
        self.data["board"]["tasks"][1]["priority"] = 1
        self.data["free"] = free
        self.save()
        self.g.host.use_development(self.path)
        offers = {}
        for operation, stage, brief in (("A-judge", "review", judge), ("B-scope", "research", scope)):
            task = gui.task_for(operation, stage, self.repo.base)
            offers[operation] = dict(task=task, brief=replace(brief, remaining=operation[2:]),
                                     candidates=[gui.candidate(a, task) for a in ("claude", "ag")])
        offers["A-judge"]["contributors"] = (("ag", "gemini"),)
        result = dev.dispatch(self.g.host, self.g.source.peer, offers)
        self.assertEqual({k: v.get("actor") for k, v in result["scheduled"].items()},
                         {"claude": "claude", "ag": "ag"})
        self.assertEqual(self.g.host.status("A-judge")["actor"], "claude")
        self.assertEqual(self.g.host.status("B-scope")["actor"], "ag")
        self.g.take("ag", offers["B-scope"]["task"])
        self.g.take("claude", offers["A-judge"]["task"])

    def test_shared_workers_first(self):
        self.shared_workers(["ag", "claude"])

    def test_shared_workers_reversed(self):
        self.shared_workers(["claude", "ag"])

    def queue(self, free, keys="ABCD"):
        """Independent requests in the order of their priority, each with its own clone and offer."""
        self.data["board"]["tasks"].clear()
        offers = {}
        for priority, key in enumerate(keys):
            self.add_task(key, self.repo.base)
            brief = self.move_order(key, self.clone(key))
            self.data["board"]["tasks"][-1]["priority"] = priority
            task = gui.task_for(key + "-scope", target=self.repo.base)
            offers[task.operation] = dict(task=task, brief=brief,
                                          candidates=[gui.candidate(a, task) for a in ("ag", "claude")])
        self.data["free"] = free
        self.save()
        self.g.host.use_development(self.path)
        return offers

    def check_sent(self, offers, expected, held=()):
        """A second tick sends nothing twice. The reasons show while a worker is free to try."""
        actors = {}
        for state in ("reserved", "existing"):
            result = dev.dispatch(self.g.host, self.g.source.peer, offers)
            actors = actors or {i["operation"][0]: a for a, i in result["assigned"].items()}
            self.assertEqual("".join(sorted(actors)), expected)
            self.assertEqual({i["operation"][0]: a for a, i in result["assigned"].items()}, actors)
            self.assertEqual({a: s["state"] for a, s in result["scheduled"].items()},
                             dict.fromkeys(actors.values(), state))
            self.assertEqual(result["outcome"], "selected" if expected else "none")
            self.assertFalse(set(result["held"]).intersection(expected))
            if state == "reserved":
                for key, reason in dict(held).items():
                    self.assertRegex(str(result["held"][key]), reason)
        sent = [(n["operation"][0], a) for a in ("ag", "claude") for n in self.g.ui[a].listen()
                if n["kind"] == "request"]
        self.assertEqual(sorted(sent), sorted(actors.items()))
        return actors

    def test_missing_offers_leave_the_other_work(self):
        for free, missing, expected in ((["ag", "claude"], "", "AB"), (["ag", "claude"], "A", "BC"),
                                        (["ag", "claude"], "AB", "CD"), (["claude", "ag"], "A", "BC"),
                                        (["claude", "ag"], "AB", "CD"), (["ag", "claude"], "ABCD", "")):
            with self.subTest(free=free, missing=missing):
                self.setUp()
                offers = self.queue(free)
                for key in missing:
                    del offers[key + "-scope"]
                self.check_sent(offers, expected, dict.fromkeys(missing, "missing authorized offer"))

    def test_refused_offers_leave_the_other_work(self):
        for refused, change, reason in (("AB", lambda o: dict(o, brief=replace(o["brief"], question="q2")),
                                         "outside original instruction"),
                                        ("A", lambda o: dict(o, candidates=[replace(c, needs=()) for c in
                                                                            o["candidates"]]), r"\]\W+scope\W+$"),
                                        ("A", lambda o: {}, "candidates")):
            with self.subTest(refused=refused, reason=reason):
                self.setUp()
                offers = self.queue(["ag", "claude"])
                for key in refused:
                    offers[key + "-scope"] = change(offers[key + "-scope"])
                self.check_sent(offers, "CD" if refused == "AB" else "BC", dict.fromkeys(refused, reason))

    def test_work_refused_for_one_worker_goes_to_the_other(self):
        offers = self.queue(["ag", "claude"], "AB")
        first = offers["A-scope"]["candidates"]
        first[0] = replace(first[0], needs=())
        self.assertEqual(self.check_sent(offers, "AB"), {"A": "claude", "B": "ag"})

    def test_finished_operation_leaves_the_other_work(self):
        """Without origin_ms the finished work stays a candidate until its receipt is recorded."""
        offers = self.queue(["ag"], "AB")
        dev.dispatch(self.g.host, self.g.source.peer, offers)
        self.g.complete("ag", offers["A-scope"]["task"], "done")
        result = dev.dispatch(self.g.host, self.g.source.peer, offers)
        self.assertEqual(result["assigned"]["ag"]["operation"], "B-scope")
        self.assertEqual(result["held"]["A"], {"scope": "operation already received"})

    def test_one_request_takes_one_worker_per_tick(self):
        offers = self.queue(["ag", "claude"], "A")
        cases.receipts(self.data, "scope", "spec", "red", "build")
        for step, actor in (("test", "ag"), ("observe", "claude")):
            self.data["live"]["A"]["grants"][step]["workers"] = [actor]
        self.save()
        brief = offers.pop("A-scope")["brief"]
        for step, stage in (("test", dev.stage("test")), ("observe", "review")):
            task = gui.task_for("A-" + step, stage, self.repo.base)
            offers[task.operation] = dict(task=task, brief=replace(brief, remaining=step),
                                          candidates=[gui.candidate(a, task) for a in ("ag", "claude")])
        offers["A-observe"]["contributors"] = (("nobody", "other"),)
        result = dev.dispatch(self.g.host, self.g.source.peer, offers)
        self.assertEqual([i["operation"] for i in result["assigned"].values()], ["A-test"])

    def test_booked_step_starts_whatever_the_other_step_does(self):
        """The observation is refused for want of an offer, or already runs."""
        for free, running in product((["ag", "claude"], ["claude", "ag"]), (False, True)):
            with self.subTest(free=free, running=running):
                self.setUp()
                offers = self.queue(free, "A")
                cases.receipts(self.data, "scope", "spec", "red", "build")
                grants = self.data["live"]["A"]["grants"]
                grants["test"]["workers"], grants["observe"]["workers"] = ["ag"], ["claude"]
                self.save()
                brief = offers.pop("A-scope")["brief"]
                for step, actor in (("observe", "claude"), ("test", "ag"))[not running:]:
                    task = gui.task_for("A-" + step, dev.stage(step), self.repo.base)
                    offer = dict(task=task, brief=replace(brief, remaining=step),
                                 candidates=[gui.candidate(actor, task)])
                    if step == "observe":
                        offer["contributors"] = (("nobody", "other"),)
                    result = dev.dispatch(self.g.host, self.g.source.peer, {task.operation: offer})
                    self.assertEqual({a: s["state"] for a, s in result["scheduled"].items()}, {actor: "reserved"})
                    self.g.take(actor, task)

    def test_highest_request_is_sent_first(self):
        """Claude cannot take A, by its quota or for want of a reviewer. B must not take ag before that shows."""
        for free, cause in product((["ag", "claude"], ["claude", "ag"]), ("quota", "review")):
            with self.subTest(free=free, cause=cause):
                self.setUp()
                offers = self.queue(free, "AB")
                offers["B-scope"]["candidates"] = offers["B-scope"]["candidates"][:1]
                self.data["live"]["B"]["grants"]["scope"]["workers"] = ["ag"]
                if cause == "quota":
                    window = gui.candidate("claude", gui.TASK).needs[0].window
                    self.g.now += 1
                    self.g.host.ledger.observe(window, gui.Reading(self.g.now, 650, 0))
                else:
                    cases.receipts(self.data, "scope", "spec", "red")
                    first = offers.pop("A-scope")
                    task = gui.task_for("A-build", dev.stage("build"), self.repo.base)
                    review = gui.task_for("plan", "review", self.repo.base)
                    plan = gui.ReviewPlan(review, (gui.candidate("claude", review),), {}, (("nobody", "other"),))
                    offers["A-build"] = dict(task=task, brief=replace(first["brief"], remaining="build"),
                                             candidates=[gui.candidate(a, task) for a in ("ag", "claude")],
                                             review_plan=plan)
                self.save()
                task = offers["A-scope" if cause == "quota" else "A-build"]["task"]
                self.assertEqual(self.check_sent(offers, "A"), {"A": "ag"})
                self.g.take("ag", task)

    def test_input_lost_after_sending_keeps_the_record(self):
        """The highest request is sent, then the next read fails, whichever worker has it."""
        read = dev.snapshot
        for free, actor in ((["ag", "claude"], "claude"), (["claude", "ag"], "ag")):
            with self.subTest(free=free):
                self.setUp()
                offers = self.queue(free)
                with patch.object(dev, "snapshot", side_effect=lambda host: self.fail_read() if any(
                        self.g.ui[a].listen() for a in free) else read(host)):
                    result = dev.dispatch(self.g.host, self.g.source.peer, offers)
                self.assertEqual(({a: i["operation"] for a, i in result["assigned"].items()},
                                  list(result["scheduled"]), result["outcome"], result["reason"]),
                                 ({actor: "A-scope"}, [actor], "selected", "input lost"))

    def fail_read(self):
        raise ValueError("input lost")

    def test_unknown_phase_cannot_release_a_running_worker(self):
        self.reserve()
        self.g.take("ag", self.task)
        self.add_task("B", self.repo.base)
        other = self.move_order("B", self.clone("other"))
        task = gui.task_for("B-scope", target=self.repo.base)
        with closing(sqlite3.connect(self.g.path)) as db, db:
            raw, = db.execute("SELECT data FROM gui_jobs WHERE operation='A-scope'").fetchone()
            job = json.loads(raw)
            self.assertEqual(job["phase"], "started")
            job["phase"] = "unknown"
            db.execute("UPDATE gui_jobs SET data=? WHERE operation='A-scope'", (json.dumps(job),))
        with self.assertRaisesRegex(ValueError, "A-scope generation 1: invalid phase"):
            self.g.offer(task, "ag", other)
        with closing(sqlite3.connect(self.g.path)) as db, db:
            self.assertIsNone(db.execute("SELECT 1 FROM gui_jobs WHERE operation='B-scope'").fetchone())
            damaged = json.loads(raw)
            damaged["brief"]["scope"] = []
            db.execute("UPDATE gui_jobs SET data=? WHERE operation='A-scope'", (json.dumps(damaged),))
        with self.assertRaises(ValueError):
            self.g.offer(task, "ag", other)
        held = {r["operation"]: r["reason"] for r in self.g.host.holds()}
        self.assertIn("unreadable", held["A-scope"])
        state, reason = dev.verdict(dev.snapshot(self.g.host), damaged, self.g.now)
        self.assertEqual(state, "held")
        self.assertIn("invalid brief.scope", reason)
        self.assertEqual(self.g.offer(task, "claude", other)["actor"], "claude")

    def test_another_offer_cannot_rebook_the_same_worker(self):
        self.reserve()
        self.add_task("B", self.repo.base)
        other = self.move_order("B", self.clone("other"))
        task = gui.task_for("B-scope", target=self.repo.base)
        with self.assertRaises(ValueError):
            self.g.offer(task, "ag", other)
        self.assertEqual(self.g.offer(task, "claude", other)["actor"], "claude")

    def check_independent_work(self, actor, judge, authors):
        self.add_task("B", self.repo.base)
        scope = self.move_order("B", self.clone("parallel"))
        self.data["board"]["tasks"][1]["priority"] = 1
        self.data["free"] = [actor]
        self.save()
        a = gui.task_for("A-judge", "review", self.repo.base)
        b = gui.task_for("B-scope", target=self.repo.base)
        offers = {
            "A-judge": dict(task=a, brief=replace(judge, remaining="judge"), contributors=authors,
                            candidates=[gui.candidate(actor, a)]),
            "B-scope": dict(task=b, brief=scope, candidates=[gui.candidate(actor, b)]),
        }
        result = dev.dispatch(self.g.host, self.g.source.peer, offers)
        self.assertEqual(result["assigned"][actor]["operation"], "B-scope")
        self.assertEqual(result["scheduled"][actor]["state"], "reserved")
        self.assertEqual([m["operation"] for m in self.g.ui[actor].listen() if m["kind"] == "request"],
                         ["B-scope"])
        self.g.take(actor, b)

    def test_independent_work_with_declared_author(self):
        self.data["board"]["tasks"].clear()
        judge = self.add_task("A", self.repo.base, "scope", "spec", "red", "build", "test", "observe")
        self.g.host.use_development(self.path)
        self.check_independent_work("claude", judge, (("claude", "anthropic"),))

    def test_independent_work_with_recorded_author(self):
        self.finish_build(self.start_build())
        cases.receipts(self.data, "test", "observe")
        self.live["grants"]["judge"]["workers"] = ["ag", "claude"]
        self.check_independent_work("ag", self.brief, (("codex", "gpt"),))

    def test_spelling_of_a_name_does_not_make_a_reviewer_independent(self):
        self.data["board"]["tasks"].clear()
        self.add_task("A", self.repo.base, "scope", "spec", "red", "build", "test", "observe", workers=["Alice"])
        self.g.host.use_development(self.path)
        task = gui.task_for("A-judge", "review", self.repo.base)
        choice = gui.candidate("claude", task)
        plain = dev.snapshot(self.g.host)
        plain["_peers"] = {"Alice": dict(actor="Alice", family="Claude", route=choice.route.key(), expires=600,
                                         channel="gui", epoch=1)}
        other = ("nobody", "other")
        def record(**changed):
            return dict(dict(operation="old", actor="nobody", family="other", purpose="work", phase="stopped",
                             target=self.repo.base, brief=dict(request="A", scope="old"), started=1, writers=[],
                             repository="gone"), **changed)
        for writer, free in ((other, True), (("alice", "other"), False), (("ALICE", "other"), False),
                             (("nobody", "claude"), False), (("nobody", "CLAUDE"), False)):
            for source, data, offered in (
                    ("offer", {}, writer), ("declared origin", {"_origins": [(self.repo.base, [list(writer)])]}, other),
                    ("author", {"_jobs": [record(actor=writer[0], family=writer[1])]}, other),
                    ("handoff", {"_jobs": [record(writers=[list(writer)])]}, other),
                    ("stop", {"_jobs": [record(stop=dict(contributors=[list(writer)]))]}, other)):
                with self.subTest(writer=writer, source=source):
                    offers = {"A-judge": dict(candidates=[choice], contributors=(offered,))}
                    chosen = dev.choose(plain | data, 11, offers=offers, source="codex")
                    self.assertEqual(list(chosen["assigned"]), ["Alice"] if free else [])
                    self.assertEqual("A" in chosen["held"], not free)

    def test_missing_review_offer_still_excludes_recorded_author(self):
        self.finish_build(self.start_build())
        cases.receipts(self.data, "test", "observe")
        self.add_task("B", self.repo.base)
        scope = self.move_order("B", self.clone("parallel"))
        self.data["board"]["tasks"][1]["priority"] = 1
        self.data["free"] = ["ag"]
        self.live["grants"]["judge"]["workers"] = ["ag"]
        self.save()
        data = dev.snapshot(self.g.host)
        with self.subTest("no offers"):
            self.assertEqual(dev.choose(data, 11)["assigned"]["ag"]["operation"], "B-scope")
        task = gui.task_for("B-scope", target=self.repo.base)
        offer = dict(task=task, brief=scope, candidates=[gui.candidate("ag", task)])
        result = dev.dispatch(self.g.host, self.g.source.peer, {"B-scope": offer})
        self.assertEqual(result["assigned"]["ag"]["operation"], "B-scope")
        self.assertEqual(result["scheduled"]["ag"]["state"], "reserved")
        self.g.take("ag", task)

    def test_dispatch_switch_skips_current_gui_holder(self):
        self.data["board"]["tasks"].clear()
        brief = self.add_task("A", self.repo.base)
        self.g.host.use_development(self.path)
        self.g.offer(self.task, brief=brief)
        offer = dict(task=self.task, brief=brief, switch=gui.Transfer(1, "stopped", "unused", "scope"),
                     candidates=[gui.candidate(a, self.task) for a in ("ag", "claude")])
        result = dev.dispatch(self.g.host, self.g.source.peer, {"A-scope": offer})
        self.assertEqual(list(result["assigned"]), ["claude"])
        self.assertEqual(result["scheduled"]["claude"]["generation"], 2)
        self.g.take("claude", self.task, 2)

    def test_direct_switch_between_gui_and_cli(self):
        from gui_relay import Auxiliary

        self.data["board"]["tasks"].clear()
        brief = self.add_task("A", self.repo.base)
        self.g.host.use_development(self.path)
        self.g.offer(self.task, brief=brief)
        for generation, actor in enumerate(("claude", "ag", "claude"), 1):
            auxiliary = None
            if actor == "ag":
                self.g.host.bind(gui.Peer(actor, 2), gui.candidate(actor, self.task).route,
                                 "gemini", 610, channel="cli")
                auxiliary = Auxiliary(actor, "A-scope", self.repo.base, brief.scope, "local-check", "approval", 500)
            result = self.g.offer(self.task, actor, brief, auxiliary=auxiliary,
                                  switch=gui.Transfer(generation, "stopped", "unused", "scope"))
            self.assertEqual(result["generation"], generation + 1)
        self.g.take("claude", self.task, 4)

    def test_gui_offer_skips_cli_peer(self):
        self.data["board"]["tasks"].clear()
        brief = self.add_task("A", self.repo.base)
        self.g.host.use_development(self.path)
        candidates = [gui.candidate(actor, self.task) for actor in ("ag", "claude")]
        self.g.host.bind(gui.Peer("ag", 2), candidates[0].route, "gemini", 610, channel="cli")
        self.assertEqual(list(dev.choose(dev.snapshot(self.g.host), 11)["assigned"]), ["claude"])
        offer = dict(task=self.task, brief=brief, candidates=candidates)
        result = dev.dispatch(self.g.host, self.g.source.peer, {"A-scope": offer})
        self.assertEqual(list(result["assigned"]), ["claude"])
        self.assertEqual(result["scheduled"]["claude"]["state"], "reserved")
        self.g.take("claude", self.task)

    def test_gui_can_switch_to_authorized_cli_peer(self):
        from gui_relay import Auxiliary

        self.data["board"]["tasks"].clear()
        brief = self.add_task("A", self.repo.base)
        self.g.host.use_development(self.path)
        self.g.offer(self.task, brief=brief)
        candidate = gui.candidate("claude", self.task)
        self.g.ui["claude"] = self.g.host.bind(gui.Peer("claude", 2), candidate.route,
                                               "claude", 610, channel="cli")
        offer = dict(task=self.task, brief=brief, candidates=[candidate],
                     switch=gui.Transfer(1, "stopped", "unused", "scope"),
                     auxiliary=Auxiliary("claude", "A-scope", self.repo.base, brief.scope,
                                         "local-check", "approval", 500))
        result = dev.dispatch(self.g.host, self.g.source.peer, {"A-scope": offer})
        self.assertEqual(result["scheduled"]["claude"]["generation"], 2)
        self.g.take("claude", self.task, 2)

    def test_intermediate_build_cannot_be_self_reviewed(self):
        run = self.start_build()
        path = self.repo.root / "area/owned"
        path.write_bytes(b"first")
        middle = self.repo.commit()
        path.write_bytes(b"second")
        self.live["build_output"] = dict(operation="A-build", head=self.repo.commit())
        self.save()
        self.finish_build(run)
        self.live["enabled"] = False
        self.repo.git("checkout", "-q", "--detach", middle)
        brief = self.add_task("B", middle, "scope", "spec", "red", "build", "test", "observe",
                              base=self.repo.base)
        judge = gui.task_for("B-judge", "review", middle)
        with self.assertRaises(ValueError):
            self.g.offer(judge, "ag", replace(brief, remaining="judge"), contributors=(("codex", "gpt"),))

    def candidates_for(self, key, base, head):
        self.add_task(key, head, "scope", "spec", "red", "build", "test", "observe",
                      base=base, workers=("ag", "claude", "codex"))
        data = dev.snapshot(self.g.host)
        candidates = set()
        for actor in ("ag", "claude", "codex"):
            data["free"] = [actor]
            if dev.choose(data, 11)["assigned"].get(actor, {}).get("operation") == key + "-judge":
                candidates.add(actor)
        self.data["live"][key]["enabled"] = False
        return candidates

    def clone(self, name):
        import tempfile
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve() / name
        self.repo.git("clone", "-q", "--no-hardlinks", str(self.repo.root), str(root))
        return root

    def test_shared_clone_holds_only_other_lineage(self):
        self.finish_build(self.start_build())
        self.live["enabled"] = False
        self.add_task("B", self.repo.base)
        self.add_task("C", self.repo.base)
        self.move_order("C", self.clone("independent"))
        result = dev.choose(dev.snapshot(self.g.host), 11)
        self.assertIn("dedicated clone", result["held"]["B"])
        self.assertEqual({j["task"] for j in result["assigned"].values()}, {"C"})
        other = self.repo.root.parent / (self.repo.root.name + "-linked")
        self.repo.git("worktree", "add", "-q", "--detach", str(other))
        self.addCleanup(self.repo.git, "worktree", "remove", str(other))
        self.move_order("B", other)
        self.assertIn("dedicated clone", dev.choose(dev.snapshot(self.g.host), 11)["held"]["B"])

    def move_order(self, key, root):
        order = self.data["orders"][key]
        order["root"] = str(root)
        task = next(t for t in self.data["board"]["tasks"] if t["id"] == key)
        live = self.data["live"][key]
        live["snapshot"]["run"] = dev.identity(task, order)["run"]
        for row in live["snapshot"]["attempts"]:
            row["run"] = live["snapshot"]["run"]
        self.save()
        return replace(self.brief, request=key, scope=live["snapshot"]["run"])

    def test_first_start_requires_standalone_clone(self):
        self.reserve()
        self.worker.ack(self.worker.listen()[0]["seq"])
        args = ("A-scope", 1, self.repo.base, self.brief.question)
        alternate = self.repo.root / ".git/objects/info/alternates"
        alternate.write_text("", encoding="ascii")
        with self.assertRaisesRegex(ValueError, "alternate"):
            self.worker.start(*args)
        alternate.unlink()
        with patch.dict(os.environ, GIT_ALTERNATE_OBJECT_DIRECTORIES="external"):
            with self.assertRaisesRegex(ValueError, "alternate"):
                self.worker.start(*args)
        self.repo.git("config", "core.alternateRefsPrefixes", "refs/heads")
        with self.assertRaisesRegex(ValueError, "alternate"):
            self.worker.start(*args)
        self.repo.git("config", "--unset", "core.alternateRefsPrefixes")
        self.assertTrue(self.worker.start(*args)["start"])

    def test_invalidation_reason_is_visible(self):
        self.finish_build(self.start_build())
        self.live["snapshot"]["origin_ms"] = 9999999
        self.save()
        result = dev.choose(dev.snapshot(self.g.host), 11)
        self.assertIn("invalid run clock", result["held"]["A"])
        self.assertFalse(result["assigned"])

    def test_future_origin_is_refused_before_the_start(self):
        self.live["snapshot"]["origin_ms"] = 9999999
        self.save()
        self.reserve()
        self.worker.ack(self.worker.listen()[0]["seq"])
        args = ("A-scope", 1, self.repo.base, self.brief.question)
        with self.assertRaisesRegex(ValueError, "origin_ms"):
            self.worker.start(*args)
        self.assertNotIn("started", self.g.host.status("A-scope"))
        self.live["snapshot"]["origin_ms"] = 0
        self.save()
        self.assertTrue(self.worker.start(*args)["start"])

    def test_unreported_rename_without_new_build(self):
        self.start_build()
        source = self.repo.root / "area/loose"
        source.write_bytes(b"untracked")
        self.live["enabled"] = False
        self.save()
        dev.snapshot(self.g.host)
        self.repo.git("checkout", "-qb", "elsewhere")
        source.rename(self.repo.root / "area/renamed")
        head = self.repo.commit()
        self.assertFalse(self.candidates_for("B", self.repo.base, head))
        result = dev.choose(dev.snapshot(self.g.host), 11)
        self.assertIn(head, result["held"]["B"])
        self.assertIn("supervisor", result["held"]["B"])

    def test_unexplained_commit_requires_host(self):
        self.live["enabled"] = False
        self.g.host.use_development(self.path)
        (self.repo.root / "area/owned").write_bytes(b"manual")
        head = self.repo.commit()
        self.assertFalse(self.candidates_for("B", self.repo.base, head))
        self.add_task("C", head, workers=("ag", "claude", "codex"))
        self.data["live"]["B"]["enabled"] = True
        self.save()
        result = dev.choose(dev.snapshot(self.g.host), 11)
        self.assertIn("unexplained", result["held"]["B"])
        self.assertEqual({j["task"] for j in result["assigned"].values()}, {"C"})
        self.assertFalse(hasattr(self.worker, "declare_origin"))
        brief = self.move_order("B", self.repo.root)
        with self.assertRaisesRegex(ValueError, "unexplained"):
            self.g.offer(gui.task_for("B-judge", "review", head), "claude",
                         replace(brief, remaining="judge"), contributors=(("ag", "gemini"),))
        self.g.host.declare_origin(head, "manual-fix", (("ag", "gemini"),))
        self.data["live"]["B"]["enabled"] = self.data["live"]["C"]["enabled"] = False
        self.assertEqual(self.candidates_for("D", self.repo.base, head), {"claude", "codex"})

    def test_work_empty_contributors(self):
        self.reserve()
        run = self.g.take("ag", self.task)
        receipt = self.submit(run)
        for extra in ((), None, ()):
            self.assertEqual(self.g.host.confirm("A-scope", 1, contributors=extra, **receipt), "confirmed")
        self.g.source.receive("A-scope", 1, run, "proof")
        self.assertEqual(self.g.host.confirm("A-scope", 1, contributors=None, **receipt), "received")
        for invalid in ([], (("other", "other"),)):
            with self.assertRaises(ValueError):
                self.g.host.confirm("A-scope", 1, contributors=invalid, **receipt)
        with self.assertRaises(ValueError):
            self.g.host.declare_origin(self.repo.base, "origin", ())

    def test_review_empty_contributors(self):
        self.live["enabled"] = False
        brief = self.add_task("B", self.repo.base, "scope", "spec", "red", "build", "test", "observe")
        self.g.host.use_development(self.path)
        task = gui.task_for("B-judge", "review", self.repo.base)
        authors = (("codex", "gpt"),)
        self.g.offer(task, "ag", replace(brief, remaining="judge"), contributors=authors)
        run = self.g.take("ag", task)
        self.worker.report("B-judge", 1, run, "pass", "proof")
        receipt = dict(run=run, evidence="proof", observed=("ag", "gemini"), target=self.repo.base,
                       actuals={replace(gui.WEEK, source="ag"): 2}, blind=True, decision="pass")
        for extra in (None, ()):
            with self.assertRaisesRegex(ValueError, "unconfirmed review"):
                self.g.host.confirm("B-judge", 1, contributors=extra, **receipt)
        self.assertEqual(self.g.host.confirm("B-judge", 1, contributors=authors, **receipt), "confirmed")

    def test_unreported_import_from_disabled_clone(self):
        self.unreported_import("disabled")

    def test_import_after_expiry(self):
        self.unreported_import("expired")

    def test_import_after_stop(self):
        self.unreported_import("stopped")

    def unreported_import(self, state):
        self.reserve()
        run = self.g.take("ag", self.task)
        if state == "stopped":
            self.data["board"]["tasks"][0]["priority"] = 3
            self.g.host.record_stop("A-scope", 1, target=self.repo.base, run=run, observed=("ag", "gemini"),
                reason="limit", evidence="sealed", checkpoint=self.repo.base, remaining="tail", contributors=(),
                actuals={replace(gui.WEEK, source="ag"): 1}, terminated=True, children_terminated=True, edits_saved=True)
        elif state == "expired":
            self.live["expires"] = self.g.now
        else:
            self.live["enabled"] = False
        self.save()
        original = self.repo.root
        clone = self.clone("consumer")
        (original / "area/owned").write_bytes(b"stashed")
        self.repo.git("stash", "push", "-q")
        hidden = self.repo.git("rev-parse", "refs/stash")
        self.repo.git("checkout", "-qb", "side")
        (original / "area/owned").write_bytes(b"side")
        head = self.repo.commit()
        self.checkout_base()
        self.repo.root = clone
        brief = self.add_task("B", self.repo.base, "scope", "spec", "red", workers=("ag", "codex", "claude"))
        live = self.data["live"]["B"]
        live["snapshot"]["origin_ms"] = 0
        self.save()
        build = gui.task_for("B-build", "implementation", self.repo.base)
        review = gui.task_for("plan", "review", self.repo.base)
        plan = gui.ReviewPlan(review, (gui.candidate("ag", review),), {}, ())
        self.g.host.schedule(self.g.ui["claude"].peer, replace(brief, remaining="build"),
                             build, [gui.candidate("codex", build)], review_plan=plan)
        field = "after_stop" if state == "stopped" else "discovered"
        self.assertTrue({head, hidden} <= set(self.g.host.status("A-scope")[field]))
        run = self.g.take("codex", build)
        self.repo.git("fetch", "-q", str(original), "side")
        self.repo.git("merge", "--ff-only", "FETCH_HEAD")
        live["build_output"] = dict(operation="B-build", head=head)
        self.save()
        self.g.ui["codex"].report("B-build", 1, run, "done", "proof")
        self.g.host.confirm("B-build", 1, run=run, evidence="proof", observed=("codex", "gpt"),
                            target=self.repo.base, actuals={replace(gui.WEEK, source="codex"): 2}, decision="done")
        self.g.ui["claude"].receive("B-build", 1, run, "proof")
        live["enabled"] = False
        # Check another free actor of the same family even when A is busy.
        self.assertEqual(self.candidates_for("C", self.repo.base, head), {"claude"})
        self.g.host.bind(gui.Peer("claude", 2), gui.candidate("claude", review).route, "gemini", 610)
        self.assertFalse(self.candidates_for("D", self.repo.base, head))

    def test_legacy_output_needs_origin_only_in_range(self):
        from gui_relay import _load, _save
        from runtime import transaction
        run = self.start_build()
        with transaction(self.g.path) as db:
            job = _load(db, self.g.host.scope, "A-build", 1)
            for field in ("repository", "clone_root", "baseline"):
                job.pop(field)
            _save(db, self.g.host.scope, job)
        (self.repo.root / "area/owned").write_bytes(b"legacy")
        head = self.repo.commit()
        self.live["build_output"] = dict(operation="A-build", head=head)
        self.save()
        self.finish_build(run)
        self.live["enabled"] = False
        self.assertFalse(self.candidates_for("B", self.repo.base, head))
        self.assertEqual(self.candidates_for("pinned", head, head), {"claude", "codex"})
        self.g.host.declare_origin(head, "legacy", (("ag", "gemini"),))
        self.assertEqual(self.candidates_for("C", self.repo.base, head), {"claude", "codex"})
        self.checkout_base()
        self.assertEqual(self.candidates_for("D", self.repo.base, self.repo.base), {"ag", "claude", "codex"})

    def test_past_workers_can_review_unrelated_work(self):
        self.g.host.use_development(self.path)
        self.live["enabled"] = False
        workers = ("ag", "claude", "codex")
        for i, actor in enumerate(workers):
            key = "past" + str(i)
            root = self.clone(key)
            self.add_task(key, self.repo.base, "scope", "spec", "red", workers=workers)
            brief = self.move_order(key, root)
            live = self.data["live"][key]
            live["snapshot"]["origin_ms"] = 0
            self.save()
            build = gui.task_for(key+"-build", "implementation", self.repo.base)
            review = gui.task_for(key+"-review", "review", self.repo.base)
            sender = workers[(i+1) % 3]
            plan = gui.ReviewPlan(review, (gui.candidate(workers[(i+2) % 3], review),), {}, ())
            self.g.host.schedule(self.g.ui[sender].peer, replace(brief, remaining="build"),
                                 build, [gui.candidate(actor, build)], review_plan=plan)
            self.g.complete(actor, build, "done", sender=sender)
            live["enabled"] = False
        (self.repo.root / "area/owned").write_bytes(b"unrelated")
        head = self.repo.commit()
        self.g.host.declare_origin(head, "external", (("external", "other"),))
        self.assertEqual(self.candidates_for("fresh", self.repo.base, head), set(workers))

    def test_declared_build_helper(self):
        run = self.start_build()
        (self.repo.root / "area/owned").write_bytes(b"work")
        head = self.repo.commit()
        self.live["build_output"] = dict(operation="A-build", head=head)
        self.save()
        self.finish_build(run, contributors=(("child", "gpt"),))
        self.live["enabled"] = False
        self.assertEqual(self.candidates_for("B", self.repo.base, head), {"claude"})
        self.checkout_base()
        self.assertEqual(self.candidates_for("C", self.repo.base, self.repo.base),
                         {"ag", "claude", "codex"})

    def checkout_base(self):
        self.repo.git("checkout", "-q", "--detach", self.repo.base)
        return self.repo.base

    def handoff(self, mode):
        self.data["board"]["tasks"].clear()
        workers = ("ag", "claude", "codex")
        brief = self.add_task("A", self.repo.base, "scope", "spec", workers=workers)
        live = self.data["live"]["A"]
        snap = live["snapshot"]
        snap["origin_ms"] = 0
        for row in snap["attempts"]:
            row.update(start=0, delivered=0, received=0)
        self.save()
        self.g.host.use_development(self.path)
        red = gui.task_for("A-red", "red", self.repo.base)
        self.g.offer(red, brief=replace(brief, remaining="red"))
        run = self.g.take("ag", red)
        path = self.repo.root / "area/owned"
        path.write_bytes(b"test")
        if mode == "red_commit":
            saved = self.repo.commit()
            with self.assertRaisesRegex(ValueError, "preserve red commit"):
                self.worker.report("A-red", 1, run, "done", "proof")
            self.checkout_base()
            self.repo.git("restore", "--source", saved, "area/owned")
        if mode == "stop":
            self.g.host.record_stop("A-red", 1, target=self.repo.base, run=run, observed=("ag", "gemini"),
                reason="limit", evidence="sealed", checkpoint=self.repo.base, remaining="tail", contributors=(),
                actuals={replace(gui.WEEK, source="ag"): 1}, terminated=True, children_terminated=True, edits_saved=True)
            cases.receipts(self.data, "red")
        elif mode == "disabled":
            live["enabled"] = False
            self.save()
            dev.snapshot(self.g.host)
            live["enabled"] = True
            cases.receipts(self.data, "red")
        else:
            self.worker.report("A-red", 1, run, "done", "proof")
            self.g.host.confirm("A-red", 1, run=run, evidence="proof", observed=("ag", "gemini"),
                                target=self.repo.base, actuals={replace(gui.WEEK, source="ag"): 2}, decision="done")
            self.g.source.receive("A-red", 1, run, "proof")
        self.save()
        build = gui.task_for("A-build", "implementation", self.repo.base)
        review = gui.task_for("plan", "review", self.repo.base)
        plan = gui.ReviewPlan(review, (gui.candidate("ag", review),), {}, ())
        self.g.host.schedule(self.g.ui["claude"].peer, replace(brief, remaining="build"),
                             build, [gui.candidate("codex", build)], review_plan=plan)
        run = self.g.take("codex", build)
        if mode == "side":
            self.repo.git("checkout", "-qb", "side")
            self.repo.commit()
            self.checkout_base()
            self.repo.git("checkout", "side", "--", "area/owned")
        if mode in ("stash", "partial"):
            self.repo.git("stash", "push", "-q")
            if mode == "stash":
                self.repo.git("stash", "pop", "-q")
        if mode == "discard":
            self.repo.git("restore", "area/owned")
        if mode in ("rename", "unreported"):
            (self.repo.root / "area/version").touch()
            self.repo.git("add", "area/version")
            self.repo.git("commit", "-qm", "temporary version")
            self.checkout_base()
            path.rename(self.repo.root / "area/renamed")
        (self.repo.root / "area/next").write_bytes(b"implementation")
        head = self.repo.commit()
        if mode == "unreported":
            live["enabled"] = False
            self.assertFalse(self.candidates_for("unknown", self.repo.base, head))
            self.g.host.declare_origin(head, "observed-build", (("codex", "gpt"),))
            self.assertEqual(self.candidates_for("known", self.repo.base, head), {"claude"})
            return
        live["build_output"] = dict(operation="A-build", head=head)
        self.save()
        self.g.ui["codex"].report("A-build", 1, run, "done", "proof")
        self.g.host.confirm("A-build", 1, run=run, evidence="proof", observed=("codex", "gpt"),
                            target=self.repo.base, actuals={replace(gui.WEEK, source="codex"): 2}, decision="done")
        self.g.ui["claude"].receive("A-build", 1, run, "proof")
        live["enabled"] = False
        self.assertEqual(self.candidates_for("C", self.repo.base, head), {"claude"})
        if mode in ("stop", "discard"):
            original = self.repo.root
            self.repo.root = self.clone("fresh")
            (self.repo.root / "area/fresh").touch()
            later = self.repo.commit()
            self.g.host.declare_origin(later, "manual", (("external", "other"),))
            self.assertEqual(self.candidates_for("fresh", head, later), set(workers))
            self.repo.root = original
        for epoch, family in enumerate(("gpt", "gemini"), 2):
            self.g.host.bind(gui.Peer("claude", epoch), gui.candidate("claude", review).route, family, 610)
            self.assertFalse(self.candidates_for("C"+str(epoch), self.repo.base, head))

    def test_authors_follow_content(self):
        self.handoff("rename")

    def test_disabled_after_rename_commit(self):
        self.handoff("unreported")

    def test_red_commit_recovery(self):
        self.handoff("red_commit")

    def test_stash_restore(self):
        self.handoff("stash")

    def test_side_branch_restore(self):
        self.handoff("side")

    def test_partial_restore(self):
        self.handoff("partial")

    def test_discard(self):
        self.handoff("discard")

    def test_stopped_red_edit(self):
        self.handoff("stop")

    def test_disabled_red_edit(self):
        self.handoff("disabled")

    def test_merge_includes_side_review_writers_but_not_base_writers(self):
        (self.repo.root / "area/base").touch()
        base = self.repo.commit()
        (self.repo.root / "area/side").touch()
        side = self.repo.commit()
        self.repo.git("checkout", "-q", "--detach", base)
        (self.repo.root / "area/main").touch()
        self.repo.commit()
        self.repo.git("merge", "--no-edit", side)
        head = self.repo.git("rev-parse", "HEAD")
        self.data["orders"]["A"]["base"] = base
        self.data["_jobs"] = [
            dict(brief={"request": "B"}, purpose="review", target=sha, writers=[[name, "family"]])
            for sha, name in ((base, "past"), (side, "side"), (head, "merge"))]
        self.data["_origins"] = [(sha, [["host", "origin"]]) for sha in dev.commits(self.repo.root, base, head)]
        self.assertEqual(dev.contributors(self.data, "A", head), {("side", "family"), ("merge", "family"), ("host", "origin")})

    def test_review_writers_survive_missing_declaration(self):
        self.live["enabled"] = False
        brief = self.add_task("B", self.repo.base, "scope", "spec", "red", "build", "test")
        self.g.host.use_development(self.path)
        observe = gui.task_for("B-observe", "review", self.repo.base)
        authors = (("ag", "gemini"),)
        self.g.offer(observe, "claude", replace(brief, remaining="observe"), contributors=authors)
        self.data["live"]["B"]["enabled"] = False
        other = self.add_task("C", self.repo.base, "scope", "spec", "red", "build", "test", "observe")
        with self.subTest("unstarted other request"), self.assertRaises(ValueError):
            self.g.offer(gui.task_for("C-judge", "review", self.repo.base), "ag",
                         replace(other, remaining="judge"), contributors=(("codex", "gpt"),))
        self.data["live"]["C"]["enabled"] = False
        self.data["live"]["B"]["enabled"] = True
        self.save()
        self.g.complete("claude", observe, "pass", authors)
        cases.receipts(self.data, "observe", key="B")
        self.save()
        judge = gui.task_for("B-judge", "review", self.repo.base)
        with self.assertRaises(ValueError):
            self.g.offer(judge, "ag", replace(brief, remaining="judge"), contributors=(("codex", "gpt"),))
        self.g.offer(judge, "claude", replace(brief, remaining="judge"), contributors=authors)
        self.g.complete("claude", judge, "pass", authors)

    def reserve(self):
        self.g.host.use_development(self.path)
        self.assertEqual(self.g.offer(self.task, brief=self.brief)["state"], "reserved")

    def reflect_reservation(self):
        self.data["free"] = []
        self.data["board"]["tasks"][0]["state"] = "reserved"
        self.live["reserved"] = dict(operation="A-scope", worker="ag", generation=1)
        self.save()

    def submit(self, run):
        self.assertEqual(self.worker.report("A-scope", 1, run, "done", "proof"), "submitted")
        return dict(run=run, evidence="proof", observed=("ag", "gemini"), target=self.task.target,
                    actuals={replace(gui.WEEK, source="ag"): 2}, decision="done")

    def start_build(self, *, configured=False):
        board = self.data["board"]
        board["workers"] = self.data["free"] = board["tasks"][0]["owners"] = ["ag", "claude"]
        snap = self.live["snapshot"]
        snap.update(origin_ms=0, run=dev.identity(board["tasks"][0], self.data["orders"]["A"])["run"])
        self.brief = replace(self.brief, scope=snap["run"])
        cases.receipts(self.data, "scope", "spec", "red")
        for row in snap["attempts"]:
            row.update(start=0, delivered=0, received=0)
        self.live["grants"]["observe"]["workers"] = ["ag", "claude"]
        self.save()
        if not configured:
            self.g.host.use_development(self.path)
        build = gui.task_for("A-build", "implementation", self.repo.base)
        review = gui.task_for("plan", "review", self.repo.base)
        plan = gui.ReviewPlan(review, (gui.candidate("claude", review),), {}, ())
        self.g.offer(build, brief=replace(self.brief, remaining="build"), review_plan=plan)
        return self.g.take("ag", build)

    def finish_build(self, run, contributors=None):
        self.worker.report("A-build", 1, run, "done", "proof")
        self.g.host.confirm("A-build", 1, run=run, evidence="proof", observed=("ag", "gemini"), contributors=contributors,
                            target=self.repo.base, actuals={replace(gui.WEEK, source="ag"): 2}, decision="done")
        self.g.source.receive("A-build", 1, run, "proof")

    def checkpoint_offer(self, *, outside=False, diverged=False):
        if diverged:
            (self.repo.root / "area/owned").write_bytes(b"base")
            self.repo.base = self.repo.commit()
            self.data = cases.batch("A", self.repo.root, self.repo.base)
            self.live = self.data["live"]["A"]
        run = self.start_build()
        if diverged:
            self.repo.git("checkout", "-q", "--detach", "HEAD^")
        (self.repo.root / ("outside" if outside else "area/owned")).write_bytes(b"partial")
        head = self.repo.commit()
        self.g.host.record_stop("A-build", 1, target=self.repo.base, run=run,
            observed=("ag", "gemini"), reason="limit", evidence="sealed", checkpoint=head,
            remaining="tail", contributors=(), actuals={replace(gui.WEEK, source="ag"): 1},
            terminated=True, children_terminated=True, edits_saved=True)
        self.live["grants"]["build"].update(operation="tail", remaining="tail", previous="A-build")
        self.save()
        task = gui.task_for("tail", "implementation", head)
        review = gui.task_for("plan-tail", "review", head)
        plan = gui.ReviewPlan(review, (gui.candidate("claude", review),), {}, (("ag", "gemini"),))
        return task, dict(brief=replace(self.brief, remaining="tail", previous="A-build"), review_plan=plan)

    def test_build_checkpoint_reopens_only_clean_remainder(self):
        task, offer = self.checkpoint_offer()
        path = self.repo.root / "area/extra"
        path.write_bytes(b"dirty")
        with self.assertRaises(ValueError):
            self.g.offer(task, **offer)
        path.unlink()
        self.assertEqual(self.g.offer(task, **offer)["state"], "reserved")
        grant = self.live["grants"]["build"]
        grant.update(operation="other", remaining="unrelated", previous=None)
        self.save()
        self.assertFalse(dev.choose(dev.snapshot(self.g.host), 11)["assigned"])
        grant.update(operation="tail", remaining="tail", previous="A-build")
        self.save()
        self.g.complete("ag", task, "done")
        assignment = dev.choose(dev.snapshot(self.g.host), 11)["assigned"]["ag"]
        self.assertEqual((assignment["step"], assignment["target"]), ("test", task.target))
        self.assertEqual(self.g.host.status("tail")["output_commits"], [task.target])

    def test_build_checkpoint_rejects_divergence_and_foreign_edits(self):
        task, offer = self.checkpoint_offer(diverged=True)
        with self.assertRaises(ValueError):
            self.g.offer(task, **offer)

    def test_build_checkpoint_outside_grant(self):
        task, offer = self.checkpoint_offer(outside=True)
        with self.assertRaises(ValueError):
            self.g.offer(task, **offer)

    def merge_external(self, fetch=False, *, reviewer=False, mode="merge"):
        if reviewer:
            self.live["enabled"] = False
            brief = self.add_task("R", self.repo.base, "scope", "spec", "red", "build", "test", "observe")
            self.g.host.use_development(self.path)
            review = gui.task_for("R-judge", "review", self.repo.base)
            authors = (("ag", "gemini"),)
            self.g.offer(review, "claude", replace(brief, remaining="judge"), contributors=authors)
            review_run = self.g.take("claude", review)
        root = self.repo.root
        if fetch:
            self.repo.root = self.clone("foreign")
        self.repo.git("checkout", "-qb", "foreign")
        (self.repo.root / "area/foreign").touch()
        side = self.repo.commit()
        remote = self.repo.root
        self.repo.root = root
        self.checkout_base()
        if reviewer:
            self.g.ui["claude"].report("R-judge", 1, review_run, "fail", "proof")
            self.g.host.confirm("R-judge", 1, run=review_run, evidence="proof", observed=("claude", "claude"),
                                target=self.repo.base, actuals={replace(gui.WEEK, source="claude"): 1},
                                decision="fail", blind=True, contributors=authors)
            self.g.source.receive("R-judge", 1, review_run, "proof")
            self.data["live"]["R"]["enabled"] = False
            self.live["enabled"] = True
        run = self.start_build(configured=reviewer)
        if fetch:
            self.repo.git("fetch", "-q", str(remote), "foreign")
        own = set()
        if mode == "merge":
            (root / "area/local").touch()
            own.add(self.repo.commit())
            self.repo.git("merge", "--no-edit", side)
            own.add(self.repo.git("rev-parse", "HEAD"))
        else:
            self.repo.git("merge", "--ff-only", side)
            if mode == "middle":
                (root / "area/after").touch()
                own.add(self.repo.commit())
        head = self.repo.git("rev-parse", "HEAD")
        self.live["build_output"] = dict(operation="A-build", head=head)
        self.save()
        self.finish_build(run)
        self.live["enabled"] = False
        self.assertFalse(self.candidates_for("unknown", self.repo.base, head))
        self.assertEqual(set(self.g.host.status("A-build")["output_commits"]), own)
        origin = ("claude", "claude") if reviewer else ("human", "human")
        self.g.host.declare_origin(side, "foreign-change", (origin,))
        allowed = {"codex", "ag", "claude"} - {origin[0]}
        self.assertEqual(self.candidates_for("merged", self.repo.base, head), allowed - ({"ag"} if own else set()))
        self.repo.git("checkout", "-q", "--detach", side)
        self.assertIn("ag", self.candidates_for("foreign", self.repo.base, side))

    def test_preexisting_merge(self):
        self.merge_external(False)

    def test_fetched_merge(self):
        self.merge_external(True)

    def test_reviewer_merge(self):
        self.merge_external(reviewer=True)

    def test_reviewer_fast_forward(self):
        self.merge_external(reviewer=True, mode="ff")

    def test_reviewer_middle(self):
        self.merge_external(reviewer=True, mode="middle")

    def test_preexisting_fast_forward(self):
        self.merge_external(mode="ff")

    def test_preexisting_middle(self):
        self.merge_external(mode="middle")

    def test_linked_while_running(self):
        run = self.start_build()
        remove = self.link_tree()
        (self.repo.root / "area/side").touch()
        head = self.repo.commit()
        self.live["enabled"] = False
        self.save()
        dev.snapshot(self.g.host)
        self.assertIn(head, self.g.host.status("A-build")["discovered"])
        self.live.update(enabled=True, build_output=dict(operation="A-build", head=head))
        self.save()
        with self.assertRaisesRegex(ValueError, "linked"):
            self.finish_build(run)
        remove()
        self.finish_build(run)

    def test_retry_dirty_confirmation(self):
        run = self.start_build()
        (self.repo.root / "area/owned").write_bytes(b"unfinished")
        self.worker.report("A-build", 1, run, "done", "proof")
        def confirm():
            return self.g.host.confirm("A-build", 1, run=run, evidence="proof", observed=("ag", "gemini"),
                target=self.repo.base, actuals={replace(gui.WEEK, source="ag"): 2}, decision="done")
        with self.assertRaisesRegex(ValueError, "build_output"):
            confirm()
        head = self.repo.commit()
        with self.assertRaisesRegex(ValueError, "build_output"):
            confirm()
        self.assertEqual(self.g.host.status("A-build")["phase"], "submitted")
        self.live["build_output"] = dict(operation="A-build", head=head)
        self.save()
        self.assertEqual(confirm(), "confirmed")
        self.g.source.receive("A-build", 1, run, "proof")
        self.assertEqual(dev.snapshot(self.g.host)["live"]["A"]["accepted_head"], head)

    def link_tree(self):
        other = self.repo.root.parent / (self.repo.root.name + "-temporary")
        self.repo.git("worktree", "add", "-q", "--detach", str(other))
        def remove():
            if other.exists():
                self.repo.git("worktree", "remove", str(other))
        self.addCleanup(remove)
        return remove

    def test_first_linked_owner_yields_to_other(self):
        self.g.host.use_development(self.path)
        self.add_task("B", self.repo.base)
        self.move_order("B", self.clone("parallel"))
        self.data["free"] = ["ag"]
        self.save()
        remove = self.link_tree()
        result = dev.choose(dev.snapshot(self.g.host), 11)
        self.assertEqual(result["assigned"]["ag"]["task"], "B")
        self.assertIn("linked", result["held"]["A"])
        remove()
        self.assertEqual(dev.choose(dev.snapshot(self.g.host), 11)["assigned"]["ag"]["task"], "A")

    def test_two_reservations_one_clone(self):
        self.g.host.use_development(self.path)
        self.add_task("B", self.repo.base)
        for _ in range(2):
            self.data["board"]["tasks"].reverse()
            self.save()
            result = dev.choose(dev.snapshot(self.g.host), 11)
            self.assertEqual([a["task"] for a in result["assigned"].values()], ["A"])
            self.assertIn("clone", result["held"]["B"])
        self.g.offer(self.task, brief=self.brief)
        self.data["board"]["tasks"][0]["priority"] = 3
        self.save()
        self.assertIn("B", dev.choose(dev.snapshot(self.g.host), 11)["held"])
        self.g.take("ag", self.task)

    def test_repeat_disable_then_finish(self):
        run = self.start_build()
        for i in range(3):
            if i:
                (self.repo.root / f"area/edit{i}").touch()
                head = self.repo.commit()
            self.live["enabled"] = False
            self.save()
            dev.snapshot(self.g.host)
            self.assertEqual(len(self.g.host.status("A-build")["discovered"]), i)
            self.live["enabled"] = True
            self.save()
        self.live["build_output"] = dict(operation="A-build", head=head)
        self.save()
        self.finish_build(run)
        self.live["enabled"] = False
        self.save()
        (self.repo.root / "area/late").touch()
        self.repo.commit()
        dev.snapshot(self.g.host)
        self.assertEqual(len(self.g.host.status("A-build")["discovered"]), 2)

    def test_repeat_disable_then_stop(self):
        run = self.start_build()
        for i in range(2):
            self.live["enabled"] = False
            self.save()
            dev.snapshot(self.g.host)
            self.live["enabled"] = True
            self.save()
            (self.repo.root / f"area/edit{i}").touch()
            head = self.repo.commit()
        self.g.host.record_stop("A-build", 1, target=self.repo.base, run=run, observed=("ag", "gemini"),
            reason="limit", evidence="sealed", checkpoint=head, remaining="tail", contributors=(),
            actuals={replace(gui.WEEK, source="ag"): 1}, terminated=True, children_terminated=True, edits_saved=True)
        self.live["enabled"] = False
        self.save()
        (self.repo.root / "area/later").touch()
        self.repo.commit()
        dev.snapshot(self.g.host)
        self.assertEqual(len(self.g.host.status("A-build")["discovered"]), 2)

    def test_build_commit_advances_only_to_new_target(self):
        run = self.start_build()
        (self.repo.root / "area/owned").write_bytes(b"changed")
        head = self.repo.commit()
        self.live["build_output"] = dict(operation="A-build", head=head)
        self.save()
        self.finish_build(run)
        assignment = dev.choose(dev.snapshot(self.g.host), self.g.now)["assigned"]["ag"]
        self.assertEqual((assignment["step"], assignment["target"]), ("test", head))
        snap = self.live["snapshot"]
        old = list(snap["attempts"])
        cases.receipts(self.data, "test", "observe", "judge")
        for row in snap["attempts"][len(old):]:
            row["target"] = self.repo.base
        self.save()
        self.assertNotIn("feedback", [a["step"] for a in dev.choose(
            dev.snapshot(self.g.host), self.g.now)["assigned"].values()])
        snap["attempts"] = old
        self.save()
        brief = replace(self.brief, remaining="test")
        with self.assertRaises(ValueError):
            self.g.offer(gui.task_for("A-test", "test", self.repo.base), brief=brief)
        self.g.offer(gui.task_for("A-test", "test", head), brief=brief)

    def test_pack_includes_policy_input(self):
        from runtime import INPUT_PATTERNS
        self.assertIn("HARNESS-POLICY.md", INPUT_PATTERNS)

    def test_failed_judgement_then_fix_and_fresh_review(self):
        run = self.start_build()
        (self.repo.root / "area/owned").write_bytes(b"first build")
        head = self.repo.commit()
        self.live["build_output"] = dict(operation="A-build", head=head)
        self.save()
        self.finish_build(run)
        authors = (("ag", "gemini"),)
        self.live["grants"]["judge"]["workers"] = ["claude"]
        self.live["returns"] = {"A-judge": "実装差"}
        self.save()

        def perform(step, actor, decision, previous=None, **extra):
            nonlocal head
            grant = self.live["grants"][step]
            task = gui.task_for(grant["operation"], dev.stage(step), head)
            brief = replace(self.brief, remaining=grant.get("remaining", step), previous=previous)
            if task.purpose == "review":
                extra["contributors"] = authors
            self.g.offer(task, actor, brief, **extra)
            if step != "build":
                self.g.complete(actor, task, decision, authors)
                return
            run = self.g.take(actor, task)
            (self.repo.root / "area/owned").write_bytes(b"corrected")
            head = self.repo.commit()
            self.live["build_output"] = dict(operation="fix", head=head)
            self.save()
            self.worker.report("fix", 1, run, "done", "proof")
            self.g.host.confirm("fix", 1, run=run, evidence="proof", observed=("ag", "gemini"),
                                target=task.target, actuals={replace(gui.WEEK, source="ag"): 2}, decision="done")
            self.g.source.receive("fix", 1, run, "proof")
            self.assertEqual(self.g.host.status("fix")["output_commits"], [head])

        for cycle in (1, 2):
            perform("test", "ag", "done")
            perform("observe", "claude", "pass")
            if cycle == 2:
                perform("judge", "claude", "pass", "fix")
                break
            perform("judge", "claude", "fail")
            for step in ("build", "test", "observe", "judge"):
                op = "fix" if step == "build" else step + "-2"
                self.live["grants"][step].update(operation=op, remaining=op)
            self.live["grants"]["build"]["previous"] = "A-judge"
            self.live["grants"]["judge"]["previous"] = "fix"
            self.save()
            review = gui.task_for("plan2", "review", head)
            plan = gui.ReviewPlan(review, (gui.candidate("claude", review),), {}, authors)
            perform("build", "ag", "done", "A-judge", review_plan=plan)
        self.assertEqual(dev.choose(dev.snapshot(self.g.host), 11)["assigned"]["ag"]["step"], "feedback")

    workers, reviewer = ("ag", "claude"), "claude"

    def round_step(self, step, operation, *, previous=None, decision="done", content=None, stop=None, via=None,
                   helpers=(), replaced=None):
        """Offer, run and close one operation on the current target. Only builds write commits."""
        remaining = operation
        if previous and self.g.host.status(previous)["phase"] == "stopped":
            remaining = self.g.host.status(previous)["stop"]["remaining"]
        self.live["grants"][step].update(operation=operation, remaining=remaining, previous=previous)
        self.save()
        task = gui.task_for(operation, dev.stage(step), self.head)
        brief = replace(self.brief, remaining=remaining, previous=previous)
        actor, authors, extra = "ag", (("ag", "gemini"),), {}
        if step in dev.INDEPENDENT:
            actor, extra["contributors"] = self.reviewer, authors
        if step == "build":
            review = gui.task_for("plan-" + operation, "review", self.head)
            checks = tuple(gui.candidate(a, review) for a in ("claude", "codex"))
            extra["review_plan"] = gui.ReviewPlan(review, checks, {}, authors)
        generation = 1
        if via:
            self.assertEqual(self.g.offer(task, via, brief, **extra)["state"], "reserved")
            self.g.host = self.g.reopen()
            extra["switch"] = gui.Transfer(1, "stopped", "unused", remaining)
            generation = 2
        self.assertEqual(self.g.offer(task, actor, brief, **extra)["state"], "reserved")
        if step != "build":
            self.g.complete(actor, task, decision, authors if step in dev.INDEPENDENT else None)
            return
        run = self.g.take(actor, task, generation)
        if content is not None:
            (self.repo.root / "area/owned").write_bytes(content)
            self.head = self.repo.commit()
        usage = {replace(gui.WEEK, source=actor): 1}
        if replaced:
            self.live["grants"][step]["operation"] = replaced
            self.save()
            self.assertRegex({r["operation"]: r["reason"] for r in self.g.host.holds()}[operation], "^dead: grant")
        if stop:
            self.g.host.record_stop(operation, generation, target=task.target, run=run, observed=authors[0],
                reason="limit", evidence="sealed", checkpoint=self.head, remaining=stop, contributors=(),
                actuals=usage, terminated=True, children_terminated=True, edits_saved=True)
            return
        self.live["build_output"] = dict(operation=operation, head=self.head)
        self.save()
        self.worker.report(operation, generation, run, "done", "proof")
        self.g.host.confirm(operation, generation, run=run, evidence="proof", observed=authors[0],
                            target=task.target, actuals=usage, decision="done", contributors=helpers)
        self.g.source.receive(operation, generation, run, "proof")

    def assigned(self):
        """What a reopened host would start next, and why it holds the request."""
        data = dev.snapshot(self.g.reopen())
        data["free"] = data["board"]["workers"]
        result = dev.choose(data, 11)
        return [(a["step"], a["target"]) for a in result["assigned"].values()], result["held"].get("A")

    def first_inputs(self, returns):
        """From scope.1 to red.1 with one author and one reviewer."""
        board = self.data["board"]
        board["workers"] = self.data["free"] = board["tasks"][0]["owners"] = list(self.workers)
        snap, self.head = self.live["snapshot"], self.repo.base
        snap.update(origin_ms=0, as_of=0, run=dev.identity(board["tasks"][0], self.data["orders"]["A"])["run"])
        self.brief = replace(self.brief, scope=snap["run"])
        for step in ("judge", "observe"):
            self.live["grants"][step]["workers"] = list(self.workers[1:])
        self.live["grants"]["build"]["workers"] = ["ag", "claude"]
        self.live["returns"] = returns
        self.save()
        self.g.host.use_development(self.path)
        for step in ("scope", "spec", "red"):
            self.round_step(step, step + ".1")

    def first_build(self, returns):
        self.first_inputs(returns)
        self.round_step("build", "build.1", content=b"first")

    def failed_round(self, cause="実装差"):
        """Fail judge.1, then redo the steps before the next build."""
        self.first_build({"judge.1": cause})
        self.round_step("test", "test.1")
        self.round_step("observe", "observe.1", decision="pass")
        self.round_step("judge", "judge.1", decision="fail")
        previous = "judge.1"
        for step in {"期待の誤り": ("spec", "red"), "独立候補なし": ("scope", "spec", "red")}.get(cause, ()):
            self.round_step(step, step + ".2", previous=previous)
            previous = step + ".2"
        return previous

    def resume_round(self, stops, final, *, cause="実装差", via=None):
        """Stop once per content, None for no new commit, then complete the preserved remainder."""
        previous = self.failed_round(cause)
        for i, content in enumerate(stops, 2):
            self.round_step("build", f"build.{i}", previous=previous, content=content, stop=f"rest.{i}")
            previous = f"build.{i}"
            self.live["grants"]["build"].update(operation=f"build.{i+1}", remaining=f"rest.{i}", previous=previous)
            self.save()
            # A stopped build opens neither a test nor a review.
            self.assertEqual(self.assigned(), ([("build", self.head)], None))
        self.round_step("build", f"build.{len(stops) + 2}", previous=previous, content=final, via=via)
        # Every check of an earlier version has to be repeated on the final build.
        for step in ("test", "observe", "judge"):
            self.assertIn((step, self.head), self.assigned()[0])
            self.round_step(step, step + ".final", decision="done" if step == "test" else "pass")
        self.assertEqual(self.assigned()[0], [("feedback", self.head)])

    def test_second_round_checkpoint_resumes(self):
        self.resume_round([b"partial"], b"complete")

    def test_second_round_checkpoint_is_the_result(self):
        self.resume_round([b"partial"], None)

    def test_second_round_two_checkpoints(self):
        self.resume_round([b"partial", b"more"], b"complete")

    def test_second_round_checkpoint_equals_target(self):
        self.resume_round([None], b"complete")

    def test_second_round_second_stop_adds_nothing(self):
        self.resume_round([b"partial", None], None)

    def test_second_round_returns_to_rejected_content(self):
        self.resume_round([b"partial"], b"first")

    def test_second_round_checkpoint_after_spec_return(self):
        self.resume_round([b"partial"], b"complete", cause="期待の誤り")

    def test_second_round_checkpoint_after_scope_return(self):
        self.resume_round([b"partial"], b"complete", cause="独立候補なし")

    def test_second_round_remainder_changes_hands(self):
        self.resume_round([b"partial"], b"complete", via="claude")

    def test_second_round_receipts_in_separate_seconds(self):
        from runtime import transaction

        previous = self.failed_round()
        self.round_step("build", "build.2", previous=previous, content=b"partial", stop="rest")
        with transaction(self.g.path) as db:
            for row, raw in db.execute("SELECT rowid,data FROM gui_jobs ORDER BY rowid").fetchall():
                job = json.loads(raw)
                for i, name in enumerate(("started", "submitted", "received", "stopped")):
                    if name in job:
                        job[name] = (row * 10 + i) * 1000
                db.execute("UPDATE gui_jobs SET data=? WHERE rowid=?", (json.dumps(job), row))
        self.live["grants"]["build"].update(operation="build.3", remaining="rest", previous="build.2")
        self.save()
        self.assertEqual(self.assigned(), ([("build", self.head)], None))

    def test_resumed_build_rejects_late_checks_of_older_versions(self):
        previous, first = self.failed_round(), self.head
        self.round_step("build", "build.2", previous=previous, content=b"partial", stop="rest")
        checkpoint = self.head
        self.round_step("build", "build.3", previous="build.2", content=b"complete")
        live = dev.snapshot(self.g.host)["live"]["A"]
        snap, start = self.live["snapshot"], live["accepted_at"]
        for target in (first, checkpoint, None, self.head):
            snap.update(as_of=start, attempts=[dict(
                plan=snap["plan"], run=snap["run"], id="late", step="test", target=target, start=start,
                delivered=start, received=start, delivered_version="v1", received_version="v1")])
            self.save()
            expected = ([("observe", self.head)], None) if target == self.head else ([], "stale downstream receipt")
            with self.subTest(target=target):
                self.assertEqual(self.assigned(), expected)

    def test_repeated_first_checkpoint_rejects_check_of_the_input(self):
        run = self.start_build()
        (self.repo.root / "area/owned").write_bytes(b"partial")
        self.head = self.repo.commit()
        self.g.host.record_stop("A-build", 1, target=self.repo.base, run=run, observed=("ag", "gemini"),
            reason="limit", evidence="sealed", checkpoint=self.head, remaining="rest", contributors=(),
            actuals={replace(gui.WEEK, source="ag"): 1}, terminated=True, children_terminated=True, edits_saved=True)
        self.round_step("build", "build.2", previous="A-build", stop="rest.2")
        self.round_step("build", "build.3", previous="build.2")
        self.assertIn(("test", self.head), self.assigned()[0])
        cases.receipts(self.data, "test")
        self.live["snapshot"]["attempts"][-1]["target"] = self.repo.base
        self.save()
        self.assertEqual(self.assigned(), ([], "stale downstream receipt"))

    def test_missing_contributor_cannot_hide_build_actor_or_family(self):
        self.finish_build(self.start_build())
        cases.receipts(self.data, "test")
        self.save()
        review = gui.task_for("A-observe", "review", self.repo.base)
        brief = replace(self.brief, remaining="observe")
        authors = (("codex", "gpt"),)
        with self.assertRaises(ValueError):
            self.g.offer(review, "ag", brief, contributors=authors)
        self.g.host.bind(gui.Peer("claude", 2), gui.candidate("claude", review).route, "gemini", 610)
        with self.assertRaises(ValueError):
            self.g.offer(review, "claude", brief, contributors=authors)
        self.g.ui["claude"] = self.g.host.bind(gui.Peer("claude", 3),
                                              gui.candidate("claude", review).route, "claude", 610)
        self.g.offer(review, "claude", brief, contributors=authors)
        self.g.complete("claude", review, "pass", authors)

    def test_unconfigured_host_retains_normal_delivery(self):
        self.assertEqual(self.g.offer()["state"], "reserved")
        self.g.complete("ag", self.g.job, "done")
        with self.assertRaises(ValueError):
            self.g.host.use_development(self.path)

    def test_same_second_return_reopens_scope(self):
        self.live["snapshot"].update(origin_ms=0, as_of=0)
        self.save()
        self.reserve()
        self.g.complete("ag", self.task, "done")
        spec = gui.task_for("A-spec", target=self.repo.base)
        self.g.offer(spec, brief=replace(self.brief, remaining="spec"))
        self.g.complete("ag", spec, "done")
        self.live["returns"] = {"A-spec": "目的と期待が不一致"}
        self.save()
        self.assertEqual(dev.choose(dev.snapshot(self.g.host), 11)["assigned"]["ag"]["step"], "scope")

    def test_parallel_reservation_survives_release_of_test_hold(self):
        cases.receipts(self.data, "scope", "spec", "red", "build")
        snap = self.live["snapshot"]
        snap["holds"] = {"test": "waiting"}
        self.save()
        self.g.host.use_development(self.path)
        review = gui.task_for("A-observe", "review", self.repo.base)
        self.g.offer(review, brief=replace(self.brief, remaining="observe"), contributors=(("codex", "gpt"),))
        snap.pop("holds")
        self.reflect_reservation()
        self.live["reserved"]["operation"] = "A-observe"
        self.save()
        self.g.take("ag", review)

    def test_later_worktree_cannot_contain_control(self):
        other = test_work_scope.Scope()
        self.addCleanup(other.doCleanups)
        other.setUp()
        self.path = other.root / "control.json"
        self.save()
        self.g.host.use_development(self.path)
        self.data["orders"]["B"] = dict(self.data["orders"]["A"], root=str(other.root))
        self.save()
        with self.assertRaises(ValueError):
            self.g.offer(self.task, brief=self.brief)

    def test_parent_resolution_back_into_checkout(self):
        self.g.host.use_development(self.path)
        original = Path.resolve

        def redirect(path, *args, **kwargs):
            # Simulate a parent link swap without requiring symlink privileges.
            if path == self.path:
                return dev.ROOT / "control.json"
            return original(path, *args, **kwargs)

        with patch.object(Path, "resolve", redirect), self.assertRaises(ValueError):
            dev.snapshot(self.g.host)

    def test_explicit_null_build_output_is_invalid(self):
        self.live["build_output"] = None
        self.assertIn("invalid build output", dev.choose(self.data, 11)["held"]["A"])

    def test_deferred_send_rechecks_grant(self):
        self.g.host.use_development(self.path)
        self.g.offer(self.task, brief=self.brief, defer=True)
        self.live["enabled"] = False
        self.save()
        with self.assertRaises(ValueError):
            self.g.source.send("A-scope", 1)
        self.assertFalse(self.worker.listen())

    def test_control_requires_private_path_and_preexisting_supervisor_must_reopen(self):
        inside = self.repo.root / "area" / "supervisor.json"
        inside.write_bytes(self.path.read_bytes())
        with self.assertRaises(ValueError):
            self.g.host.use_development(inside)
        inside.unlink()
        stale = gui.Session(self.g.reopen(), self.worker.peer)
        self.reserve()
        self.worker.ack(self.worker.listen()[0]["seq"])
        args = ("A-scope", 1, self.task.target, self.brief.question)
        with self.assertRaises(ValueError):
            stale.start(*args)
        self.assertTrue(gui.Session(self.g.reopen(), stale.peer).start(*args)["start"])

    def test_redirect_bad_proposal_into_one_gui_offer(self):
        self.data["proposals"] = {"ag": "A-release"}
        self.save()
        self.g.host.use_development(self.path)
        offers = {"A-scope": dict(brief=self.brief, task=self.task,
                                  candidates=[gui.candidate("ag", self.task)])}
        for state in ("reserved", "existing"):
            result = dev.dispatch(self.g.reopen(), self.g.source.peer, offers)
            self.assertEqual(result["corrected"], {"ag": "A-scope"})
            self.assertEqual(result["scheduled"]["ag"]["state"], state)
        notice, = self.worker.listen()
        self.assertEqual((notice["kind"], notice["operation"]), ("request", "A-scope"))
        self.g.complete("ag", self.task, "done")

    def test_loop_reads_confirmed_receipts_without_rewriting_the_original_order(self):
        from threading import Event
        self.data["proposals"] = {"ag": "A-release"}
        self.live["snapshot"].update(origin_ms=0, as_of=0)
        self.save()
        before = self.path.read_bytes()
        self.g.host.use_development(self.path)
        offers = {}
        for step in ("scope", "spec"):
            operation = "A-" + step
            task = gui.task_for(operation, target=self.repo.base)
            offers[operation] = dict(task=task, brief=replace(self.brief, remaining=step),
                                     candidates=[gui.candidate("ag", task)])
        stop = Event()
        with patch.object(stop, "wait", return_value=False):
            ticks = dev.serve(self.g.reopen(), self.g.source.peer, lambda: offers, stop, interval=1)
            for operation in ("A-scope", "A-spec"):
                result = next(ticks)
                self.assertEqual(result["corrected"]["ag"], operation)
                self.assertEqual(result["scheduled"]["ag"]["state"], "reserved")
                self.g.complete("ag", offers[operation]["task"], "done")
            stop.set()
            self.assertEqual(list(ticks), [])
        self.assertEqual(before, self.path.read_bytes())

    def test_serve_continues_after_a_locked_ledger(self):
        from threading import Event
        offers, stop = self.queue(["ag", "claude"], "A"), Event()
        with patch.object(stop, "wait", return_value=False) as wait:
            ticks = dev.serve(self.g.host, self.g.source.peer, lambda: offers, stop, interval=7)
            with closing(sqlite3.connect(self.g.path, isolation_level=None)) as other:
                other.execute("BEGIN EXCLUSIVE")
                self.assertEqual(next(ticks), dict(assigned={}, outcome="unavailable", reason="database is locked"))
                wait.assert_not_called()
            result = next(ticks)
            wait.assert_called_once_with(7)
            self.assertEqual(result["outcome"], "selected")
            self.assertEqual([r["state"] for r in result["scheduled"].values()], ["reserved"])
            stop.set()
            self.assertEqual(list(ticks), [])

    def test_serve_reports_kept_offers_after_a_failure_between_them(self):
        from threading import Event
        offers, stop = self.queue(["ag", "claude"], "AB"), Event()
        schedule, sent = self.g.host.schedule, []

        def fail_second(source, **offer):
            sent.append(offer["task"].operation)
            if len(sent) == 2:
                raise sqlite3.OperationalError("disk I/O error")
            return schedule(source, **offer)

        with patch.object(stop, "wait", return_value=False), patch.object(self.g.host, "schedule", fail_second):
            ticks = dev.serve(self.g.host, self.g.source.peer, lambda: offers, stop, interval=1)
            self.assertEqual(next(ticks), dict(assigned={}, outcome="unavailable", reason="disk I/O error"))
            self.assertEqual(self.g.host.status("A-scope")["phase"], "offered")  # The first booking stays.
            result = next(ticks)
        states = {result["assigned"][a]["operation"]: (r["state"], r["generation"]) for a, r in result["scheduled"].items()}
        self.assertEqual(states, {"A-scope": ("existing", 1), "B-scope": ("reserved", 1)})

    def test_dispatch_with_nothing_sent_is_not_selected_after_a_failure(self):
        offers, snapshot, seen = self.queue(["ag"], "A"), dev.snapshot, []

        def fail_second(host):
            seen.append(host)
            if len(seen) == 2:
                raise ValueError("history cut")
            return snapshot(host)

        with patch.object(dev, "snapshot", fail_second), \
                patch.object(self.g.host, "schedule", Mock(side_effect=ValueError("refused"))):
            result = dev.dispatch(self.g.host, self.g.source.peer, offers)
        self.assertEqual((result["outcome"], result["reason"], result["assigned"]),
                         ("unavailable", "history cut", {}))
        self.assertEqual(result["held"]["A"], {"scope": "refused"})

    def test_replaced_clone_directory_is_a_lineage_hold(self):
        root = self.clone("moved")
        job = dict(repository=dev.repository_id(root), clone_root=str(root) + "-before",
                   purpose="work", phase="prepared", brief=dict(request="A"))
        data = dict(orders=dict(A=dict(root=str(root))), _jobs=[job])
        with self.assertRaisesRegex(dev.LineageHold, "dedicated clone required for this lineage"):
            dev.check_clone(data, "A")

    def test_serve_still_raises_other_errors(self):
        from threading import Event
        ticks = dev.serve(self.g.host, self.g.source.peer, Mock(side_effect=RuntimeError("bug")), Event(), interval=1)
        with self.assertRaisesRegex(RuntimeError, "bug"):
            next(ticks)

    def test_return_reopens_only_the_approved_new_attempt(self):
        self.reserve()
        self.g.complete("ag", self.task, "done")
        cases.receipts(self.data, "scope", "spec")
        self.live["snapshot"]["attempts"][-1]["cause"] = "目的と期待が不一致"
        self.live["grants"]["scope"].update(operation="A-correct", remaining="correct-input",
                                           previous="A-scope")
        self.data["proposals"] = {"ag": "A-build"}
        self.save()
        task = gui.task_for("A-correct", target=self.task.target)
        brief = replace(self.brief, remaining="correct-input", previous="A-scope")
        offer = dict(brief=brief, task=task, candidates=[gui.candidate("ag", task)])
        for state in ("reserved", "existing"):
            event = dev.dispatch(self.g.reopen(), self.g.source.peer, {"A-correct": offer})
            self.assertEqual(event["corrected"]["ag"], "A-correct")
            self.assertEqual(event["scheduled"]["ag"]["state"], state)
        self.g.complete("ag", task, "done")
        self.assertEqual(self.g.host.status("A-scope")["phase"], "received")
        self.assertEqual(self.g.host.status("A-correct")["phase"], "received")

    def test_reject_wrong_assignment_and_preserve_outside_edits(self):
        self.g.host.use_development(self.path)
        for changes in (dict(remaining="spec"), dict(scope="old"), dict(reference="other"),
                        dict(question="q2"), dict(request="B")):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.g.offer(self.task, brief=replace(self.brief, **changes))
        with self.assertRaises(ValueError):
            self.g.offer(replace(self.task, target="other"), brief=self.brief)
        with self.assertRaises(ValueError):
            self.g.offer(replace(self.task, operation="A-spec"), brief=replace(self.brief, remaining="spec"))
        with self.assertRaises(ValueError):
            self.g.offer(self.task, "claude", self.brief)
        outside = self.repo.root / "outside"
        outside.write_bytes(b"preserve")
        with self.assertRaises(ValueError):
            self.g.offer(self.task, brief=self.brief)
        self.assertEqual(outside.read_bytes(), b"preserve")
        self.assertFalse(self.worker.listen())
        self.assertEqual(self.g.host.ledger.balance(replace(gui.WEEK, source="ag"), self.g.now).unreflected, 0)
        outside.unlink()
        self.assertEqual(self.g.offer(self.task, brief=self.brief)["state"], "reserved")

    def crossing_live(self, deadline):
        self.live["expires"] = 500
        self.brief = replace(self.brief, deadline=deadline)
        self.save()
        self.reserve()
        self.worker.ack(self.worker.listen()[0]["seq"])
        args = ("A-scope", 1, self.task.target, self.brief.question)
        original = self.worker.host._process

        def advance(*a, **kw):
            self.g.now = 500
            return original(*a, **kw)

        self.g.now = 499
        with patch.object(self.worker.host, "_process", advance), self.assertRaises(ValueError):
            self.worker.start(*args)
        self.assertEqual(self.g.now, 500)
        self.g.now = 499
        with self.assertRaises(ValueError):
            gui.Session(self.g.reopen(), self.worker.peer).start(*args)

    def test_crossing_live_only(self):
        self.crossing_live(600)

    def test_crossing_live_and_request(self):
        self.crossing_live(500)

    def check_send_clock(self, during_prepare):
        self.live["expires"] = 500
        self.save()
        self.g.host.use_development(self.path)
        self.g.offer(self.task, brief=self.brief, defer=True)
        prepare = dev.prepare

        def timed_prepare(*args, **kwargs):
            self.g.now = 499
            verify = prepare(*args, **kwargs)

            def timed_verify(db, job, clock):
                self.g.now = 499 if during_prepare else 500
                try:
                    verify(db, job, clock)
                finally:
                    self.g.now = 499
            return timed_verify

        self.g.now = 500 if during_prepare else 499
        with patch.object(dev, "prepare", timed_prepare):
            with self.assertRaisesRegex(ValueError, "development"):
                self.g.source.send("A-scope", 1)
        with sqlite3.connect(self.g.host.path) as db:
            self.assertEqual(db.execute("SELECT observed FROM gui_start_checks").fetchall(), [(500,)])

    def test_send_clock_prepare_only(self):
        self.check_send_clock(True)

    def test_send_clock_verify_only(self):
        self.check_send_clock(False)

    def test_live_deadline_deferred_send(self):
        self.live["expires"] = 500
        self.save()
        self.g.host.use_development(self.path)
        self.g.offer(self.task, brief=self.brief, defer=True)
        self.g.now = 500
        with self.assertRaisesRegex(ValueError, "development"):
            self.g.source.send("A-scope", 1)
        self.g.now = 499
        self.g.source.send("A-scope", 1)
        self.worker.ack(self.worker.listen()[0]["seq"])
        with self.assertRaises(ValueError):
            self.worker.start("A-scope", 1, self.task.target, self.brief.question)

    def test_live_deadline_ack_after_connection_expiry(self):
        self.live["expires"] = 500
        self.save()
        self.reserve()
        seq = self.worker.listen()[0]["seq"]
        self.g.now = 1000000
        with self.assertRaisesRegex(ValueError, "inactive connection"):
            self.worker.ack(seq)
        self.g.now = 499
        self.worker.ack(seq)
        with self.assertRaises(ValueError):
            self.worker.start("A-scope", 1, self.task.target, self.brief.question)

    def test_live_deadline_survives_reconnect_after_rollback(self):
        self.live["expires"] = 500
        self.save()
        self.reserve()
        self.worker.ack(self.worker.listen()[0]["seq"])
        args = ("A-scope", 1, self.task.target, self.brief.question)
        for at in (500, 499):
            self.g.now = at
            with self.assertRaises(ValueError):
                gui.Session(self.g.reopen(), self.worker.peer).start(*args)
        self.assertNotIn("run", self.g.host.status("A-scope"))

    def test_old_and_reopened_sessions_recheck_before_first_start(self):
        self.reserve()
        notice, = self.worker.listen()
        self.worker.ack(notice["seq"])
        fresh = gui.Session(self.g.reopen(), self.worker.peer)
        args = ("A-scope", 1, self.task.target, self.brief.question)
        self.path.write_text("{", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.worker.start(*args)
        self.live["enabled"] = False
        self.save()
        for session in (self.worker, fresh):
            with self.assertRaises(ValueError):
                session.start(*args)
        self.live["enabled"] = True
        self.save()
        self.assertEqual(self.g.reopen().status("A-scope")["phase"], "acknowledged")
        first = self.worker.start(*args)
        again = fresh.start(*args)
        self.assertTrue(first["start"])
        self.assertFalse(again["start"])
        self.assertEqual(first["run"], again["run"])

    def test_new_receipt_invalid_snapshot_and_expiry_block_stale_start(self):
        self.reserve()
        self.worker.ack(self.worker.listen()[0]["seq"])
        cases.receipts(self.data, "scope")
        for change in ("advanced", "invalid", "expired"):
            if change == "invalid":
                self.live["snapshot"]["attempts"][0].pop("received_version")
            elif change == "expired":
                self.live["snapshot"]["attempts"].clear()
                self.g.now = self.live["expires"]
            self.save()
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.worker.start("A-scope", 1, self.task.target, self.brief.question)
        self.assertNotIn("run", self.g.host.status("A-scope"))

    def test_reserved_worker_can_start_and_finish_after_reprioritization(self):
        self.reserve()
        self.reflect_reservation()
        self.worker.ack(self.worker.listen()[0]["seq"])
        args = ("A-scope", 1, self.task.target, self.brief.question)
        self.live["reserved"]["generation"] = 2
        self.save()
        with self.assertRaises(ValueError):
            self.worker.start(*args)
        self.reflect_reservation()
        started = self.worker.start(*args)
        self.assertTrue(started["start"])
        self.live["reserved"]["generation"] = 2
        self.save()
        with self.assertRaises(ValueError):
            self.submit(started["run"])
        self.reflect_reservation()
        self.data["board"]["tasks"][0]["priority"] = 1
        self.save()
        final = self.submit(started["run"])
        self.assertEqual(self.g.reopen().confirm("A-scope", 1, **final), "confirmed")
        self.assertEqual(self.g.source.receive("A-scope", 1, started["run"], "proof"), "done")
        self.assertEqual(self.g.host.status("A-scope")["phase"], "received")

    def test_resume_only_the_granted_remainder_after_verified_stop(self):
        self.reserve()
        run = self.g.take("ag", self.task)
        self.worker.report("A-scope", 1, run, "progress", "partial")
        stop = self.g.host.record_stop(
            "A-scope", 1, target=self.task.target, run=run, observed=("ag", "gemini"), reason="limit",
            evidence="signed-stop", checkpoint=self.repo.base, remaining="tail", contributors=(),
            actuals={replace(gui.WEEK, source="ag"): 1}, terminated=True, children_terminated=True,
            edits_saved=True)
        self.assertEqual(stop, "stopped")
        tail = replace(self.task, operation="A-tail")
        brief = replace(self.brief, previous="A-scope", remaining="tail")
        with self.assertRaises(ValueError):
            self.g.offer(tail, brief=brief)
        self.live["grants"]["scope"].update(operation="A-tail", remaining="tail", previous="A-scope")
        self.save()
        self.g.host = self.g.reopen()
        self.assertEqual(self.g.offer(tail, brief=brief)["state"], "reserved")
        self.assertEqual(self.g.host.status("A-scope")["successor"], "A-tail")
        self.assertIn("signed-stop", self.g.host.status("A-tail")["brief"]["evidence"])
        self.g.complete("ag", tail, "done")
        self.assertEqual(self.g.host.status("A-tail")["phase"], "received")

    def test_revalidate_confirmation_and_receive_once_after_recovery(self):
        self.reserve()
        run = self.g.take("ag", self.task)
        self.path.unlink()
        with self.assertRaises(ValueError):
            self.worker.report("A-scope", 1, run, "done", "proof")
        self.assertEqual(self.g.host.status("A-scope")["phase"], "started")
        self.reflect_reservation()
        final = self.submit(run)
        self.live["enabled"] = False
        self.save()
        with self.assertRaises(ValueError):
            self.g.reopen().confirm("A-scope", 1, **final)
        self.assertIsNone(self.g.host.status("A-scope")["windows"][0]["actual"])
        self.live["enabled"] = True
        self.save()
        self.assertEqual(self.g.host.confirm("A-scope", 1, **final), "confirmed")
        self.path.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.g.source.receive("A-scope", 1, run, "proof")
        self.assertEqual(self.g.host.status("A-scope")["phase"], "confirmed")
        self.save()
        for source in (self.g.source, gui.Session(self.g.reopen(), self.g.source.peer)):
            self.assertEqual(source.receive("A-scope", 1, run, "proof"), "done")
        self.assertEqual([m["kind"] for m in self.worker.listen()], ["received"])
        self.assertEqual(self.g.host.status("A-scope")["windows"][0]["actual"], 2)

    def test_delegated_receipt_revalidates_live_control_and_unblocks_next_step(self):
        from gui_relay import ReceiptDelegation

        self.live["snapshot"].update(origin_ms=0, as_of=0)
        self.save()
        self.reserve()
        run = self.g.take("ag", self.task)
        self.assertEqual(self.g.host.confirm("A-scope", 1, **self.submit(run)), "confirmed")
        recipient = self.g.ui["claude"].peer
        grant = ReceiptDelegation(self.g.host.ids, "A", self.g.source.peer.actor, "A-scope", 1,
                                  self.task.target, run, "proof", recipient, "owner", "grant-A-scope", 99)
        host = self.g.reopen(verify_receipt_delegation=(grant,).__contains__)
        self.assertEqual(host.delegate_receipt(grant), "delegated")
        next_task = replace(self.task, operation="A-spec")
        offers = {"A-spec": dict(task=next_task, brief=replace(self.brief, remaining="spec"),
                                 candidates=[gui.candidate("ag", next_task)])}
        source = self.g.source.peer
        self.assertFalse(dev.dispatch(host, source, offers)["scheduled"])
        self.path.write_text("{}", encoding="utf-8")
        with self.assertRaises(ValueError):
            gui.Session(host, recipient).receive("A-scope", 1, run, "proof")
        self.assertEqual(host.status("A-scope")["phase"], "confirmed")
        self.save()
        control = self.path.read_bytes()
        reopened = self.g.reopen(verify_receipt_delegation=(grant,).__contains__)
        self.assertEqual(gui.Session(reopened, recipient).receive("A-scope", 1, run, "proof"), "done")
        self.assertEqual(dev.dispatch(reopened, source, offers)["scheduled"]["ag"]["state"], "reserved")
        self.assertEqual(self.path.read_bytes(), control)
        self.assertEqual(reopened.status("A-scope")["source"], source.actor)
        self.assertEqual(reopened.status("A-spec")["source"], source.actor)

    def second_reviewer(self):
        """A third lineage that may observe and judge."""
        added = patch.dict(gui.ACTORS, glm=("gemini", "glm"))
        added.start()
        self.addCleanup(added.stop)
        choice = gui.candidate("glm", gui.TASK)
        window = choice.needs[0].window
        self.g.host.ledger.configure(window, gui.Policy(cap=60, protect=True))
        self.g.host.ledger.observe(window, gui.Reading(1, 650, 60))
        self.g.ui["glm"] = self.g.host.bind(gui.Peer("glm", 1), choice.route, "glm", 610)
        self.workers = ("ag", "claude", "glm")

    def start_check(self, step="observe", actor="claude", n=1):
        operation = f"{step}.{n}"
        self.live["grants"][step].update(operation=operation, remaining=operation)
        self.data["free"] = [actor]
        self.save()
        task = gui.task_for(operation, dev.stage(step), self.head)
        authors = dict(contributors=(("ag", "gemini"),)) if step in dev.INDEPENDENT else {}
        self.g.offer(task, actor, replace(self.brief, remaining=operation), **authors)
        run = self.g.take(actor, task)
        self.data["free"] = [a for a in self.data["board"]["workers"] if a != actor]
        self.save()
        return dict(target=task.target, run=run, observed=(actor, gui.ACTORS[actor][1]))

    def confirm_check(self, held, operation="observe.1"):
        return self.g.host.confirm(operation, 1, evidence="seen", decision="pass", blind=True, **held,
                                   actuals={replace(gui.WEEK, source="claude"): 1},
                                   contributors=(("ag", "gemini"),))

    def release(self, held, operation="observe.1", **changed):
        data = dict(held, reason="stopped", evidence="ended", checkpoint=held["target"], remaining="replaced",
                    contributors=(), actuals={replace(gui.WEEK, source=held["observed"][0]): 1},
                    terminated=True, children_terminated=True, edits_saved=True)
        return self.g.host.record_stop(operation, 1, **(data | changed))

    def test_expiry_extension_during_lock_wait(self):
        self.first_build({"test.1": "test"})
        held = self.start_check()
        deadline = self.g.now + 2
        self.live["expires"] = deadline
        self.save()
        judge = dev.judge

        def extend(host):
            result = judge(host)
            self.live["expires"] = deadline + 100
            self.save()
            self.g.now = deadline
            return result

        with patch.object(dev, "judge", extend):
            self.assertEqual(self.g.host.holds(), [])
        self.assertEqual(self.g.host.holds(), [])
        with self.assertRaisesRegex(ValueError, "unrelated stop"):
            self.release(held)

        self.live["expires"] = deadline
        self.g.now = deadline - 1
        self.save()
        with patch.object(dev, "judge", extend), self.assertRaisesRegex(ValueError, "changed assignment"):
            self.release(held)

    def test_expiry_recheck_keeps_new_hold_after_read_failure(self):
        self.first_build({"test.1": "test"})
        self.start_check()
        self.live["expires"] = self.g.now + 1
        self.save()
        judge, read = dev.judge, dev.read
        failed = False

        def fail_once(path, *args, **kwargs):
            nonlocal failed
            if not failed and self.g.now == self.live["expires"]:
                failed = True
                raise OSError("control temporarily unavailable")
            return read(path, *args, **kwargs)

        def delayed(host):
            result = judge(host)
            if not failed:
                self.g.now = self.live["expires"]
                self.live["enabled"] = False
                self.save()
            return result

        with patch.object(dev, "judge", delayed), patch.object(dev, "read", fail_once):
            reasons = {r["operation"]: r["reason"] for r in self.g.host.holds()}
        self.assertTrue(failed)
        self.assertEqual(reasons["observe.1"], "dead: request disabled")

    def test_expiry_recheck_handles_deleted_request_key_error(self):
        self.first_build({"test.1": "test"})
        self.start_check()
        self.live["expires"] = self.g.now + 1
        self.save()
        judge = dev.judge
        deleted = False

        def delayed(host):
            nonlocal deleted
            result = judge(host)
            if not deleted:
                deleted = True
                self.g.now = self.live["expires"]
                del self.data["live"]["A"]
                self.save()
            return result

        with patch.object(dev, "judge", delayed):
            reasons = {r["operation"]: r["reason"] for r in self.g.host.holds()}
        self.assertTrue(deleted)
        self.assertIn("observe.1", reasons)
        self.assertNotEqual(reasons["observe.1"], "dead: request expired")

    def test_expiry_does_not_replace_a_hold(self):
        self.first_build({"test.1": "test"})
        held = self.start_check()
        self.live["expires"] = self.g.now + 1
        self.save()
        judge = dev.judge

        def delayed(host):
            data, states = judge(host)
            states["observe.1"] = ("held", "restore evidence")
            self.g.now = self.live["expires"]
            return data, states

        with patch.object(dev, "judge", delayed):
            reasons = {r["operation"]: r["reason"] for r in self.g.host.holds()}
            self.assertEqual(reasons["observe.1"], "held: restore evidence")
            with self.assertRaisesRegex(ValueError, "held: restore evidence"):
                self.release(held)

    def test_stop_ignores_other_request_completion_clock(self):
        self.first_build({"test.1": "test"})
        held = self.start_check()
        deadline = self.g.now + 2
        self.live["expires"] = deadline
        self.add_task("B", self.repo.base)
        other = self.data["live"]["B"]
        other["expires"] = deadline - 1
        self.save()
        with sqlite3.connect(self.g.host.path) as db:
            db.execute("CREATE TABLE gui_mandate_done(scope TEXT, request TEXT, run TEXT)")
            db.execute("INSERT INTO gui_mandate_done VALUES(?,?,?)",
                       (self.g.host.scope, "B", other["snapshot"]["run"]))
        judge = dev.judge

        def delayed(host):
            result = judge(host)
            self.g.now = deadline
            return result

        def complete(task, order, live, jobs, now, **kw):
            return now < live["expires"]

        with patch.object(dev, "_is_mandate_done", complete):
            self.g.now = deadline - 1
            self.assertEqual(self.g.host.holds(), [])
            self.g.now = deadline - 2
            with patch.object(dev, "judge", delayed):
                self.assertEqual(self.release(held), "stopped")

    def test_review_expires_between_judgment_and_ledger_entry(self):
        self.first_build({"test.1": "test"})
        held = self.start_check()
        with self.assertRaisesRegex(ValueError, "unrelated stop"):
            self.release(held)
        judge = dev.judge

        def delayed(host):
            result = judge(host)
            self.assertEqual(result[1]["observe.1"][0], "usable")
            self.g.now += 1
            return result

        with patch.object(dev, "judge", delayed):
            self.live["expires"] = self.g.now + 1
            self.save()
            reasons = {r["operation"]: r["reason"] for r in self.g.host.holds()}
            self.assertEqual(reasons["observe.1"], "dead: request expired")
            self.live["expires"] = self.g.now + 1
            self.save()
            self.assertEqual(self.release(held), "stopped")
        self.assertEqual(self.release(held), "stopped")

    def returned_review(self, phase="started"):
        """The test returns build.1 while observe.1 is still open."""
        self.first_build({"test.1": "実装差"})
        held = self.start_check()
        if phase != "started":
            self.g.ui["claude"].report("observe.1", 1, held["run"], "pass", "seen")
        if phase == "confirmed":
            self.confirm_check(held)
        with self.assertRaisesRegex(ValueError, "unrelated stop"):
            self.release(held)  # Its result still counts.
        self.round_step("test", "test.1")
        return held

    def replaced_review(self, phase="started", stop=None):
        """Then build.2 moves the version."""
        held = self.returned_review(phase)
        self.round_step("build", "build.2", previous="test.1", content=b"next", stop=stop)
        self.data["free"] = self.data["board"]["workers"]
        self.save()
        return held

    def finish(self, n, *steps):
        for step in steps:
            self.assertEqual(self.assigned()[0], [(step, self.head)])
            self.round_step(step, f"{step}.{n}", decision="pass" if step in dev.INDEPENDENT else "done")

    def released_review(self, phase):
        held = self.replaced_review(phase)
        self.finish(2, "test")
        self.live["grants"]["observe"].update(operation="observe.2", remaining="observe.2")
        self.save()
        self.assertEqual(self.assigned()[0], [])
        for changed in (dict(checkpoint=self.head), dict(run="other"), dict(terminated=False)):
            with self.assertRaises(ValueError):
                self.release(held, **changed)
        self.assertEqual([self.release(held), self.release(held)], ["stopped"] * 2)
        with self.assertRaises(ValueError):
            self.release(held, evidence="other")
        self.live["grants"]["observe"].update(operation="observe.1", remaining="observe.1")
        self.save()
        for late in (lambda: self.g.ui["claude"].report("observe.1", 1, held["run"], "pass", "late"),
                     lambda: self.confirm_check(held),
                     lambda: self.g.source.receive("observe.1", 1, held["run"], "seen")):
            with self.assertRaises(ValueError):
                late()
        self.live["grants"]["observe"].update(operation="observe.2", remaining="observe.2")
        self.save()
        self.finish(2, "observe", "judge", "feedback")
        host = self.g.reopen()
        job = host.status("observe.1")
        # A decision confirmed before the stop stays on record, but passes nothing.
        reported = {"started": None, "submitted": {"report": "pass"},
                    "confirmed": {"report": "pass", "decision": "pass"}}[phase]
        self.assertEqual(job.get("withdrawn"), reported)
        for shown in (job, self.g.source.view("observe.1", 1)):
            self.assertFalse({"report", "decision"} & set(shown))
        if reported:
            facts = dict(target=held["target"], run=held["run"], evidence="seen", complete=True)
            self.assertEqual([host.reconcile("observe.1", 1, **facts, merged=m) for m in (True, False)],
                             ["merged-without-pass", "stopped"])
            self.live["grants"]["observe"].update(operation="observe.1", remaining="observe.1")
            self.save()
            self.assertEqual(self.g.ui["claude"].report("observe.1", 1, held["run"], "pass", "seen"), "stopped")
        self.assertEqual((job["phase"], job["stop"]["reason"], job["stop"]["evidence"]),
                         ("stopped", "stopped", "ended"))
        self.assertEqual(job["windows"][0]["actual"], 1)
        attempts = dev.snapshot(self.g.host)["live"]["A"]["snapshot"]["attempts"]
        self.assertNotIn("observe.1", [a["id"] for a in attempts])

    def test_started_check_is_not_given_to_a_second_reviewer_under_a_new_name(self):
        self.second_reviewer()
        self.first_build({})
        held = self.start_check()
        self.live["grants"]["observe"].update(operation="observe.2", remaining="observe.2")
        self.data["free"] = ["glm"]
        self.save()
        task = gui.task_for("observe.2", "review", self.head)
        offer = lambda: self.g.offer(task, "glm", replace(self.brief, remaining="observe.2"),
                                     contributors=(("ag", "gemini"),))
        with self.assertRaisesRegex(ValueError, "check already started by observe.1"):
            offer()  # Whether the first reviewer stopped is still unknown.
        with self.assertRaisesRegex(ValueError, "unknown operation"):
            self.g.host.status("observe.2")  # Nothing stays booked.
        self.assertEqual(self.release(held), "stopped")
        self.assertEqual(offer()["state"], "reserved")

    def test_replaced_running_review_is_released(self):
        self.released_review("started")

    def test_replaced_submitted_review_is_released(self):
        self.released_review("submitted")

    def test_replaced_confirmed_review_is_released(self):
        self.released_review("confirmed")

    def test_checkpoint_releases_the_review_of_the_input(self):
        held = self.replaced_review(stop="rest")
        self.assertEqual(self.release(held), "stopped")
        self.round_step("build", "build.3", previous="build.2", content=b"complete")
        self.finish(3, "test", "observe", "judge", "feedback")

    def test_second_reviewer_finishes_before_the_release(self):
        self.second_reviewer()
        held = self.replaced_review()
        self.reviewer = "glm"
        self.finish(2, "test", "observe", "judge", "feedback")
        self.assertEqual(self.g.host.status("observe.1")["phase"], "started")
        self.assertEqual(self.release(held), "stopped")

    def free_worker(self, actor):
        data = dev.snapshot(self.g.reopen())
        data["free"] = [actor]
        return {a: (row["task"], row["step"]) for a, row in dev.choose(data, 11)["assigned"].items()}

    def test_return_releases_the_review_before_the_next_build(self):
        held = self.returned_review()
        board, workers = self.data["board"], list(self.workers)
        self.add_task("B", self.head, workers=("claude",))
        self.move_order("B", self.clone("parallel"))
        board["workers"] = workers
        self.live["grants"]["build"]["workers"] = ["ag"]
        self.save()
        self.assertEqual(self.free_worker("claude"), {})
        self.assertEqual(self.release(held), "stopped")
        self.assertEqual(self.free_worker("claude"), {"claude": ("B", "scope")})
        board["tasks"].pop()
        self.data["free"] = workers
        self.save()
        self.round_step("build", "build.2", previous="test.1", content=b"next")
        self.finish(2, "test", "observe", "judge", "feedback")

    def test_released_review_leaves_nothing_to_resume(self):
        """The version is unchanged, so only the ledger can tell that the released review was not partial work."""
        held = self.returned_review("submitted")
        self.round_step("build", "build.2", previous="test.1")
        self.assertEqual(self.release(held), "stopped")
        self.assertNotIn("observe.1", [row["operation"] for row in (*self.g.source.active(), *self.g.host.holds())])
        self.assertNotIn("observe.1", [m["operation"] for m in self.g.source.listen() if m["kind"] == "handoff"])
        self.assertIsNone(self.g.source.view("observe.1", 1)["resume"])
        self.finish(2, "test")
        self.live["grants"]["observe"].update(operation="observe.2", remaining="replaced", previous="observe.1")
        self.data["free"] = ["claude"]
        self.save()
        task = gui.task_for("observe.2", "review", self.head)
        with self.assertRaisesRegex(ValueError, "released operation has no remainder"):
            self.g.offer(task, "claude", replace(self.brief, remaining="replaced", previous="observe.1"),
                         contributors=(("ag", "gemini"),))
        self.data["free"] = list(self.workers)
        del self.live["grants"]["observe"]["previous"]
        self.save()
        self.finish(2, "observe", "judge", "feedback")

    def test_unstarted_work_of_an_old_order_waits_for_its_deadline(self):
        self.data["board"]["tasks"].clear()
        brief = self.add_task("A", self.repo.base)
        self.g.host.use_development(self.path)
        self.g.offer(self.task, brief=brief)
        self.data["orders"]["A"]["run"] = "A-next"
        run = dev.identity(self.data["board"]["tasks"][0], self.data["orders"]["A"])["run"]
        self.data["live"]["A"]["snapshot"]["run"] = run
        self.save()
        with self.assertRaisesRegex(ValueError, "outside original instruction"):
            self.g.take("ag", self.task)
        switch = gui.Transfer(1, "stopped", "unused", "scope")
        for used, reason in ((brief, "outside original instruction"), (replace(brief, scope=run), "changed request")):
            with self.assertRaisesRegex(ValueError, reason):
                self.g.offer(self.task, "claude", used, switch=switch)
        with self.assertRaisesRegex(ValueError, "not an expired"):
            self.g.host.expire("A-scope", 1, unused_proof="unused")
        self.data["live"]["A"]["grants"]["scope"].update(operation="scope.next", remaining="scope.next")
        self.save()
        self.assertEqual(self.free_worker("ag"), {})
        self.g.now = self.g.host.status("A-scope")["expires"]
        self.assertEqual(self.g.host.expire("A-scope", 1, unused_proof="unused"), "expired")
        self.assertNotIn("ag", {j["actor"] for j in dev.snapshot(self.g.host)["_jobs"] if j["phase"] in dev.ACTIVE})

    def declared_reviewer(self, phase):
        """The reviewer turns out to have written the change under review."""
        self.first_build({})
        held = self.start_check()
        if phase != "started":
            self.g.ui["claude"].report("observe.1", 1, held["run"], "pass", "seen")
        if phase == "confirmed":
            self.confirm_check(held)
        self.g.host.declare_origin(self.head, "unrelated", (("nobody", "other"),))
        with self.assertRaisesRegex(ValueError, "unrelated stop, usable"):
            self.release(held)
        self.g.host.declare_origin(self.head, "found-later", (("claude", "claude"),))
        self.assertIn(dict(operation="observe.1", generation=1, reason="dead: reviewer not independent"),
                      self.g.host.holds())
        with self.assertRaisesRegex(ValueError, "reviewer not independent: .*record_stop"):
            {"started": lambda: self.g.ui["claude"].report("observe.1", 1, held["run"], "pass", "late"),
             "submitted": lambda: self.confirm_check(held),
             "confirmed": lambda: self.g.source.receive("observe.1", 1, held["run"], "seen")}[phase]()
        self.assertEqual(self.release(held), "stopped")
        self.live["grants"]["observe"].update(operation="observe.2", remaining="observe.2", workers=["claude"])
        self.save()
        self.assertEqual(self.free_worker("claude"), {})  # Not again on this change.

    def test_reviewer_declared_after_the_start_is_released(self):
        self.declared_reviewer("started")

    def test_reviewer_declared_after_the_report_is_released(self):
        self.declared_reviewer("submitted")

    def test_reviewer_declared_after_the_confirmation_is_released(self):
        self.declared_reviewer("confirmed")

    def replaced_order(self, phase):
        """The order was wrong, so the supervisor replaces it while its review is open."""
        self.first_build({})
        held = self.start_check()
        if phase != "started":
            self.g.ui["claude"].report("observe.1", 1, held["run"], "pass", "seen")
        if phase == "confirmed":
            self.confirm_check(held)
        board, workers = self.data["board"], list(self.workers)
        self.add_task("B", self.head, workers=("claude",))
        self.move_order("B", self.clone("parallel"))
        board["workers"] = workers
        with self.assertRaisesRegex(ValueError, "unrelated stop"):
            self.release(held)  # Its result still counts.
        old, snap = self.brief, self.live["snapshot"]
        self.data["orders"]["A"].update(run="A-next", head=self.head)
        self.save()
        with self.assertRaisesRegex(ValueError, "unrelated stop, held: restore the "):
            self.release(held)  # The snapshot still names the old version.
        snap.update(run=dev.identity(board["tasks"][0], self.data["orders"]["A"])["run"], attempts=[], as_of=0,
                    origin_ms=self.g.now - 1)
        self.live["grants"]["scope"].update(operation="scope.next", remaining="scope.next", workers=["claude"])
        self.save()
        self.assertEqual(self.free_worker("claude"), {})
        self.assertIn(dict(operation="observe.1", generation=1,
                           reason="dead: superseded by a newer order"), self.g.host.holds())
        self.assertEqual(self.release(held), "stopped")
        self.assertEqual(self.free_worker("claude"), {"claude": ("A", "scope")})
        self.live["grants"]["scope"]["workers"] = ["ag"]
        self.save()
        self.assertEqual(self.free_worker("claude"), {"claude": ("B", "scope")})
        self.live["grants"]["observe"].update(operation="observe.1", remaining="observe.1")
        self.save()
        for late in (lambda: self.g.ui["claude"].report("observe.1", 1, held["run"], "pass", "late"),
                     lambda: self.confirm_check(held),
                     lambda: self.g.source.receive("observe.1", 1, held["run"], "seen")):
            with self.assertRaises(ValueError):
                late()
        self.data["free"] = ["claude"]
        self.save()
        task = gui.task_for("B-scope", target=self.head)
        brief = replace(old, request="B", remaining="scope", scope=self.data["live"]["B"]["snapshot"]["run"])
        self.g.offer(task, "claude", brief)
        self.g.take("claude", task)
        self.assertEqual(dev.snapshot(self.g.host)["live"]["A"]["snapshot"]["attempts"], [])

    def test_replaced_order_releases_a_running_review(self):
        self.replaced_order("started")

    def test_replaced_order_releases_a_submitted_review(self):
        self.replaced_order("submitted")

    def test_replaced_order_releases_a_confirmed_review(self):
        self.replaced_order("confirmed")

    def test_malformed_returns_do_not_stop_another_request(self):
        """External receipts only. Its review compares the returns known at the start on every tick."""
        self.data["board"]["tasks"].clear()
        judge = self.add_task("A", self.repo.base)
        self.add_task("B", self.repo.base)
        self.move_order("B", self.clone("parallel"))
        self.g.host.use_development(self.path)
        self.g.offer(self.task, "ag", replace(judge, remaining="scope"))
        self.g.complete("ag", self.task, "done")
        cases.receipts(self.data, "scope", "spec", "red", "build", "test", "observe")
        self.save()
        task = gui.task_for("A-judge", "review", self.repo.base)
        self.g.offer(task, "claude", replace(judge, remaining="judge"), contributors=(("ag", "gemini"),))
        run = self.g.take("claude", task)
        live = self.data["live"]["A"]
        self.assertEqual(self.g.host.status("A-judge")["process_returns"], {"A-scope": None})
        for returns in (None, [], "bad", 5, True):
            live["returns"] = returns
            self.save()
            result = dev.choose(dev.snapshot(self.g.host), 11)
            self.assertIn("invalid live.returns", result["held"]["A"])
            self.assertEqual({j["operation"] for j in result["assigned"].values()}, {"B-scope"})
        live["returns"] = {}
        self.save()
        self.assertEqual(self.g.ui["claude"].report("A-judge", 1, run, "pass", "proof"), "submitted")

    def test_return_releases_the_submitted_test(self):
        self.first_build({"observe.1": "試行条件の不一致"})
        held = self.start_check("test", "ag")
        self.g.ui["ag"].report("test.1", 1, held["run"], "done", "seen")
        with self.assertRaisesRegex(ValueError, "unrelated stop"):
            self.release(held, "test.1")
        self.round_step("observe", "observe.1", decision="fail")
        self.live["grants"]["spec"].update(operation="spec.2", remaining="spec.2", previous="observe.1")
        self.save()
        self.assertEqual(self.free_worker("ag"), {})
        self.assertEqual(self.release(held, "test.1"), "stopped")
        self.assertEqual(self.free_worker("ag"), {"ag": ("A", "spec")})
        self.data["free"] = list(self.workers)
        self.round_step("spec", "spec.2", previous="observe.1")
        self.round_step("red", "red.2", previous="spec.2")
        self.round_step("build", "build.2", previous="red.2", content=b"next")
        self.finish(2, "test", "observe", "judge", "feedback")

    def test_dead_unsubmitted_test_leaves_nothing_to_resume(self):
        self.first_build({"observe.1": "試行条件の不一致"})
        held = self.start_check("test", "ag")
        self.round_step("observe", "observe.1", decision="fail")
        self.assertIn("test.1", [row["operation"] for row in self.g.host.holds()])
        self.assertEqual([self.release(held, "test.1"), self.release(held, "test.1")], ["stopped"] * 2)
        self.assertNotIn("test.1", [row["operation"] for row in (*self.g.source.active(), *self.g.host.holds())])
        self.assertNotIn("test.1", [m["operation"] for m in self.g.source.listen() if m["kind"] == "handoff"])
        self.assertIsNone(self.g.source.view("test.1", 1)["resume"])
        self.data["free"] = list(self.workers)
        self.round_step("spec", "spec.2", previous="observe.1")
        self.round_step("red", "red.2", previous="spec.2")
        self.round_step("build", "build.2", previous="red.2", content=b"next")
        self.finish(2, "test", "observe", "judge", "feedback")

    def test_replaced_test_is_repeated_on_the_same_version(self):
        """The new operation asks for the same work. A test that still counts keeps its remainder."""
        self.first_build({})
        held = self.start_check("test", "ag")
        self.live["grants"]["test"].update(operation="test.2", remaining="test.1", previous="test.1")
        self.data["free"] = list(self.workers)
        self.save()
        self.assertEqual(self.release(held, "test.1"), "stopped")
        task = gui.task_for("test.2", dev.stage("test"), self.head)
        with self.assertRaisesRegex(ValueError, "released operation has no remainder"):
            self.g.offer(task, "ag", replace(self.brief, remaining="test.1", previous="test.1"))
        self.live["grants"]["test"]["previous"] = None
        self.save()
        self.assertEqual(self.g.offer(task, "ag", replace(self.brief, remaining="test.1"))["state"], "reserved")
        held["run"] = self.g.take("ag", task)
        self.assertEqual(self.release(held, "test.2", remaining="rest"), "stopped")
        self.assertIn("test.2", [row["operation"] for row in self.g.host.holds()])

    def test_dead_unsubmitted_build_resumes_from_its_remainder(self):
        self.first_inputs({})
        self.round_step("build", "build.1", content=b"partial", stop="rest", replaced="build.2")
        self.assertIn("build.1", [row["operation"] for row in self.g.host.holds()])
        self.round_step("build", "build.2", previous="build.1", content=b"complete")
        self.finish(2, "test", "observe", "judge", "feedback")

    def test_unchanged_build_releases_only_the_review_before_the_return(self):
        held = self.returned_review("submitted")
        self.round_step("build", "build.2", previous="test.1")
        self.assertEqual(self.release(held), "stopped")
        self.finish(2, "test")
        held = self.start_check(n=2)
        for step in (lambda: self.g.ui["claude"].report("observe.2", 1, held["run"], "pass", "seen"),
                     lambda: self.confirm_check(held, "observe.2"),
                     lambda: self.g.source.receive("observe.2", 1, held["run"], "seen")):
            with self.assertRaisesRegex(ValueError, "unrelated stop"):
                self.release(held, "observe.2")
            step()
        self.data["free"] = list(self.workers)
        self.save()
        self.finish(2, "judge", "feedback")

    def review_before_a_return(self):
        """observe.2 starts after observe.1 is redone, while test.1 still runs. Then test.1 returns the build."""
        self.first_build({"observe.1": "原記録不足", "test.1": "実装差"})
        test = self.start_check("test", "ag")
        self.round_step("observe", "observe.1", decision="fail")
        held = self.start_check(n=2)
        self.g.ui["ag"].report("test.1", 1, test["run"], "done", "seen")
        self.g.host.confirm("test.1", 1, evidence="seen", decision="done", contributors=(),
                            actuals={replace(gui.WEEK, source="ag"): 1}, **test)
        self.g.source.receive("test.1", 1, test["run"], "seen")
        self.data["free"] = list(self.workers)
        self.save()
        return held

    def test_review_started_before_a_parallel_return_is_refused(self):
        held = self.review_before_a_return()
        for _ in range(2):  # Also after a new build of the same version.
            with self.assertRaisesRegex(ValueError, "superseded by a return.*record_stop"):
                self.g.ui["claude"].report("observe.2", 1, held["run"], "pass", "seen")
            if self.live["grants"]["build"]["operation"] != "build.2":
                self.round_step("build", "build.2", previous="test.1")
        self.assertEqual(self.release(held, "observe.2"), "stopped")
        self.finish(3, "test", "observe", "judge", "feedback")

    def test_cause_added_after_the_next_start_is_held(self):
        self.first_build({})
        self.round_step("test", "test.1")
        held = self.start_check()
        self.live["returns"]["test.1"] = "実装差"
        self.save()
        self.assertRegex(self.assigned()[1], "observe.1: return of test.1 changed after this start")
        del self.live["returns"]["test.1"]
        self.save()
        self.g.ui["claude"].report("observe.1", 1, held["run"], "pass", "seen")
        self.confirm_check(held)
        self.g.source.receive("observe.1", 1, held["run"], "seen")
        self.data["free"] = list(self.workers)
        self.save()
        self.finish(1, "judge", "feedback")

    def test_next_build_excludes_the_helpers_of_the_first(self):
        self.first_inputs({"test.1": "実装差"})
        child = ("child", "gpt")
        self.round_step("build", "build.1", content=b"first", helpers=(child,))
        self.round_step("test", "test.1", previous="build.1")
        self.live["grants"]["build"].update(operation="build.2", remaining="build.2", previous="test.1")
        self.save()
        task = gui.task_for("build.2", "implementation", self.head)
        review = gui.task_for("plan", "review", self.head)

        def offer(reviewer, *authors):
            plan = gui.ReviewPlan(review, (gui.candidate(reviewer, review),), {}, (("ag", "gemini"), *authors))
            return self.g.offer(task, "ag", replace(self.brief, remaining="build.2", previous="test.1"),
                                review_plan=plan)["state"]
        with self.assertRaisesRegex(ValueError, "incomplete handoff lineage"):
            offer("codex")
        self.assertNotEqual(offer("codex", child), "reserved")
        self.assertEqual(offer("claude", child), "reserved")

    def redo_after_resume(self, n, previous, cause):
        """build.n stops, its remainder is returned, then another build completes the request."""
        self.live["returns"][f"build.{n+1}"] = cause
        self.round_step("build", f"build.{n}", previous=previous, content=b"partial", stop="rest")
        checkpoint, grant = self.head, self.live["grants"]["build"]
        handoff = dict(operation=f"build.{n+1}", remaining="rest", previous=f"build.{n}")
        for changed in (dict(previous=previous), dict(remaining="other")):
            grant.update(handoff | changed)
            self.save()
            self.assertEqual(self.assigned(), ([], "missing build handoff"))
        self.round_step("build", f"build.{n+1}", previous=f"build.{n}", content=b"wrong")
        self.repo.git("reset", "-q", "--hard", checkpoint)
        self.head, previous = checkpoint, f"build.{n+1}"
        if cause == "仕様の不足":
            del self.live["grants"]["build"]  # The old handoff no longer decides whether to redo the spec.
            self.save()
            for step in ("spec", "red"):
                self.assertEqual(self.assigned()[0], [(step, checkpoint)])
                self.round_step(step, step + ".redo", previous=previous)
                previous = step + ".redo"
        last = f"build.{n+2}"
        grant.update(operation=last, remaining=last, previous=previous)
        self.live["grants"]["build"] = grant
        self.save()
        self.assertEqual(self.assigned(), ([("build", checkpoint)], None))
        self.round_step("build", last, previous=previous, content=b"complete")
        self.assertLessEqual({checkpoint, self.head}, set(self.g.host.status(last)["output_commits"]))
        self.finish("redo", "test", "observe", "judge", "feedback")

    def test_first_round_resumed_build_returns_to_spec(self):
        self.first_inputs({})
        self.redo_after_resume(1, "red.1", "仕様の不足")

    def test_second_round_resumed_build_returns_to_spec(self):
        self.redo_after_resume(2, self.failed_round(), "仕様の不足")

    def test_first_round_resumed_build_returns_to_build(self):
        self.first_inputs({})
        self.redo_after_resume(1, "red.1", "意図外の差分")

    def test_second_round_resumed_build_returns_to_build(self):
        self.redo_after_resume(2, self.failed_round(), "意図外の差分")

    def dump(self):
        with closing(sqlite3.connect(self.g.path)) as db:
            return [db.execute(f"SELECT * FROM {name}").fetchall() for name in ("gui_jobs", "gui_mail", "gui_subjects")]

    def send(self, offers, key, actor):
        """Send the scope of one request to this worker, before any other request."""
        self.data["free"] = [actor]
        for row in self.data["board"]["tasks"]:
            row["priority"] = int(row["id"] != key)
        self.save()
        offer = offers[key + "-scope"]
        self.g.offer(offer["task"], actor, offer["brief"])
        return offer["task"]

    def test_a_display_saves_no_observation(self):
        offers = self.queue([], "AB")
        task = self.send(offers, "A", "ag")
        run = self.g.take("ag", task)
        self.worker.report("A-scope", 1, run, "done", "proof")
        self.g.host.confirm("A-scope", 1, target=task.target, run=run, evidence="proof", decision="done",
                            observed=("ag", "gemini"), actuals={replace(gui.WEEK, source="ag"): 1})
        self.g.take("claude", self.send(offers, "B", "claude"))
        self.data["live"]["B"]["enabled"] = False
        self.save()
        root = Path(self.data["orders"]["B"]["root"])
        (root / "area/owned").write_bytes(b"unseen")
        self.repo.git("-C", str(root), "commit", "-qam", "unseen")
        before = self.dump()
        self.assertEqual(self.g.host.holds(), [
            dict(operation="B-scope", generation=1, reason="dead: request disabled")])
        self.assertEqual(self.dump(), before)
        self.assertEqual(self.g.source.receive("A-scope", 1, run, "proof"), "done")
        self.assertIn("discovered", self.g.host.status("B-scope"))  # A receipt does save the new commit.

    def test_a_confirmed_build_that_cannot_be_received_is_held(self):
        """The same preparation as for a receipt, but without saving what it observed."""
        self.first_inputs({})
        with patch.object(self.g.source, "receive") as receive:
            self.round_step("build", "build.1", content=b"first")
        args = receive.call_args.args
        before = self.dump()
        self.assertEqual(self.g.host.holds(), [])
        self.assertEqual(self.dump(), before)
        (self.repo.root / "area/owned").write_bytes(b"late")
        self.repo.commit()
        row, = self.g.host.holds()
        self.assertRegex(row["reason"], "^no-receiver: reconcile development assignment: HEAD changed")
        self.assertEqual(self.dump(), before)
        with self.assertRaises(ValueError) as caught:
            self.g.source.receive(*args)
        self.assertEqual(row["reason"], f"no-receiver: {caught.exception}")
        self.repo.git("reset", "-q", "--hard", self.head)
        self.assertEqual(self.g.host.holds(), [])
        stray = self.repo.root / "outside"
        stray.write_bytes(b"out of scope")
        self.same_refusal(args, "outside|scope")
        stray.unlink()
        self.live["reserved"] = dict(operation="build.1", generation=2, worker=self.g.host.status("build.1")["actor"])
        self.save()
        self.same_refusal(args, "mismatched reservation")
        self.live["reserved"]["generation"] = 1
        self.save()
        self.assertEqual(self.g.host.holds(), [])
        with patch("development.prepare", side_effect=subprocess.TimeoutExpired("git", 1)):
            row, = self.g.host.holds()
        self.assertRegex(row["reason"], "^no-receiver: .*timed out")

    def same_refusal(self, args, why=""):
        row, = self.g.host.holds()
        with self.assertRaisesRegex(ValueError, why) as caught:
            self.g.source.receive(*args)
        self.assertEqual(row, dict(operation=args[0], generation=args[1], reason=f"no-receiver: {caught.exception}"))

    def test_one_damaged_assignment_leaves_the_running_work_held_not_missing(self):
        offers = self.queue([], "ABC")
        runs = {}
        for key, actor in (("A", "ag"), ("B", "claude"), ("C", "ag")):
            self.data["free"] = [actor]
            for row in self.data["board"]["tasks"]:
                row["priority"] = int(row["id"] != key)
            self.save()
            offer = offers[key + "-scope"]
            self.g.offer(offer["task"], actor, offer["brief"])
            if key == "A":
                self.g.complete(actor, offer["task"], "done")
            else:
                runs[key] = self.g.take(actor, offer["task"])
        self.data["live"]["C"]["expires"] = self.g.now
        self.save()
        dead = dict(operation="C-scope", generation=1, reason="dead: request expired")
        self.assertEqual(self.g.host.holds(), [dead])

        def put(raw):
            with closing(sqlite3.connect(self.g.path)) as db, db:
                db.execute("DROP TRIGGER IF EXISTS gui_delegation_receipt")
                db.execute("UPDATE gui_jobs SET data=CAST(? AS TEXT) WHERE operation='A-scope'", (raw,))

        with closing(sqlite3.connect(self.g.path)) as db:
            good, = db.execute("SELECT data FROM gui_jobs WHERE operation='A-scope'").fetchone()
        for bad in (None, "", " ", 1, [], "bogus", {}):
            job = json.loads(good)
            job["phase"] = bad
            put(json.dumps(job))
            with self.subTest(phase=bad):
                held = {row["operation"]: row["reason"] for row in self.g.host.holds()}
                self.assertIn("A-scope generation 1: invalid phase", held["B-scope"])
        for bad in (None, "", " ", 1, [], {}, "missing"):
            job = json.loads(good)
            if bad == "missing":
                del job["brief"]["scope"]
            else:
                job["brief"]["scope"] = bad
            put(json.dumps(job))
            with self.subTest(scope=bad):
                self.assertEqual([row for row in self.g.host.holds() if row["operation"] != "A-scope"], [dead])
        for field in ("brief", "request", "phase", "wrong-type"):
            job = json.loads(good)
            if field == "wrong-type":
                job["brief"] = []
            elif field == "request":
                del job["brief"]["request"]
            else:
                del job[field]
            job["operation"] = "B-scope"
            put(json.dumps(job))
            with self.subTest(field=field):
                held = {row["operation"]: row["reason"] for row in self.g.host.holds()}
                for op in ("B-scope", "C-scope"):
                    self.assertIn("A-scope generation 1", held[op])
                    self.assertIn({"wrong-type": "brief", "request": "brief.request"}.get(field, field), held[op])
        put(good)
        self.assertEqual(self.g.host.holds(), [dead])
        for raw in ("{", b"\xff", json.dumps({k: v for k, v in json.loads(good).items() if k != "brief"})):
            with self.subTest(raw=raw[:9]):
                put(raw)
                damaged, *running = self.g.host.holds()
                self.assertEqual(damaged, dict(operation="A-scope", generation=1,
                                               reason="unreadable: reconcile the saved assignment"))
                self.assertEqual([row["operation"] for row in running], ["B-scope", "C-scope"])
                for row in running:
                    self.assertRegex(row["reason"], "^held: development work cannot be judged, .")
                with self.assertRaises((ValueError, sqlite3.OperationalError)):  # No decision goes on without it.
                    self.worker.report("C-scope", 1, runs["C"], "done", "proof")
        with closing(sqlite3.connect(self.g.path)) as db, db:
            db.execute("ALTER TABLE gui_origins RENAME TO gone")
        for raw in (good, "{"):
            put(raw)
            with self.assertRaisesRegex(sqlite3.OperationalError, "no such table"):
                self.g.host.holds()


load_tests = in_workers(globals())
