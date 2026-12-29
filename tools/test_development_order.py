"""Every short order of parallel checks, returns, stops and resumed builds against a causal model."""
from contextlib import closing
from dataclasses import replace
from itertools import product
import json
import os
from pathlib import Path
import pickle
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import development as dev
import test_development as cases
from test_workers import in_workers

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1] / "unharness"), *sys.path]):
    import test_gui_relay as gui

SHA = "a" * 40
# Independent expectations for the process plan.
MICRO = {"scope": (), "spec": ("scope",), "red": ("spec",), "build": ("red",), "test": ("build",),
         "observe": ("build",), "judge": ("test", "observe"), "feedback": ("judge",)}
PERMISSIONS = MICRO | {"design": ("spec",), "build": ("red", "design"), "recovery": ("build", "design"),
                       "judge": ("test", "observe", "recovery")}
RETURNS = {"test": {"build": "実装差", "red": "検査が欠陥を検出しない"},
           "observe": {"observe": "原記録不足", "spec": "試行条件の不一致"},
           "recovery": {"build": "復元時の誤動作", "design": "復旧設計に欠落"},
           "build": {"spec": "仕様の不足"}}
UPSTREAM = ("scope", "spec", "design", "red")
ORIGIN = 300
# Before the origin, unchanged, ahead. Add -3 to go back without passing the origin at every point.
CLOCK = tuple(map(int, os.environ.get("ORDER_CLOCK", "-60 0 2").split()))
VALUES = {"missing": None, "none": None, "list": [], "text": "bad", "number": 5, "fraction": 1.5, "flag": True,
          "dict": {}, "list_of_none": [None], "dict_of_none": {"bad": None}}
# Which of them each item may have, from the connection steps. Items that are not listed need text.
RIGHT = {"enabled": "flag", "returns": "missing dict dict_of_none", "returns[]": "missing none text",
         "grants": "dict dict_of_none", "grants[]": "missing none dict",
         "snapshot": "", "live": "", "build_output": "missing dict", "reserved": "missing",
         "attempts": "list", "attempts[]": "missing", "covered": "list", "covered[]": "missing text",
         "workers": "list", "workers[]": "missing text", "proposed": "missing list", "proposed[]": "missing text",
         "holds": "missing dict", "holds[]": "missing text", "inquiries": "missing dict", "suggestions": "missing dict",
         "remaining": "missing none text", "previous": "missing none text", "delivered_version": "missing none text",
         "received_version": "missing none text", "delivered": "missing none number", "received": "missing none number",
         "origin_ms": "missing number",
         **dict.fromkeys(("expires", "as_of", "start", "generation"), "number")}


CONNECT, COMPILE, PLANS = sqlite3.connect, dev.compile_plan, {}
READ, READ_BYTES, POLICY = dev.read, Path.read_bytes, dev.ROOT / "HARNESS-POLICY.md"
POLICY_BYTES = POLICY.read_bytes()


class Held(sqlite3.Connection):
    """One open ledger in memory stands for every connection to its path: the same SQL, without the disk."""
    def close(self):
        if self.in_transaction:
            self.rollback()
        self.row_factory = None

    def release(self):
        super().close()


def compiled(config):
    """A plan depends only on its configuration and the catalog file, so build it once and hand out copies."""
    key = repr(config)
    if key not in PLANS:
        PLANS[key] = pickle.dumps(COMPILE(config))
    return pickle.loads(PLANS[key])


def read_bytes(path):
    """No order edits the policy, so each identity need not open it again."""
    return POLICY_BYTES if path == POLICY else READ_BYTES(path)


class Model:
    """Count events, not seconds. A return discards whatever began before it and needs the returned step."""
    def __init__(self, needs):
        self.needs, self.at, self.ops, self.rest = needs, 0, {}, None

    def inputs(self, step):
        return {step}.union(*map(self.inputs, self.needs[step]))

    def counts(self, op):
        return not any(r["back"] in self.inputs(op["step"]) and op["began"] < r["ended"]
                       for r in self.ops.values() if r.get("back"))

    def done(self, step):
        return any(o["step"] == step and o["state"] == "received" and not o["back"] and self.counts(o)
                   for o in self.ops.values())

    def states(self):
        return {s: "done" if self.done(s) else "ready" if all(map(self.done, needs)) else "blocked"
                for s, needs in self.needs.items()}

    def open(self):
        return [name for name, o in self.ops.items() if o["state"] == "open"]


class Orders(unittest.TestCase):
    """The ledger and the process are real. Git is fixed, since no order here changes a file."""
    def connect(self, path, **kw):
        if Path(path).name != "ledger":
            return CONNECT(path, **kw)
        db = self.ledgers.get(str(path))
        if db is None:
            db = self.ledgers[str(path)] = CONNECT(":memory:", factory=Held)
            self.addCleanup(db.release)
        elif db.in_transaction:
            raise sqlite3.OperationalError("database is locked")  # As a second connection would be refused.
        db.isolation_level = kw.get("isolation_level", "")
        return db

    def read(self, path):
        """The control file holds what save() last wrote, so parse that with the real reader."""
        if path != self.path:
            return READ(path)
        return READ(SimpleNamespace(read_text=lambda **kw: self.written))

    def prepare(self, needs, risks, *, seconds, origin=0, built=True):
        workers = ["w%d" % i for i in range(6)]
        fixed = dict(inspect_worktree=lambda *a, **kw: ((), ()), check_roots=lambda *a: [], discover=lambda job: [],
                     commits=lambda *a, **kw: set(),
                     contributors=lambda data, *a: {tuple(w) for _, writers in data["_origins"] for w in writers},
                     check_clone=lambda data, key, start=False: dict(repository=key, clone_root=".", baseline=[])
                     if start else key)
        if seconds:  # One second per event instead of all events in one second.
            real = dev.elapsed
            fixed["elapsed"] = lambda job, stamp, origin: real(
                dict(job, **{k: job[k] * 1000 for k in ("started", "submitted", "received") if k in job}),
                stamp, origin * 1000)
        self.ledgers, self.written = {}, None
        changes = [patch.object(dev, name, value) for name, value in fixed.items()]
        changes += [patch.object(dev, "compile_plan", compiled), patch.object(sqlite3, "connect", self.connect)]
        changes += [patch.object(dev, "read", self.read), patch.object(Path, "read_bytes", read_bytes)]
        changes.append(patch.dict(gui.ACTORS, {w: ("gemini", "family-" + w) for w in workers}))
        for change in changes:
            change.start()
            self.addCleanup(change.stop)
        self.g = gui.Relay()
        self.addCleanup(self.g.doCleanups)
        self.g.setUp()
        self.path = self.g.path.with_name("supervisor.json").resolve()
        self.data = cases.batch("A", ".", SHA)
        order, task = self.data["orders"]["A"], self.data["board"]["tasks"][0]
        order["config"]["risks"] = risks
        self.data["board"]["workers"] = task["owners"] = workers
        self.live, plan = self.data["live"]["A"], dev.identity(task, order)
        self.assertEqual(set(plan["steps"]), set(needs))
        self.live["snapshot"].update(plan=plan["plan"], run=plan["run"], covered=plan["steps"],
                                     origin_ms=origin, as_of=0)
        self.g.now, self.shifts = max(self.g.now, origin), []
        self.live["grants"] = {s: dict(operation="none-" + s, workers=["w0"], question="q1") for s in needs}
        self.live["returns"] = {}
        self.save()
        self.g.host.use_development(self.path)
        self.model, self.visited = Model(needs), 0
        if not built:
            return
        self.play(("redo", "scope"))
        self.start("build")
        self.finish("build.1")

    def save(self):
        text = json.dumps(self.data)
        if text != self.written:  # Only this file's owner writes it.
            self.path.write_text(text, encoding="utf-8")
            self.written = text

    def aim(self, name):
        op = self.model.ops[name]
        for grant in self.live["grants"].values():
            grant["workers"] = ["nobody"]  # Offer one step at a time, the matcher has its own tests.
        self.live["grants"][op["step"]].update(operation=name, workers=[op["actor"]], remaining=op["remaining"],
                                              previous=op["previous"])
        self.data["free"] = [op["actor"]]
        self.save()

    def tick(self):
        self.g.now += self.shifts.pop(0) if self.shifts else 1
        self.model.at += 1
        return self.model.at

    def launch(self, actor, task):
        """The clock may move between the offer and the start. A refused start must work once it is back."""
        if not self.shifts:
            return self.g.take(actor, task)
        worker, issued = self.g.ui[actor], self.g.now
        notice, = [n for n in worker.listen() if n["operation"] == task.operation and n["kind"] == "request"]
        worker.ack(notice["seq"])
        self.g.now += self.shifts.pop(0)
        args, ready = (task.operation, 1, task.target, "q1"), max(issued, ORIGIN)
        if self.g.now < ready:
            with self.assertRaisesRegex(ValueError, "not ready" if self.g.now < issued else "origin_ms"):
                worker.start(*args)
            self.assertNotIn("started", self.g.host.status(task.operation))
            self.g.now = ready
        return worker.start(*args)["run"]

    def start(self, step, ahead=None):
        model, busy = self.model, {self.model.ops[n]["actor"] for n in self.model.open()}
        name = "%s.%d" % (step, 1 + sum(o["step"] == step for o in model.ops.values()))
        previous, remaining = model.rest if step == "build" and model.rest else (None, name)
        actor = min(set(self.data["board"]["workers"]) - busy)
        op = dict(step=step, began=self.tick(), state="open", actor=actor, previous=previous, remaining=remaining,
                  passed=0)
        model.ops[name] = op
        self.aim(name)
        task, extra = gui.task_for(name, dev.stage(step), SHA), {}
        if step in dev.INDEPENDENT:
            extra["contributors"] = (("author", "author"),)
        if step == "build":
            review = gui.task_for("plan-" + name, "review", SHA)
            writers = tuple((w, "family-" + w) for w in self.data["board"]["workers"])
            extra["review_plan"] = gui.ReviewPlan(review, (gui.candidate("claude", review),), {}, writers)
        brief = replace(gui.BRIEF, request="A", reference="issue-1", remaining=remaining, previous=previous,
                        scope=self.live["snapshot"]["run"])
        self.assertEqual(self.g.offer(task, actor, brief, **extra)["state"], "reserved")
        op["issued"] = self.g.now
        if ahead == "offered":
            return
        op["run"] = self.launch(actor, task)
        # Vary how far an unfinished check has got before another one returns.
        if ahead is None:
            ahead = len(model.ops) % 3 if step != "build" else 0
        for _ in range(ahead):
            self.advance(name)

    def settle(self, op, act):
        """Usage is never settled before it was booked. The same call must work once the clock is back."""
        if self.g.now < op["issued"]:
            with self.assertRaisesRegex(ValueError, "inconsistent settlement"):
                act()
            self.g.now = op["issued"]
        act()

    def advance(self, name):
        op = self.model.ops[name]
        kind = "pass" if op["step"] in dev.INDEPENDENT else "done"
        if op["passed"] == 0:
            self.g.ui[op["actor"]].report(name, 1, op["run"], kind, "proof")
        elif op["passed"] == 1:
            self.settle(op, lambda: self.g.host.confirm(
                name, 1, target=SHA, run=op["run"], evidence="proof", decision=kind, blind=True,
                actuals={replace(gui.WEEK, source=op["actor"]): 1}, contributors=(("author", "author"),),
                observed=(op["actor"], "family-" + op["actor"])))
        else:
            self.g.source.receive(name, 1, op["run"], "proof")
        op["passed"] += 1

    def finish(self, name, back=None):
        op = self.model.ops[name]
        if back:
            self.live["returns"][name] = RETURNS[op["step"]][back]
        self.aim(name)
        ended = self.tick()
        while op["passed"] < 3:
            self.advance(name)
        op.update(state="received", ended=ended, back=back)
        if op["step"] == "build":
            self.model.rest = None

    def stop(self, name):
        op = self.model.ops[name]
        self.tick()
        self.g.now = max(self.g.now, op["issued"])  # A stop settles usage too, see settle().
        self.g.host.record_stop(name, 1, target=SHA, run=op["run"], observed=(op["actor"], "family-" + op["actor"]),
            reason="stopped", evidence="ended", checkpoint=SHA, remaining="rest-" + name, contributors=(),
            actuals={replace(gui.WEEK, source=op["actor"]): 1}, terminated=True, children_terminated=True,
            edits_saved=True)
        op["state"] = "stopped"
        if op["step"] == "build":
            self.model.rest = name, "rest-" + name

    def keep(self):
        with closing(sqlite3.connect(self.g.path)) as db:
            return db.serialize(), json.dumps(self.data), json.dumps(vars(self.model)), self.g.now

    def restore(self, kept):
        saved, data, model, self.g.now = kept
        with closing(sqlite3.connect(self.g.path)) as db, closing(sqlite3.connect(":memory:")) as old:
            old.deserialize(saved)
            old.backup(db)
        self.data = json.loads(data)
        self.live = self.data["live"].get("A")
        vars(self.model).update(json.loads(model))
        self.save()

    def check(self):
        """Compare the whole process, then use or close every unfinished check. Exactly one must work."""
        self.visited += 1
        model = self.model
        if model.rest and not any(model.ops[n]["step"] == "build" for n in model.open()):
            self.live["grants"]["build"].update(operation="next", previous=model.rest[0], remaining=model.rest[1])
            self.save()
        data = dev.snapshot(self.g.reopen())
        result, _ = dev.inspect(data["board"]["tasks"][0], data["orders"]["A"], data["live"]["A"], self.g.now)
        names = {"received": "done", "unstarted": "ready", "rework": "ready", "dependency": "blocked"}
        self.assertEqual({s: names.get(r["state"], r["state"]) for s, r in result["steps"].items()}, model.states())
        kept = self.keep()
        for name in model.open():
            op = model.ops[name]
            usable = model.counts(op)
            if op["step"] == "build":
                self.assertTrue(usable)
                self.aim(name)
                for _ in range(2):  # A submitted or confirmed build is received, never stopped.
                    self.advance(name)
                    with self.assertRaisesRegex(ValueError, "unrelated stop"):
                        self.stop(name)
                self.restore(kept)
                continue
            if usable:
                if op["step"] in dev.INDEPENDENT or op["passed"]:
                    with self.assertRaisesRegex(ValueError, "unrelated stop"):
                        self.stop(name)
                    self.restore(kept)
                self.finish(name)
            else:
                self.aim(name)
                with self.assertRaises(ValueError, msg=name + " used after a return"):
                    self.advance(name)
                self.restore(kept)
                self.stop(name)
            self.restore(kept)

    def moves(self, parallel):
        """One event each. The steps above a build are redone at once, no other check can start meanwhile."""
        model, states = self.model, self.model.states()
        running = {model.ops[n]["step"] for n in model.open() if model.counts(model.ops[n])}
        for step in (*parallel, "build"):
            if states[step] == "ready" and step not in running:
                yield "start", step
        if any(states.get(s) == "ready" for s in UPSTREAM):
            yield "redo", None
        for name in model.open():
            op = model.ops[name]
            if not model.counts(op):
                yield "stop", name
                continue
            yield "finish", name
            if op["step"] == "build":
                yield "stop", name
                if op["previous"]:
                    yield "finish", name, "spec"
            else:
                for back in RETURNS[op["step"]]:
                    yield "finish", name, back

    def play(self, move):
        kind, *args = move
        if kind != "redo":
            return getattr(self, kind)(*args)
        while step := next((s for s in UPSTREAM if self.model.states().get(s) == "ready"), None):
            self.start(step)
            self.finish(next(reversed(self.model.ops)))

    def walk(self, parallel, depth, trail=()):
        try:
            self.check()
        except Exception as exc:
            raise AssertionError(f"{trail}: {exc!r}") from exc
        if not depth:
            return
        kept = self.keep()
        for move in list(self.moves(parallel)):
            try:
                self.play(move)
            except Exception as exc:
                raise AssertionError(f"{trail} then {move}: {exc!r}") from exc
            self.walk(parallel, depth - 1, (*trail, move))
            self.restore(kept)

    def every_order(self, needs, risks, parallel, depth, *, seconds=False):
        self.prepare(needs, risks, seconds=seconds)
        self.walk(parallel, int(os.environ.get("ORDER_DEPTH", depth)))
        return self.visited

    def replay(self, *moves):
        for move in moves:
            self.play(move)
            self.check()

    def at(self, act, *args):
        """One point in the run: how many times it reads the clock, and what it does after each movement."""
        def play(*shifts):
            self.shifts = list(shifts)
            act(*args)
        return play

    def begin(self, step, offer=False):
        """The offer time is only compared with the clock, so most runs move just the start."""
        play = self.at(self.start, step, 0)
        return (2, play) if offer else (1, lambda shift: play(0, shift))

    def hand_in(self, name):
        return 1, self.at(lambda: (self.tick(), self.aim(name), self.advance(name)))

    def take_in(self, name, back=None):
        def receive():
            self.aim(name)
            self.advance(name)
            self.finish(name, back)
        return 1, self.at(receive)

    def every_clock(self, points, trail=()):
        if not points:
            return
        (count, play), kept = points[0], self.keep()
        for shifts in product(CLOCK, repeat=count):
            try:
                play(*shifts)
                self.assertFalse(self.shifts)
                self.check()
            except Exception as exc:
                raise AssertionError(f"{trail} then {shifts}: {exc!r}") from exc
            self.every_clock(points[1:], (*trail, shifts))
            self.restore(kept)

    def test_clock_moves_within_one_operation(self):
        """Offer, start, submission and receipt of one check, then the start of the step after it."""
        self.prepare(MICRO, [], seconds=True, origin=ORIGIN)
        self.replay(("start", "observe"), ("finish", "observe.1"))
        self.every_clock([self.begin("test", offer=True), self.hand_in("test.1"), self.take_in("test.1"), self.begin("judge")])

    def test_clock_moves_around_a_return(self):
        """observe.1 began before the return, so no clock may bring it back. The next build must still work."""
        self.prepare(MICRO, [], seconds=True, origin=ORIGIN)
        self.start("test", 0)
        self.start("observe", 2)
        self.every_clock([self.hand_in("test.1"), self.take_in("test.1", "build"), self.begin("build"),
                          self.hand_in("build.2"), self.take_in("build.2")])

    def test_recorded_times_follow_the_order_of_events(self):
        for stamps, seconds in (((12, 11, 12), (2, 2, 2)), ((11, 12, 11), (1, 2, 2)), ((15, 12, 13), (5, 5, 5)),
                                ((10, 15, 12), (0, 5, 5)), ((10, 11, 13), (0, 1, 3))):
            job = {k: 1000 * at for k, at in zip(("started", "submitted", "received"), stamps)}
            self.assertEqual(tuple(dev.elapsed(job, k, 10000) for k in job), seconds)

    def test_changed_origin_is_held_until_restored(self):
        self.prepare(MICRO, [], seconds=True, origin=ORIGIN)
        for origin in (ORIGIN + 50, ORIGIN - 1):
            self.live["snapshot"]["origin_ms"] = origin
            self.save()
            self.assertIn("invalid run clock", dev.snapshot(self.g.host)["live"]["A"]["invalid_reason"])
        self.live["snapshot"]["origin_ms"] = ORIGIN
        self.save()
        self.replay(("start", "test"))

    def jobs(self):
        """All records, except the commits found on each look at the clone of a held run."""
        with closing(sqlite3.connect(self.g.path)) as db:
            rows = db.execute("SELECT data FROM gui_jobs ORDER BY rowid").fetchall()
        return [{k: v for k, v in json.loads(raw).items() if k not in ("discovered", "discovered_authors")}
                for raw, in rows]

    def alter(self, change):
        snap, order = self.live["snapshot"], self.data["orders"]["A"]
        if change == "removed":
            del snap["origin_ms"]
        elif change == "other plan":
            snap["plan"] = "0" * 64
        elif change == "other run":
            snap["run"] = "process:" + "0" * 64
        elif change in ("new order", "new order and origin"):
            order["run"] += "-next"
            snap["run"] = dev.identity(self.data["board"]["tasks"][0], order)["run"]
            snap["origin_ms"] -= change == "new order and origin"
        elif change == "new head":
            order["head"] = "b" * 40
        else:
            snap["origin_ms"] = change
        self.save()

    def reach(self, step, state):
        """False where the state does not exist for the step."""
        name = step + ".1"
        if state == "stopped" and step in ("test", "observe"):
            # A check is closed only after another one was returned.
            other = "observe" if step == "test" else "test"
            self.start(step, 0)
            self.start(other, 0)
            self.finish(other + ".1", {"test": "red", "observe": "spec"}[other])
        elif state == "stopped" and step in dev.INDEPENDENT:
            return False
        else:
            self.start(step, {"submitted": 1, "confirmed": 2}.get(state, 0))
        if state == "received":
            self.finish(name)
        elif state == "stopped":
            self.stop(name)
        elif state == "disabled":
            self.live["enabled"] = False
            self.save()
        return True

    def test_settings_fixed_by_a_start_cannot_change(self):
        """Each step in each state, then each change. Nothing is written until the setting is restored."""
        self.prepare(MICRO, [], seconds=False, origin=ORIGIN, built=False)
        clocks = (ORIGIN + 1, ORIGIN - 1, 0, 10 ** 9, -1, "bad", str(ORIGIN), float(ORIGIN), True, False, None,
                  "removed")
        others = ("other plan", "other run", "new order", "new order and origin", "new head")
        cells = 0
        for step in MICRO:
            before = self.keep()
            for state in ("started", "submitted", "confirmed", "received", "stopped", "disabled"):
                if self.reach(step, state):
                    kept, jobs = self.keep(), self.jobs()
                    for change in (*clocks, *others):
                        with self.subTest(step=step, state=state, change=change):
                            cells += 1
                            self.alter(change)
                            data = dev.snapshot(self.g.reopen())
                            reason = data["live"]["A"].get("invalid_reason", "")
                            self.assertEqual(f"invalid run clock, restore origin_ms {ORIGIN}" in reason,
                                             change in clocks, reason)
                            chosen = dev.choose(data, self.g.now)
                            if change not in ("new order", "new order and origin"):  # A new order starts afresh.
                                self.assertFalse(chosen["assigned"])
                                self.assertIn("A", chosen["held"])
                            if state in ("started", "submitted", "confirmed", "disabled"):
                                with self.assertRaises(ValueError):
                                    self.advance(step + ".1")
                            self.assertEqual(self.jobs(), jobs)
                        self.restore(kept)
                    if state == "disabled":
                        self.live["enabled"] = True
                        self.save()
                    self.check()
                self.restore(before)
            # Both checks are tried right after the build.
            for done in {"test": (), "observe": ("test", "observe")}.get(step, (step,)):
                self.start(done, 0)
                self.finish(done + ".1")
        self.assertEqual(cells, (len(MICRO) * 6 - 1) * len((*clocks, *others)))  # A judge is never stopped alone.

    def add_neighbour(self):
        """An unrelated request that any free worker may take."""
        workers = self.data["board"]["workers"]
        task, order, live = cases.case("B", ".", SHA)
        task.update(owners=workers, priority=1)
        live["snapshot"]["run"] = dev.identity(task, order)["run"]
        for grant in live["grants"].values():
            grant["workers"] = workers
        self.data["board"]["tasks"].append(task)
        self.data["orders"]["B"], self.data["live"]["B"] = order, live
        self.save()

    def assigned(self, actor):
        self.data["free"] = [actor]
        self.save()
        assigned = dev.choose(dev.snapshot(self.g.reopen()), self.g.now)["assigned"]
        return assigned[actor]["operation"] if assigned else None

    def reasons(self):
        return {row["operation"]: row["reason"] for row in self.g.reopen().holds()}

    def switch(self, change):
        """Follow the connection steps for a new version of the order."""
        task, order, snap = self.data["board"]["tasks"][0], self.data["orders"]["A"], self.live["snapshot"]
        if change == "next plan":
            order["config"]["risks"] = ["permissions"]
        elif change == "next head":
            order["head"] = "b" * 40
        elif change == "next task":
            task["title"] += "-next"
        elif change == "next owners":
            task["owners"] = task["owners"][:-1]
        else:
            order["run"] += "-next"
            snap["origin_ms"] -= change == "next run and origin"
        plan = dev.identity(task, order)
        snap.update(plan=plan["plan"], run=plan["run"], covered=plan["steps"], attempts=[], as_of=0)

    def disturb(self, change, step):
        """Change the request without following the connection steps."""
        task, grants = self.data["board"]["tasks"][0], self.live["grants"]
        if change == "owners order":
            task["owners"].reverse()
        elif change == "title":
            task["title"] += "-next"
        elif change == "order run":
            self.data["orders"]["A"]["run"] += "-next"
        elif change == "other worker":
            grants[step]["workers"] = ["nobody"]
        elif change == "other operation":
            grants[step]["operation"] = "replacement"
        elif change == "no grant":
            del grants[step]
        elif change in ("no live", "no order", "no task", "removed request"):
            if change in ("no live", "removed request"):
                del self.data["live"]["A"]
            if change in ("no order", "removed request"):
                del self.data["orders"]["A"]
            if change in ("no task", "removed request"):
                del self.data["board"]["tasks"][0]
        elif change == "wrong row":
            task["priority"] = "0"
        elif change == "declared":
            actor = self.model.ops[step + ".1"]["actor"]
            self.g.host.declare_origin(SHA, "found-later", ((actor, "family-" + actor),))
        else:
            self.alter(ORIGIN - 1 if change == "origin" else change)

    def remove(self):
        self.data["board"]["tasks"] = [t for t in self.data["board"]["tasks"] if t["id"] != "A"]
        for name in ("orders", "live"):
            self.data[name].pop("A", None)

    def block(self):
        """Leave the unrelated request as the only choice. Its grant ends at 500."""
        for grant in self.data["live"].get("A", {}).get("grants", {}).values():
            grant["workers"] = ["nobody"]
        self.g.now = min(self.g.now, 499)

    def test_every_held_worker_has_one_way_out(self):
        """Each step in each state, then each change of the request, with an unrelated request waiting.

        offered  expire after its deadline, whatever the request says
        usable   goes on, and is not released
        held     neither, until the request is put right
        dead     released, never credited, and leaves nothing to resume
        Whatever the state, a new version or the removal of the request releases started work.
        Started work can also be stopped at any time, since a partial result is saved.
        """
        self.prepare(MICRO, [], seconds=False, origin=ORIGIN, built=False)
        self.add_neighbour()
        switches = ("next run", "next run and origin", "next plan", "next head", "next task", "next owners")
        dead = (*switches, "other run", "other operation", "no grant", "removed request")
        partial_input = ("no live", "no order", "no task")
        first = ("origin", "wrong row", *partial_input)  # Held before the permission is looked at.
        held = ("other plan", "new head", "title", "order run", "other worker", *first)
        changes = [(c, "enabled") for c in (None, "owners order", "declared", *dead, *held)]
        changes += product((None, "next run", "other run", "declared", *first), ("disabled", "expired"))
        cells = 0
        for step in MICRO:
            before, name = self.keep(), step + ".1"
            for state in ("offered", "started", "submitted", "confirmed"):
                self.start(step, {"started": 0, "submitted": 1, "confirmed": 2}.get(state, state))
                op, kept, jobs = self.model.ops[name], self.keep(), self.jobs()
                actor, partial = op["actor"], state == "started" and step not in dev.INDEPENDENT
                for change, access in changes:
                    with self.subTest(step=step, state=state, change=change, access=access):
                        cells += 1
                        expected = ("held" if change in first else "dead" if access != "enabled" or change in dead else
                                    "dead" if change == "declared" and step in dev.INDEPENDENT else
                                    "held" if change in held else "usable")
                        if access == "disabled":
                            self.live["enabled"] = False
                        elif access == "expired":
                            self.live["expires"] = self.g.now
                        if change in switches:
                            self.switch(change)
                        elif change:
                            self.disturb(change, step)
                        self.save()
                        self.assertIn(self.assigned(actor), (None, name))  # Nothing else.
                        reason = self.reasons().get(name, "usable")
                        self.assertEqual(reason.split(":")[0], "usable" if state == "offered" else expected)
                        if state != "offered" and expected != "dead":
                            bent = self.keep()
                            for way in ("next run", "removed request")[change in partial_input:]:
                                self.switch(way) if way == "next run" else self.remove()
                                self.save()
                                self.stop(name)
                                self.block()
                                self.assertEqual(self.assigned(actor), "B-scope", way)
                                self.restore(bent)
                        if state == "offered":
                            job = self.g.host.status(name)
                            with self.assertRaises(ValueError):
                                self.g.host.expire(name, 1, unused_proof="unused")
                            self.g.now = job["expires"]
                            self.assertEqual(self.g.host.expire(name, 1, unused_proof="unused"), "expired")
                        else:
                            if expected == "usable":
                                self.advance(name)
                                self.assertNotEqual(self.jobs(), jobs)
                                self.restore(kept)
                                continue
                            with self.assertRaisesRegex(ValueError, "record_stop" if expected == "dead" else "restore"):
                                self.advance(name)
                            if expected == "held" and not partial:
                                with self.assertRaisesRegex(ValueError, "unrelated stop, held: .*restore"):
                                    self.stop(name)
                                self.assertEqual(self.jobs(), jobs)
                                self.data = json.loads(kept[1])
                                self.live = self.data["live"]["A"]
                                self.save()
                                self.advance(name)  # Same host, same operation.
                                self.restore(kept)
                                continue
                            self.stop(name)
                            self.assertEqual(self.g.host.status(name)["phase"], "stopped")
                        self.block()
                        self.assertEqual(self.assigned(actor), "B-scope")
                        if change in switches and access == "enabled" and actor != "w5":
                            self.live["grants"]["scope"].update(operation="scope.next", workers=[actor])
                            self.assertEqual(self.assigned(actor), "scope.next")
                        if state != "offered":
                            closed = self.jobs()
                            for passed in range(3):
                                op["passed"] = passed
                                with self.assertRaises(ValueError):
                                    self.advance(name)
                            self.assertEqual(self.jobs(), closed)
                            ids = [a["id"] for r in dev.snapshot(self.g.host)["live"].values()
                                   for a in r.get("snapshot", {}).get("attempts", ())]
                            self.assertNotIn(name, ids)
                            shown = [row["operation"] for row in self.g.source.active()]
                            left = partial and (step != "test" or expected == "held")  # A dead check is repeated.
                            self.assertEqual((name in shown, name in self.reasons()), (left, left))
                    self.restore(kept)
                if state != "offered":  # A refused release has not spoiled the result.
                    self.finish(name)
                    self.assertEqual(self.g.host.status(name)["phase"], "received")
                self.restore(before)
            for done in {"test": (), "observe": ("test", "observe")}.get(step, (step,)):
                self.start(done, 0)
                self.finish(done + ".1")
        self.assertEqual(cells, len(MICRO) * 4 * len(changes))

    def test_order_of_the_candidates_keeps_the_version(self):
        self.prepare(MICRO, [], seconds=False)
        task, order = self.data["board"]["tasks"][0], self.data["orders"]["A"]
        run = dev.identity(task, order)["run"]
        for change, same in ((dict(owners=task["owners"][::-1]), True), (dict(owners=task["owners"][1:]), False),
                             (dict(title="next"), False), (dict(priority=9, state="reserved"), True)):
            self.assertEqual(dev.identity(task | change, order)["run"] == run, same, change)

    def places(self, item, path=()):
        """Every item of a request, down to the last value."""
        yield path
        for key, value in item.items() if isinstance(item, dict) else enumerate(item):
            if isinstance(value, (dict, list)):
                yield from self.places(value, (*path, key))
            else:
                yield (*path, key)

    def every_type(self, only=()):
        """Each item with each wrong type. Only that request is held, and it goes on once put right."""
        kept, jobs, running, cells = self.keep(), self.jobs(), self.model.open(), 0
        for path in [p for p in self.places(self.live) if not only or p[:1] == only]:
            names = [p for p in path if isinstance(p, str)] or ["live"]
            name = "[]".join((names[-1], "")) if path and isinstance(path[-1], int) else names[-1]
            if len(path) == 2 and path[0] in ("grants", "returns") or path[:-1] == ("snapshot", "holds"):
                name = names[-2] + "[]"
            right = RIGHT.get(name, "text").split()
            for kind, value in VALUES.items():
                with self.subTest(path=path, kind=kind):
                    cells += 1
                    holder, key = self.data["live"], "A"
                    for part in path:
                        holder, key = holder[key], part
                    if kind == "missing":
                        del holder[key]
                    else:
                        holder[key] = value
                    self.data["free"] = ["w5"]
                    self.save()
                    host = self.g.reopen()
                    chosen = dev.choose(dev.snapshot(host), self.g.now)
                    self.assertIn("w5", chosen["assigned"])
                    host.holds()
                    if kind not in right:
                        self.assertEqual(chosen["assigned"]["w5"]["operation"], "B-scope")
                        self.assertRegex(chosen["held"]["A"], "invalid |missing live|return")
                        for op in running:
                            review = self.model.ops[op]["step"] in dev.INDEPENDENT
                            for act in (self.advance, self.stop) if review else (self.advance,):
                                with self.assertRaises(ValueError):
                                    act(op)
                            self.assertEqual(self.jobs(), jobs)
                            if not review:
                                self.stop(op)  # Partial work can always be saved.
                self.restore(kept)
        for op in running:
            self.finish(op)
            self.assertEqual(self.g.host.status(op)["phase"], "received")
        return cells

    def fill(self):
        """Give every optional item a value, so that each one is reached."""
        self.live["snapshot"].update(holds={"feedback": "wait"}, inquiries={}, suggestions={}, proposed=["judge"])
        self.live["returns"] = {"none-yet": "実装差"}
        self.live["build_output"] = dict(operation="build.9", head=SHA)
        self.save()

    def test_wrong_types_hold_only_their_request(self):
        self.prepare(MICRO, [], seconds=False, origin=ORIGIN, built=False)
        self.add_neighbour()
        self.play(("start", "scope", 0))
        self.finish("scope.1")
        self.live["returns"] = {}
        self.start("spec", 0)
        self.fill()
        self.live["returns"]["scope.1"] = None
        self.save()
        self.assertGreater(self.every_type(), 500)

    def test_wrong_types_without_an_origin_hold_only_their_request(self):
        """The receipts were recorded outside the ledger and a review is running."""
        self.prepare(MICRO, [], seconds=False, built=False)
        self.add_neighbour()
        del self.live["snapshot"]["origin_ms"]
        cases.receipts(self.data, "scope", "spec", "red", "build", "test")
        self.live["snapshot"]["as_of"] = 30
        for step in ("scope", "spec", "red", "build", "test"):
            self.model.ops[step] = dict(step=step, state="received", back=None, began=0, ended=0, actor="w0")
        self.start("observe", 0)
        self.fill()
        self.assertGreater(self.every_type(), 700)

    def test_wrong_origin_before_the_first_start_is_held(self):
        self.prepare(MICRO, [], seconds=False, origin=ORIGIN, built=False)
        self.add_neighbour()
        self.live["grants"]["scope"]["workers"] = ["w5"]
        self.save()
        self.every_type(("snapshot",))
        self.assertEqual(self.assigned("w5"), "none-scope")

    def test_wrong_reservation_is_held(self):
        self.prepare(MICRO, [], seconds=False, origin=ORIGIN, built=False)
        self.add_neighbour()
        self.live["reserved"] = dict(operation="none-scope", worker="w0", generation=1)
        self.save()
        self.every_type(("reserved",))

    def test_unknown_step_in_the_ledger_is_held(self):
        self.prepare(MICRO, [], seconds=False, origin=ORIGIN, built=False)
        self.start("scope", 1)
        kept = self.keep()
        with closing(sqlite3.connect(self.g.path)) as db, db:
            db.execute("UPDATE gui_jobs SET data=json_set(data,'$.process_step','gone')")
        self.assertRegex(self.reasons()["scope.1"], "^held: .*unknown step gone")
        for act in (self.advance, self.stop):
            with self.assertRaisesRegex(ValueError, "unknown step gone"):
                act("scope.1")
        self.switch("next run")
        self.save()
        self.assertRegex(self.reasons()["scope.1"], "^dead")
        self.restore(kept)
        self.finish("scope.1")

    def test_input_changed_during_the_release_is_judged_again(self):
        self.prepare(MICRO, [], seconds=False, origin=ORIGIN, built=False)
        self.start("scope", 1)
        self.live["enabled"] = False
        self.save()
        jobs, judge = self.jobs(), dev.judge

        def late(host):
            found = judge(host)
            self.live["enabled"] = True
            self.save()
            return found

        with patch.object(dev, "judge", late), self.assertRaisesRegex(ValueError, "changed assignment, retry the stop"):
            self.stop("scope.1")
        self.assertEqual(self.jobs(), jobs)
        self.finish("scope.1")

    def test_unreadable_list_is_not_a_removal(self):
        self.prepare(MICRO, [], seconds=False, origin=ORIGIN, built=False)
        self.start("scope", 1)
        kept = self.keep()
        for removed in (False, True):
            if removed:
                self.remove()
            self.data["board"]["tasks"] = None
            self.save()
            self.assertRegex(self.reasons()["scope.1"], "^held: restore")
            for act in (self.stop, self.advance):
                with self.assertRaisesRegex(ValueError, "restore"):
                    act("scope.1")
            self.restore(kept)
        self.switch("next run")
        self.data["board"]["tasks"] = None
        self.save()
        self.stop("scope.1")

    def test_wrong_row_holds_only_its_request(self):
        """A received step is not assigned again, and the running one goes on once the row is put right."""
        self.prepare(MICRO, [], seconds=False, origin=ORIGIN, built=False)
        self.add_neighbour()
        self.start("scope", 0)
        self.finish("scope.1")
        self.start("spec", 0)
        self.live["grants"]["scope"]["workers"] = ["w5"]
        self.save()
        kept, jobs = self.keep(), self.jobs()
        changes = [{k: v} for k in ("title", "state", "priority", "registered", "owners", "needs", "feature", "sources")
                   for v in (5, True, "bad", [None], {"bad": None}, ["w9"])
                   if (k, v) not in (("title", "bad"), ("priority", 5), ("needs", ["w9"]))]
        for change in (*changes, {"extra": 1}, "missing title", "missing owners", "twice"):
            with self.subTest(change=change):
                row = self.data["board"]["tasks"][0]
                if change == "twice":
                    self.data["board"]["tasks"].append(dict(row))
                elif isinstance(change, str):
                    del row[change.split()[1]]
                else:
                    row.update(change)
                self.data["free"] = ["w5"]
                self.save()
                chosen = dev.choose(dev.snapshot(self.g.reopen()), self.g.now)
                self.assertEqual(chosen["assigned"]["w5"]["operation"], "B-scope")
                self.assertIn("A", chosen["held"])
                with self.assertRaisesRegex(ValueError, "restore the request"):
                    self.advance("spec.1")
                self.assertEqual(self.jobs(), jobs)
            self.restore(kept)
        for unknown in ({}, {"id": None}, None):
            self.data["board"]["tasks"][0] = unknown
            self.save()
            with self.assertRaisesRegex(ValueError, "tasks: check fields, id"):
                dev.snapshot(self.g.reopen())
        self.restore(kept)
        self.finish("spec.1")

    def test_run_without_a_recorded_origin_is_unchanged(self):
        self.prepare(MICRO, [], seconds=False, origin=ORIGIN, built=False)
        self.start("scope", 0)
        self.finish("scope.1")
        with closing(sqlite3.connect(self.g.path)) as db, db:  # A record from before the origin was kept.
            db.execute("UPDATE gui_jobs SET data=json_remove(data, '$.process_origin')")
        for change, counted in ((ORIGIN - 1, 1), ("removed", 0)):
            self.alter(change)
            live = dev.snapshot(self.g.reopen())["live"]["A"]
            self.assertNotIn("invalid_reason", live)
            self.assertEqual(len(live["snapshot"]["attempts"]), counted)
        self.start("scope", 0)  # External receipts only.
        self.assertNotIn("process_origin", self.g.host.status("scope.2"))
        self.assertNotIn("invalid_reason", dev.snapshot(self.g.reopen())["live"]["A"])

    def test_only_a_started_operation_can_be_superseded(self):
        self.prepare(MICRO, [], seconds=False)
        self.replay(("start", "test"), ("finish", "test.1", "build"))
        data = dev.snapshot(self.g.host)
        job = dict(data["_jobs"][-1])
        self.assertEqual(dev.verdict(data, job, self.g.now), ("dead", "superseded by a return"))
        del job["started"]
        self.assertNotEqual(dev.verdict(data, job, self.g.now)[0], "dead")

    def test_return_passes_a_later_start(self):
        """observe.2 starts after the receipt of observe.1 and before that of test.1."""
        self.prepare(MICRO, [], seconds=False)
        self.replay(("start", "test"), ("start", "observe"), ("finish", "observe.1", "observe"),
                    ("start", "observe"), ("finish", "test.1", "build"), ("start", "build"), ("finish", "build.2"),
                    ("start", "test"), ("finish", "test.2"), ("stop", "observe.2"), ("start", "observe"),
                    ("finish", "observe.3"), ("start", "judge"), ("finish", "judge.1"), ("start", "feedback"),
                    ("finish", "feedback.1"))

    def test_return_passes_a_start_after_recovery(self):
        self.prepare(PERMISSIONS, ["permissions"], seconds=False)
        self.replay(("start", "test"), ("start", "recovery"), ("finish", "recovery.1"), ("start", "observe"),
                    ("finish", "test.1", "red"), ("redo", None), ("start", "build"), ("finish", "build.2"),
                    ("stop", "observe.1"), ("start", "observe"), ("finish", "observe.2"), ("start", "test"),
                    ("finish", "test.2"), ("start", "recovery"), ("finish", "recovery.2"), ("start", "judge"),
                    ("finish", "judge.1"), ("start", "feedback"), ("finish", "feedback.1"))

    def test_independent_return_passes_a_later_start(self):
        """The returning step is itself a review, so its receipt has no worktree to compare."""
        self.prepare(PERMISSIONS, ["permissions"], seconds=False)
        self.replay(("start", "observe"), ("start", "recovery"), ("finish", "recovery.1"), ("start", "test"),
                    ("finish", "observe.1", "spec"), ("stop", "test.1"), ("redo", None), ("start", "build"),
                    ("finish", "build.2"), ("start", "test"), ("finish", "test.2"))

    def test_receipt_is_not_before_recorded_attempts(self):
        """Attempts recorded outside the ledger count too, even when this clock runs behind them."""
        job = dict(brief=dict(request="A", scope="run"), started=2000)
        attempts = [dict(start=3, received=9), dict(start=12), dict(start=None, received=None)]
        data = dict(_jobs=[job], live=dict(A=dict(snapshot=dict(origin_ms=0, attempts=attempts))))
        self.assertEqual(dev.receipt_floor(data, job), 12)
        attempts[1] = dict(start=1, delivered=10, received=None)
        self.assertEqual(dev.receipt_floor(data, job), 10)
        attempts.pop(1)
        self.assertEqual(dev.receipt_floor(data, job), 9)
        attempts.pop(0)
        self.assertEqual(dev.receipt_floor(data, job), 2)
        job["submitted"] = 4000
        self.assertEqual(dev.receipt_floor(data, job), 4)

    def test_two_checks_in_one_second(self):
        self.every_order(MICRO, [], ("test", "observe"), 5)

    def test_two_checks_in_separate_seconds(self):
        self.every_order(MICRO, [], ("test", "observe"), 5, seconds=True)

    def test_three_checks_in_one_second(self):
        self.every_order(PERMISSIONS, ["permissions"], ("test", "observe", "recovery"), 4)

load_tests = in_workers(globals())


if __name__ == "__main__":
    unittest.main()
