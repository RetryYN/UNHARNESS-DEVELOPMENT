"""Isolated GUI peers, disposable clones, real SQLite bookings and receipts."""
from dataclasses import replace
from contextlib import closing
import sqlite3
import hashlib
import json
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

    def loop(self, mandates=()):
        return supervisor.serve(self.g.reopen(), self.g.source.peer, self.permits, self.stop,
                                interval=1, mandates=mandates)

    def make_route_grant(self, actor, *, stage="research", approved_until=400, independent=None, min_correct=1):
        gui = fixture.gui
        dummy = gui.task_for("dummy", stage=stage, target=self.case.repo.base)
        cand = gui.candidate(actor, dummy)
        return supervisor.RouteGrant(
            peer=self.g.ui[actor].peer,
            route=cand.route,
            proof=cand.proof,
            needs=cand.needs,
            approved_until=approved_until,
            suite=dummy.suite,
            min_correct=min_correct,
            independent=independent,
        )

    def make_mandate(self, *, id="m1", features=("F-009",), steps=("scope",), workers=("ag", "claude"),
                     routes=None, question="q1", expires=400, max_operations=3, revoked=False,
                     is_revoked=None, contributors=None, targets=None, stage="research"):
        if targets is None:
            targets = (self.case.repo.base,)
        if routes is None:
            routes = tuple(self.make_route_grant(a, stage=stage) for a in workers)
        return supervisor.Mandate(
            id=id,
            features=frozenset(features),
            targets=frozenset(targets),
            steps=frozenset(steps),
            workers=frozenset(workers),
            routes=routes,
            question=question,
            expires=expires,
            max_operations=max_operations,
            revoked=revoked,
            is_revoked=is_revoked,
            contributors=contributors,
        )

    def _task_for_op(self, op, *, stage="research"):
        return fixture.gui.task_for(op, stage=stage, target=self.case.repo.base)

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
        def rebound(host, catalog, **kwargs):
            offers = supply(host, catalog, **kwargs)
            peer, candidate = catalog["A-scope"].routes[0]
            host.bind(replace(peer, epoch=2), candidate.route, "gemini", 600)
            return offers
        with patch.object(supervisor, "offers", rebound):
            self.assertFalse(self.new(next(self.loop())))
        self.assertFalse(self.g.source.active())
        self.assertIsInstance(supply(self.g.host, self.permits)["A-scope"], str)

    def approved_handoff(self):
        self.queue()
        task = self.allow("A", actors=("ag",))
        self.assertEqual(self.new(next(self.loop())), {task.operation: "ag"})
        old = self.g.ui["ag"]
        notice, = old.listen()
        self.assertEqual(old.ack(notice["seq"]), "acknowledged")
        self.allow("A", actors=("claude",))
        handoff = supervisor.Handoff(task.operation, old.peer, self.g.ui["claude"].peer,
                                     fixture.gui.Transfer(1, "stopped", "host-unused", "scope"), 100)
        return task, replace(self.permits[task.operation], handoff=handoff)

    def handoff_records(self):
        with fixture.gui.transaction(self.g.path) as db:
            jobs = [json.loads(row[0]) for row in db.execute("SELECT data FROM gui_jobs ORDER BY generation")]
            usage = [row[0] for row in db.execute("SELECT actual FROM portions ORDER BY rowid")]
            mail = [tuple(row) for row in db.execute("SELECT generation,kind FROM gui_mail ORDER BY seq")]
        return jobs, usage, mail

    def test_approved_handoff_books_and_starts_only_once_after_reopen(self):
        task, permit = self.approved_handoff()
        op, old = task.operation, self.g.ui["ag"]
        self.g.host.revoke(old.peer)
        before = self.handoff_records()
        self.assertFalse(self.new(next(self.loop())))
        self.assertEqual(self.handoff_records(), before)
        self.permits[op] = permit
        self.assertIsInstance(supervisor.offers(self.g.host, self.permits)[op], str)

        # Discard the result as if the host lost the response. Reopen the same ledger.
        next(self.loop())
        self.assertEqual(self.g.host.status(op)["generation"], 2)
        booked = self.handoff_records()
        self.assertEqual(booked[1:], ([0, None], [(1, "request"), (2, "request")]))
        self.assertFalse(self.new(next(self.loop())))
        self.assertEqual(self.handoff_records(), booked)
        returned = self.g.host.bind(replace(old.peer, epoch=2), fixture.gui.candidate("ag", task).route,
                                    "gemini", 610)
        for session in (old, returned):
            for generation in (1, 2):
                with self.assertRaises(ValueError):
                    session.start(op, generation, task.target, "q1")
        self.assertFalse(returned.listen() or returned.active())
        run = self.g.complete("claude", task, "done", generation=2)
        self.assertEqual(self.g.ui["claude"].start(op, 2, task.target, "q1"),
                         dict(start=False, run=run, phase="received"))
        self.assertFalse(self.new(next(self.loop())))
        jobs, usage, mail = self.handoff_records()
        self.assertEqual([(j["generation"], j["phase"], j.get("run")) for j in jobs],
                         [(1, "transferred", None), (2, "received", run)])
        self.assertEqual(jobs[0]["transfer"]["unused_proof"], "host-unused")
        self.assertEqual(usage, [0, 2])
        self.assertEqual(mail, [(1, "request"), (2, "request"), (2, "result"), (2, "decision"), (2, "received")])

    def test_stale_or_unbound_handoff_leaves_original_booking(self):
        task, permit = self.approved_handoff()
        op, handoff = task.operation, permit.handoff
        before = self.handoff_records()
        for changes in (dict(operation="other"), dict(expires=self.g.now),
                        dict(former=replace(handoff.former, epoch=2)),
                        dict(successor=replace(handoff.successor, epoch=2)),
                        dict(transfer=replace(handoff.transfer, generation=2)),
                        dict(transfer=replace(handoff.transfer, unused_proof=""))):
            with self.subTest(changes=changes):
                self.permits[op] = replace(permit, handoff=replace(handoff, **changes))
                self.assertFalse(self.new(next(self.loop())))
                self.assertEqual(self.handoff_records(), before)

    def test_handoff_rechecks_live_approval_before_commit(self):
        task, permit = self.approved_handoff()
        op = task.operation
        before = self.handoff_records()
        host = self.g.reopen()

        def withdraw(job):
            if job["generation"] == 2:
                self.permits[op] = replace(permit, handoff=None)
            return True

        self.permits[op] = permit
        with patch.object(host, "verify", side_effect=withdraw):
            tick = next(supervisor.serve(host, self.g.source.peer, self.permits, self.stop, interval=1))
        self.assertFalse(self.new(tick))
        self.assertIsNone(self.permits[op].handoff)
        self.assertEqual(self.handoff_records(), before)

    def test_worker_start_after_offer_planning_blocks_handoff(self):
        task, permit = self.approved_handoff()
        op = task.operation
        self.permits[op] = permit
        supply = supervisor.offers

        def worker_wins(host, catalog, **kwargs):
            result = supply(host, catalog, **kwargs)
            self.assertTrue(self.g.ui["ag"].start(op, 1, task.target, "q1")["start"])
            return result

        with patch.object(supervisor, "offers", worker_wins):
            self.assertFalse(self.new(next(self.loop())))
        before = self.handoff_records()
        self.g.host.revoke(self.g.ui["ag"].peer)
        self.assertFalse(self.new(next(self.loop())))
        self.assertEqual(self.handoff_records(), before)
        self.assertEqual([(j["generation"], j["phase"]) for j in before[0]], [(1, "started")])
        self.assertEqual(before[1:], ([None], [(1, "request")]))

    def test_handoff_waits_for_confirmed_successor_budget(self):
        task, permit = self.approved_handoff()
        op, gui = task.operation, fixture.gui
        self.permits[op] = permit
        window = permit.routes[0][1].needs[0].window
        before = self.handoff_records()
        self.g.host.ledger.observe(window, gui.Reading(2, 650, 0))
        self.assertFalse(self.new(next(self.loop())))
        self.assertEqual(self.handoff_records(), before)
        self.g.host.ledger.observe(window, gui.Reading(3, 650, 60))
        tick = next(self.loop())
        self.assertEqual(self.new(tick), {op: "claude"})
        self.assertEqual(tick["scheduled"]["claude"]["generation"], 2)

    def test_host_verification_still_required(self):
        self.queue()
        self.allow("A")
        self.g.current = False
        self.assertFalse(self.new(next(self.loop())))
        self.assertFalse(self.g.source.active())

    def test_run_without_job_needs_its_own_permit_for_this_attempt(self):
        self.queue()
        task = self.allow("A")
        incident = supervisor.RunIncident("sample/repo", 3, "b"*40, task.target, "design", 7, 2)
        original = self.permits["A-scope"]
        self.permits["A-scope"] = replace(original, incident=incident)
        with patch.object(supervisor, "ci_route") as signal:
            for run, attempt in ((8, 2), (7, 1), (7, 3), (7, 2.0)):
                signal.return_value = dict(action="investigate", jobs={}, runs={"design": dict(id=run, attempt=attempt)})
                self.assertFalse(self.new(next(self.loop())))
            signal.return_value = dict(action="investigate", jobs={"design": 7})
            self.assertFalse(self.new(next(self.loop())))
            signal.return_value = dict(action="investigate", jobs={}, runs={"design": dict(id=7, attempt=2)})
            job = supervisor.Incident("sample/repo", 3, "b"*40, task.target, "design", 7)
            self.permits["A-scope"] = replace(original, incident=job)
            self.assertFalse(self.new(next(self.loop())))
            self.permits["A-scope"] = replace(original, incident=incident)
            self.assertEqual(set(self.new(next(self.loop()))), {"A-scope"})

    def test_only_investigate_the_preapproved_failed_attempt(self):
        self.queue("AB")
        task = self.allow("A", actors=("ag",))
        self.allow("B", actors=("claude",))
        original = self.permits["A-scope"]
        with patch.object(supervisor, "ci_route") as signal:
            for permitted, observed in ((1, True), (1, False), (1, 1.0), (7, 7.0), (7, 8)):
                with self.subTest(permitted=permitted, observed=observed):
                    failure = supervisor.Incident("sample/repo", 3, "b"*40, task.target, "design", permitted)
                    self.permits["A-scope"] = replace(original, incident=failure)
                    signal.return_value = dict(action="investigate", jobs={"design": observed})
                    self.assertIsInstance(supervisor.offers(self.g.host, self.permits)["A-scope"], str)
            tick = next(self.loop())
            self.assertEqual(self.new(tick), {"B-scope": "claude"})
            signal.return_value = dict(action="investigate", jobs={"design": 7})
            tick = next(self.loop())
            self.assertEqual(set(self.new(tick)), {"A-scope"})
            self.assertIn("F-017", tick["roadmap"]["unplanned"])

    def _setup_roadmap_five_tasks(self):
        self.queue("ABCDE")
        features = {"A": "F-009", "B": "F-017", "C": "F-019", "D": "F-038", "E": "F-008"}
        needs = {"D": ["A", "C"], "E": ["A"]}
        for task in self.case.data["board"]["tasks"]:
            key = task["id"]
            task["feature"] = features[key]
            if key in needs:
                task["needs"] = needs[key]
            order = self.case.data["orders"][key]
            live = self.case.data["live"][key]
            live["snapshot"]["run"] = fixture.dev.identity(task, order)["run"]
            live["grants"] = {}
        self.case.save()

    def test_bad_scope_does_not_block_another_mandate(self):
        self._setup_roadmap_five_tasks()
        mandate = self.make_mandate(id="core01", features=("F-009", "F-019", "F-038"),
                                    steps=("scope",), max_operations=3)
        with closing(sqlite3.connect(self.g.path)) as db, db:
            db.execute("INSERT INTO gui_jobs VALUES (?, 'bad', 1, 'bad-booking', ?)",
                       (self.g.host.scope, json.dumps(dict(operation="bad", phase="offered", actor="ag",
                                                          purpose="work", brief=dict(request="A", scope=[])))))
        result = next(self.loop(mandates=(mandate,)))
        self.assertEqual({op.split(":")[2] for op in self.new(result)}, {"C"}, result)
        self.assertIn("bad generation 1: invalid brief.scope",
                      fixture.dev.snapshot(self.g.host)["live"]["A"]["invalid_reason"])

    def test_mandate_e2e_parallel_receipt_advances_and_restart_idempotent(self):
        self._setup_roadmap_five_tasks()
        before_initial = self.case.path.read_bytes()
        mandate = self.make_mandate(
            id="core01",
            features=("F-009", "F-019", "F-038"),
            steps=("scope",),
            max_operations=3,
        )

        # Tick 1: A and C advance in parallel; B (unauthorized), D (unmet needs), E (unmandated) stay held.
        tick1 = next(self.loop(mandates=(mandate,)))
        first = self.new(tick1)
        self.assertEqual(len(first), 2)
        self.assertEqual(set(first.values()), {"ag", "claude"})
        op_by_key = {op.split(":")[2]: op for op in first}
        self.assertEqual(set(op_by_key), {"A", "C"})
        self.assertEqual(self.case.path.read_bytes(), before_initial)

        snap1 = fixture.dev.snapshot(self.g.host)
        self.assertEqual(snap1["live"]["B"]["grants"], {})
        self.assertEqual(snap1["live"]["D"]["grants"], {})
        self.assertEqual(snap1["live"]["E"]["grants"], {})

        # Supervisor restart while A and C are in flight: zero duplicate issuance.
        tick_restart = next(self.loop(mandates=(mandate,)))
        self.assertEqual(self.new(tick_restart), {})
        self.assertEqual(self.case.path.read_bytes(), before_initial)

        # Complete A and C scope receipts and remaining steps so A and C project to done.
        for key in ("A", "C"):
            op = op_by_key[key]
            actor = first[op]
            self.g.complete(actor, self._task_for_op(op), "done")
            fixture.cases.receipts(
                self.case.data, "spec", "red", "build", "test", "observe", "judge", "feedback", key=key
            )
        self.case.save()
        before_after_receipts = self.case.path.read_bytes()

        # Tick 2: A and C projected to done in SQLite overlay, D automatically materialized and reserved.
        tick2 = next(self.loop(mandates=(mandate,)))
        second = self.new(tick2)
        self.assertEqual(len(second), 1)
        op_d, actor_d = next(iter(second.items()))
        self.assertEqual(op_d.split(":")[2], "D")
        self.assertEqual(self.case.path.read_bytes(), before_after_receipts)

        snap2 = fixture.dev.snapshot(self.g.host)
        state_by_id = {t["id"]: t["state"] for t in snap2["board"]["tasks"]}
        self.assertEqual(state_by_id["A"], "done")
        self.assertEqual(state_by_id["C"], "done")
        self.assertEqual(state_by_id["D"], "open")
        self.assertEqual(snap2["live"]["B"]["grants"], {})
        self.assertEqual(snap2["live"]["E"]["grants"], {})

        # Restart with D in flight: no duplicate issuance.
        tick_restart2 = next(self.loop(mandates=(mandate,)))
        self.assertEqual(self.new(tick_restart2), {})
        self.assertEqual(self.case.path.read_bytes(), before_after_receipts)

        # Complete D: no further ops issued and A, C, D are all received.
        self.g.complete(actor_d, self._task_for_op(op_d), "done")
        tick_done = next(self.loop(mandates=(mandate,)))
        self.assertEqual(self.new(tick_done), {})
        self.assertEqual(self.case.path.read_bytes(), before_after_receipts)
        for op in (op_by_key["A"], op_by_key["C"], op_d):
            self.assertEqual(self.g.host.status(op)["phase"], "received")

    def test_mandate_counterexamples_fail_closed(self):
        # (a) Unauthorized feature (F-017) & (b) Unmet needs (D needs A, C).
        self._setup_roadmap_five_tasks()
        m_unauth = self.make_mandate(id="unauth", features=("F-038",), steps=("scope",), max_operations=2)
        auto, _ = supervisor.materialize_permits(self.g.host, (m_unauth,))
        self.assertEqual(auto, {})
        disk = json.loads(self.case.path.read_text(encoding="utf-8"))
        self.assertEqual(disk["live"]["B"]["grants"], {})
        self.assertEqual(disk["live"]["D"]["grants"], {})

        # (c) Expired and revoked mandates (including callback returning True and raising).
        def boom():
            raise RuntimeError("revocation store down")

        for label, kw in (
            ("expired", dict(expires=self.g.now)),
            ("revoked_flag", dict(revoked=True)),
            ("revoked_cb_true", dict(is_revoked=lambda: True)),
            ("revoked_cb_error", dict(is_revoked=boom)),
        ):
            with self.subTest(case=label):
                m_bad = self.make_mandate(id=label, features=("F-009",), steps=("scope",), **kw)
                self.assertEqual(self.new(next(self.loop(mandates=(m_bad,)))), {})
                disk = json.loads(self.case.path.read_text(encoding="utf-8"))
                self.assertEqual(disk["live"]["A"]["grants"], {})

        # (d) Forbidden steps rejected outright.
        for bad_step in ("release", "monitor", "merge", "deploy"):
            with self.subTest(forbidden_step=bad_step):
                m_forb = self.make_mandate(id=f"forb-{bad_step}", features=("F-009",), steps=(bad_step,))
                auto, _ = supervisor.materialize_permits(self.g.host, (m_forb,))
                self.assertEqual(auto, {})
                disk = json.loads(self.case.path.read_text(encoding="utf-8"))
                self.assertEqual(disk["live"]["A"]["grants"], {})

        # (e) Self-review (INDEPENDENT step="judge"):
        # - Missing contributors or "unknown" contributor -> held.
        # - Only involved family route -> held.
        # - With an uninvolved family independent=True route -> only that route selected.
        self.case.data["board"]["tasks"] = []
        self.case.add_task("A", self.case.repo.base)
        task_a = self.case.data["board"]["tasks"][0]
        task_a["feature"] = "F-009"
        order_a = self.case.data["orders"]["A"]
        live_a = self.case.data["live"]["A"]
        live_a["snapshot"]["run"] = fixture.dev.identity(task_a, order_a)["run"]
        live_a["snapshot"].update(origin_ms=0, as_of=0)
        live_a["grants"] = {}
        fixture.cases.receipts(self.case.data, "scope", "spec", "red", "build", "test", "observe", key="A")
        self.case.save()

        ag_rg = self.make_route_grant("ag", stage="review", independent=True)
        cl_rg = self.make_route_grant("claude", stage="review", independent=True)
        for label, contributors, routes in (
            ("missing_contributors", None, (ag_rg, cl_rg)),
            ("unknown_contributor", (("ag", "unavailable"),), (cl_rg,)),
            ("only_involved_family", (("ag", "gemini"),), (ag_rg,)),
        ):
            with self.subTest(lineage=label):
                m_lin = self.make_mandate(
                    id=f"lin-{label}",
                    features=("F-009",),
                    steps=("judge",),
                    workers=("ag", "claude"),
                    routes=routes,
                    contributors=contributors,
                )
                auto, _ = supervisor.materialize_permits(self.g.host, (m_lin,))
                self.assertEqual(auto, {})
                disk = json.loads(self.case.path.read_text(encoding="utf-8"))
                self.assertEqual(disk["live"]["A"]["grants"], {})

        m_indep = self.make_mandate(
            id="lin-valid",
            features=("F-009",),
            steps=("judge",),
            workers=("ag", "claude"),
            routes=(ag_rg, cl_rg),
            contributors=(("ag", "gemini"),),
        )
        auto, _ = supervisor.materialize_permits(self.g.host, (m_indep,))
        self.assertEqual(len(auto), 1)
        permit = next(iter(auto.values()))
        self.assertEqual([peer.actor for peer, _ in permit.routes], ["claude"])

    # (f) max_operations cap across restart (separate fixture to avoid double use_development).
    def test_mandate_max_operations_cap_across_restart(self):
        self._setup_roadmap_five_tasks()
        before_bytes = self.case.path.read_bytes()
        m_cap = self.make_mandate(id="cap1", features=("F-009", "F-019"), steps=("scope",), max_operations=1)
        tick_cap1 = next(self.loop(mandates=(m_cap,)))
        first_cap = self.new(tick_cap1)
        self.assertEqual(len(first_cap), 1)
        tick_cap2 = next(self.loop(mandates=(m_cap,)))
        self.assertEqual(self.new(tick_cap2), {})
        self.assertEqual(self.case.path.read_bytes(), before_bytes)
        snap = fixture.dev.snapshot(self.g.host)
        granted_keys = [k for k in ("A", "C") if snap["live"][k]["grants"]]
        self.assertEqual(len(granted_keys), 1)

    def test_only_selected_mandates_are_queried_again(self):
        self._setup_roadmap_five_tasks()
        checks = []
        unused = self.make_mandate(id="unused", features=("F-999",),
                                   is_revoked=lambda: checks.append("unused") or False)
        selected = self.make_mandate(is_revoked=lambda: checks.append("selected") or False)
        permits, _ = supervisor.materialize_permits(self.g.host, [None, replace(unused, id=[]), unused, selected])
        self.assertTrue(permits)
        self.assertEqual(checks.count("unused"), 1)
        self.assertEqual(checks.count("selected"), 2)

    def test_selected_mandate_replaced_during_another_recheck(self):
        from runtime import transaction

        self._setup_roadmap_five_tasks()
        host = self.g.host
        calls = []

        def check_first():
            calls.append(True)
            if len(calls) == 2:
                mandates[1] = replace(mandates[1], question="changed")
            return False

        mandates = [self.make_mandate(is_revoked=check_first),
                    self.make_mandate(id="m2", features=("F-019",))]
        permits, _ = supervisor.materialize_permits(host, mandates)
        self.assertEqual(len(calls), 2)
        with transaction(host.path) as db:
            rows = db.execute(
                "SELECT request FROM gui_mandate_grants WHERE scope=?", (host.scope,)
            ).fetchall()
        self.assertEqual([row[0] for row in rows], ["A"])
        self.assertEqual(len(permits), 1)

    def test_mandate_withdrawn_revoked_or_shortened_at_grant_lock_leaves_no_permit_or_row(self):
        import runtime

        self._setup_roadmap_five_tasks()
        host = self.g.host
        original_lock = runtime.lock_step
        for change in ("withdrawn", "revoked", "shortened", "duplicate"):
            with self.subTest(change=change):
                mandates = [self.make_mandate(id=f"m-{change}")]
                changed = False

                def acquire(db, *args, **kwargs):
                    nonlocal changed
                    result = original_lock(db, *args, **kwargs)
                    if permit_candidate.called and not changed:
                        changed = True
                        if change == "withdrawn":
                            mandates.clear()
                        elif change == "duplicate":
                            mandates.append(replace(mandates[0], revoked=True))
                        elif change == "revoked":
                            mandates[0] = replace(mandates[0], revoked=True)
                        else:
                            mandates[0] = replace(mandates[0], expires=11)
                    return result

                with patch.object(supervisor, "Permit", wraps=supervisor.Permit) as permit_candidate, \
                        patch.object(runtime, "lock_step", acquire):
                    result = supervisor.materialize_permits(host, mandates)
                self.assertTrue(changed)
                self.assertEqual(result, ({}, {}))
                from runtime import transaction
                with transaction(host.path) as db:
                    exists = db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gui_mandate_grants'"
                    ).fetchone()
                    rows = db.execute(
                        "SELECT request FROM gui_mandate_grants WHERE scope=?", (host.scope,)
                    ).fetchall() if exists else []
                self.assertEqual(rows, [])

    def test_serve_does_not_keep_grant_when_mandate_is_removed_at_lock(self):
        import runtime

        self._setup_roadmap_five_tasks()
        host = self.g.reopen()
        mandates = [self.make_mandate()]
        original_lock = runtime.lock_step
        changed = False

        def acquire(db, *args, **kwargs):
            nonlocal changed
            result = original_lock(db, *args, **kwargs)
            if permit_candidate.called and not changed:
                changed = True
                mandates.clear()
            return result

        with patch.object(supervisor, "Permit", wraps=supervisor.Permit) as permit_candidate, \
                patch.object(runtime, "lock_step", acquire):
            result = next(supervisor.serve(host, self.g.source.peer, self.permits, self.stop,
                                           interval=1, mandates=mandates))
        self.assertTrue(changed)
        self.assertEqual(self.new(result), {})
        from runtime import transaction
        with transaction(host.path) as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gui_mandate_grants'"
            ).fetchone()
            rows = db.execute(
                "SELECT request FROM gui_mandate_grants WHERE scope=?", (host.scope,)
            ).fetchall() if exists else []
        self.assertEqual(rows, [])

    def test_duplicate_added_during_revocation_recheck_blocks_grant(self):
        from runtime import transaction

        self._setup_roadmap_five_tasks()
        host = self.g.host
        calls = []

        def check():
            calls.append(True)
            if len(calls) == 2:
                mandates.append(replace(mandates[0], revoked=True))
            return False

        mandates = [self.make_mandate(is_revoked=check)]
        with transaction(host.path) as db:
            supervisor._ensure_mandate_tables(db)
        result = supervisor.materialize_permits(host, mandates)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result, ({}, {}))
        with transaction(host.path) as db:
            self.assertIsNone(db.execute(
                "SELECT 1 FROM gui_mandate_grants WHERE scope=?", (host.scope,)
            ).fetchone())

    def test_permit_deadline_seen_during_recheck_cannot_be_undone(self):
        from runtime import transaction
        self._setup_roadmap_five_tasks()
        self.case.data["live"]["A"]["expires"] = 20
        self.case.save()
        host = self.g.host
        mandate = self.make_mandate(expires=400)
        with patch.object(host, "clock", side_effect=(11, 11, 20, 19)):
            result = supervisor.materialize_permits(host, (mandate,))
        with transaction(host.path) as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gui_mandate_grants'"
            ).fetchone()
            rows = db.execute(
                "SELECT request FROM gui_mandate_grants WHERE scope=?", (host.scope,)
            ).fetchall() if exists else []
        self.assertEqual(rows, [])
        self.assertEqual(result, ({}, {}))

    def test_recheck_rollback_keeps_unexpired_request(self):
        from runtime import transaction

        self._setup_roadmap_five_tasks()
        self.case.data["live"]["A"]["expires"] = 20
        self.case.data["live"]["C"]["expires"] = 21
        self.case.save()
        host = self.g.host
        mandates = (self.make_mandate(expires=400),
                    self.make_mandate(id="m2", features=("F-019",), expires=400))
        with transaction(host.path) as db:
            supervisor._ensure_mandate_tables(db)
            db.execute("INSERT INTO gui_mandate_done(scope, request, run) VALUES(?, ?, ?)",
                       (host.scope, "A", "previous-run"))
        # Three reads precede the transaction. Inside the transaction only current() sees 20.
        with patch.object(host, "clock", side_effect=(11, 11, 11, 20, 19, 19)):
            permits, _ = supervisor.materialize_permits(host, mandates)
        self.assertEqual([permit.deadline for permit in permits.values()], [21])
        with transaction(host.path) as db:
            rows = db.execute(
                "SELECT request FROM gui_mandate_grants WHERE scope=?", (host.scope,)
            ).fetchall()
        self.assertEqual([row[0] for row in rows], ["C"])

    def test_mandate_recheck_rejects_clock_regression_and_expired_permit(self):
        self._setup_roadmap_five_tasks()
        mandate = self.make_mandate(expires=400)
        host = self.g.host

        with self.subTest(case="clock regression"), patch.object(
                host, "clock", side_effect=(20, 20, 11, 11)):
            permits, _ = supervisor.materialize_permits(host, (mandate,))
            self.assertEqual(permits, {})

        self.case.data["live"]["A"]["expires"] = 20
        self.case.save()
        mandate = self.make_mandate(expires=400)
        with self.subTest(case="permit deadline"), patch.object(
                host, "clock", side_effect=(11, 11, 11, 20)):
            permits, _ = supervisor.materialize_permits(host, (mandate,))
            self.assertEqual(permits, {})

    def test_external_atomic_control_json_replace_never_lost(self):
        self._setup_roadmap_five_tasks()
        mandate = self.make_mandate(id="race1", features=("F-009",), steps=("scope",), max_operations=1)
        original_materialize = supervisor.materialize_permits
        replaced = False

        def replace_after_materialize(host, mandates, *, permits=None):
            nonlocal replaced
            result = original_materialize(host, mandates, permits=permits)
            if not replaced:
                replaced = True
                path = host.development_path()
                external = json.loads(path.read_text(encoding="utf-8"))
                external["free"] = []
                tmp = path.with_name(path.name + ".ext_tmp")
                tmp.write_text(json.dumps(external, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, path)
            return result

        with patch.object(supervisor, "materialize_permits", side_effect=replace_after_materialize) as hooked:
            result = next(self.loop(mandates=[mandate]))
        self.assertTrue(hooked.called)
        self.assertTrue(replaced)
        self.assertEqual(self.new(result), {})
        self.assertFalse(self.g.source.active())
        disk = json.loads(self.case.path.read_text(encoding="utf-8"))
        self.assertEqual(disk["free"], [])

    def test_verify_rejects_when_mandate_removed_from_catalog_before_commit(self):
        self._setup_roadmap_five_tasks()
        mandate = self.make_mandate(id="revoke-cat", features=("F-009",), steps=("scope",), max_operations=1)
        mandates = [mandate]
        host = self.g.reopen()

        def withdraw_from_catalog(job):
            mandates.clear()
            return True

        with patch.object(host, "verify", side_effect=withdraw_from_catalog) as verified:
            result = next(supervisor.serve(host, self.g.source.peer, self.permits, self.stop,
                                           interval=1, mandates=mandates))
        self.assertTrue(verified.called)
        self.assertEqual(self.new(result), {})
        self.assertFalse(self.g.source.active())

    def test_mandate_table_creation_preserves_transaction_atomicity(self):
        from runtime import transaction

        with self.assertRaises(RuntimeError):
            with transaction(self.g.host.path) as db:
                supervisor._ensure_mandate_tables(db)
                self.assertTrue(db.in_transaction)
                db.execute(
                    "INSERT INTO gui_mandate_done(scope, request, run) VALUES(?, ?, ?)",
                    (self.g.host.scope, "A", "run-atomic-1"),
                )
                raise RuntimeError("force rollback")

        with transaction(self.g.host.path) as db:
            has_table = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gui_mandate_done'"
            ).fetchone()
            count = (
                db.execute("SELECT COUNT(*) FROM gui_mandate_done WHERE scope=?", (self.g.host.scope,)).fetchone()[0]
                if has_table else 0
            )
            self.assertEqual(count, 0)

    def test_materialize_rechecks_cap_and_active_step_inside_write_transaction(self):
        from runtime import transaction

        # Case A: another transaction exhausts max_operations=1 in gui_mandate_grants
        # after dev.snapshot() returns and before materialize_permits() opens its write tx.
        self._setup_roadmap_five_tasks()
        mandate_cap = self.make_mandate(id="racecap", features=("F-009",), steps=("scope",), max_operations=1)
        orig_snapshot = fixture.dev.snapshot
        injected_cap = False

        def snapshot_then_exhaust_cap(host):
            nonlocal injected_cap
            snap = orig_snapshot(host)
            if not injected_cap:
                injected_cap = True
                with transaction(host.path) as db:
                    supervisor._ensure_mandate_tables(db)
                    db.execute(
                        "INSERT INTO gui_mandate_grants(scope, request, step, run, grant_json) "
                        "VALUES(?, ?, ?, ?, ?)",
                        (
                            host.scope,
                            "OTHER",
                            "scope",
                            "other-run",
                            json.dumps({"operation": "mandate:racecap:OTHER:scope:0123456789abcdef",
                                        "question": "q1", "workers": ["ag"]}),
                        ),
                    )
            return snap

        with patch.object(fixture.dev, "snapshot", side_effect=snapshot_then_exhaust_cap):
            auto, mandated = supervisor.materialize_permits(self.g.host, (mandate_cap,))
        self.assertTrue(injected_cap)
        self.assertEqual(auto, {})
        self.assertEqual(mandated, {})
        with transaction(self.g.host.path) as db:
            rows = [
                tuple(r) for r in db.execute(
                    "SELECT request, step FROM gui_mandate_grants WHERE scope=?", (self.g.host.scope,)
                ).fetchall()
            ]
        self.assertEqual(rows, [("OTHER", "scope")])

        # Case B: another transaction writes an ACTIVE gui_jobs row for (key, run, step)
        # after dev.snapshot() returns and before materialize_permits() opens its write tx.
        run_a = self.case.data["live"]["A"]["snapshot"]["run"]
        mandate_active = self.make_mandate(id="raceact", features=("F-009",), steps=("scope",), max_operations=2)
        injected_active = False

        def snapshot_then_insert_active_job(host):
            nonlocal injected_active
            snap = orig_snapshot(host)
            if not injected_active:
                injected_active = True
                job = {
                    "operation": "ext-active-op",
                    "generation": 1,
                    "phase": "started",
                    "process_step": "scope",
                    "brief": {"request": "A", "scope": run_a},
                }
                with transaction(host.path) as db:
                    db.execute(
                        "INSERT INTO gui_jobs(scope, operation, generation, data) VALUES(?, ?, ?, ?)",
                        (host.scope, job["operation"], job["generation"], json.dumps(job)),
                    )
            return snap

        with patch.object(fixture.dev, "snapshot", side_effect=snapshot_then_insert_active_job):
            auto2, mandated2 = supervisor.materialize_permits(self.g.host, (mandate_active,))
        self.assertTrue(injected_active)
        self.assertEqual(auto2, {})
        self.assertEqual(mandated2, {})
        with transaction(self.g.host.path) as db:
            rows_a = db.execute(
                "SELECT request, step FROM gui_mandate_grants WHERE scope=? AND request='A'",
                (self.g.host.scope,),
            ).fetchall()
        self.assertEqual(rows_a, [])

    def _bind_run(self, key, order_run):
        task = next(t for t in self.case.data["board"]["tasks"] if t["id"] == key)
        order = self.case.data["orders"][key]
        order["run"] = order_run
        live = self.case.data["live"][key]
        run_id = fixture.dev.identity(task, order)["run"]
        live["snapshot"].update(run=run_id, origin_ms=0, as_of=0, attempts=[])
        live["returns"] = {}
        return run_id

    def test_mandate_done_overlay_matches_multiple_runs_for_same_request(self):
        from runtime import transaction

        self.queue("A")
        r1 = self._bind_run("A", "multi-1")
        r2 = self._bind_run("A", "multi-2")
        r3 = self._bind_run("A", "multi-3")
        with transaction(self.g.host.path) as db:
            supervisor._ensure_mandate_tables(db)
            db.executemany(
                "INSERT INTO gui_mandate_done(scope, request, run) VALUES(?, ?, ?)",
                [(self.g.host.scope, "A", r1), (self.g.host.scope, "A", r2)],
            )

        all_steps = ("scope", "spec", "red", "build", "test", "observe", "judge", "feedback")
        for order_run, expected in (("multi-1", "done"), ("multi-2", "done"), ("multi-3", "open")):
            with self.subTest(run=order_run):
                self._bind_run("A", order_run)
                fixture.cases.receipts(self.case.data, *all_steps, key="A")
                self.case.save()
                control = fixture.dev.read(self.g.host.development_path())
                with transaction(self.g.host.path) as db:
                    overlaid = fixture.dev.mandate_done_overlay(self.g.host, db, control)
                    projected = fixture.dev.current(self.g.host, db)
                overlay_state = next(t["state"] for t in overlaid["tasks"] if t["id"] == "A")
                current_state = next(t["state"] for t in projected["board"]["tasks"] if t["id"] == "A")
                self.assertEqual(overlay_state, expected)
                self.assertEqual(current_state, expected)

    def _prepare_ac_done_before_return(self, *, max_operations=4):
        from runtime import transaction

        self._setup_roadmap_five_tasks()
        mandate = self.make_mandate(
            id="retfix",
            features=("F-009", "F-019", "F-038"),
            steps=("scope",),
            max_operations=max_operations,
        )
        # Tick 1: reserve A and C scope.
        tick1 = next(self.loop(mandates=(mandate,)))
        first = self.new(tick1)
        op_by_key = {op.split(":")[2]: op for op in first}
        self.assertEqual(set(op_by_key), {"A", "C"})

        # Complete A and C scope via GUI and add remaining step receipts.
        for key in ("A", "C"):
            op = op_by_key[key]
            self.g.complete(first[op], self._task_for_op(op), "done")
            fixture.cases.receipts(
                self.case.data, "spec", "red", "build", "test", "observe", "judge", "feedback", key=key
            )
        self.case.save()

        # Persist A and C in gui_mandate_done via materialize_permits (without yet booking D).
        supervisor.materialize_permits(self.g.host, (mandate,))
        with transaction(self.g.host.path) as db:
            done_rows = {
                tuple(r) for r in db.execute(
                    "SELECT request, run FROM gui_mandate_done WHERE scope=?",
                    (self.g.host.scope,),
                ).fetchall()
            }
        run_a = self.case.data["live"]["A"]["snapshot"]["run"]
        run_c = self.case.data["live"]["C"]["snapshot"]["run"]
        self.assertEqual(done_rows, {("A", run_a), ("C", run_c)})
        return mandate, op_by_key, run_a, run_c

    def test_mandate_done_invalidated_by_return_blocks_dependency_and_cleans_sqlite(self):
        from runtime import transaction

        mandate, op_by_key, run_a, run_c = self._prepare_ac_done_before_return(max_operations=2)
        spec_attempt = next(
            a for a in self.case.data["live"]["A"]["snapshot"]["attempts"] if a["step"] == "spec"
        )
        spec_attempt["cause"] = "目的と期待が不一致"
        self.case.data["live"]["A"]["returns"] = {spec_attempt["id"]: "目的と期待が不一致"}
        self.case.save()

        # Even with max_operations exhausted (no new grants/candidates), stale gui_mandate_done is purged.
        tick = next(self.loop(mandates=(mandate,)))
        self.assertEqual(self.new(tick), {})

        # A must be in rework, D must NOT be reserved, and roadmap must show A's feature remaining / A open.
        snap = fixture.dev.snapshot(self.g.host)
        task_a = next(t for t in snap["board"]["tasks"] if t["id"] == "A")
        info_a, _ = fixture.dev.inspect(task_a, snap["orders"]["A"], snap["live"]["A"], self.g.host.clock())
        self.assertEqual(info_a["steps"]["scope"]["state"], "rework")
        self.assertEqual(task_a["state"], "open")
        self.assertIn("F-009", tick["roadmap"]["remaining"])
        self.assertNotIn("D", {entry["id"] for entry in tick["roadmap"]["ready"]})

        with transaction(self.g.host.path) as db:
            done_rows = {
                tuple(r) for r in db.execute(
                    "SELECT request, run FROM gui_mandate_done WHERE scope=?",
                    (self.g.host.scope,),
                ).fetchall()
            }
        self.assertEqual(done_rows, {("C", run_c)})

    def test_mandate_done_recovers_after_rework_received_and_allows_dependency(self):
        from runtime import transaction

        mandate, op_by_key, run_a, run_c = self._prepare_ac_done_before_return(max_operations=4)
        op_a = op_by_key["A"]
        spec_attempt = next(
            a for a in self.case.data["live"]["A"]["snapshot"]["attempts"] if a["step"] == "spec"
        )
        spec_attempt["cause"] = "目的と期待が不一致"
        self.case.data["live"]["A"]["returns"] = {spec_attempt["id"]: "目的と期待が不一致"}
        self.case.save()

        # Return A -> stale done deleted, D held, A is open with scope in rework.
        tick_rework = next(self.loop(mandates=(mandate,)))
        self.assertEqual(self.new(tick_rework), {})
        with transaction(self.g.host.path) as db:
            done_rows = {
                tuple(r) for r in db.execute(
                    "SELECT request, run FROM gui_mandate_done WHERE scope=?",
                    (self.g.host.scope,),
                ).fetchall()
            }
        self.assertEqual(done_rows, {("C", run_c)})
        snap_rework = fixture.dev.snapshot(self.g.host)
        task_a_rework = next(t for t in snap_rework["board"]["tasks"] if t["id"] == "A")
        self.assertEqual(task_a_rework["state"], "open")
        info_a, _ = fixture.dev.inspect(
            task_a_rework, snap_rework["orders"]["A"], snap_rework["live"]["A"], self.g.host.clock()
        )
        self.assertEqual(info_a["steps"]["scope"]["state"], "rework")

        # Complete rework (scope + downstream steps) strictly after the return receipt.
        with transaction(self.g.host.path) as db:
            snap_after = fixture.dev.current(self.g.host, db)
        latest_stamp = max(
            a["received"] for a in snap_after["live"]["A"]["snapshot"]["attempts"]
            if a.get("received") is not None
        )
        snap_a = self.case.data["live"]["A"]["snapshot"]
        base_start = latest_stamp + 1
        for idx, step in enumerate(("scope", "spec", "red", "build", "test", "observe", "judge", "feedback")):
            start = base_start + idx * 3
            snap_a["attempts"].append(dict(
                plan=snap_a["plan"], run=snap_a["run"], id=f"rework-{idx}", step=step,
                start=start, delivered=start + 1, received=start + 2,
                delivered_version="v2", received_version="v2",
            ))
            snap_a["as_of"] = max(snap_a["as_of"], start + 2)
        self.case.save()

        # Next tick: A returns to done in SQLite overlay and D is reserved.
        tick_recovered = next(self.loop(mandates=(mandate,)))
        second = self.new(tick_recovered)
        self.assertEqual(len(second), 1)
        op_d = next(iter(second))
        self.assertEqual(op_d.split(":")[2], "D")
        snap_final = fixture.dev.snapshot(self.g.host)
        states = {t["id"]: t["state"] for t in snap_final["board"]["tasks"]}
        self.assertEqual(states["A"], "done")
        self.assertEqual(states["C"], "done")
        with transaction(self.g.host.path) as db:
            final_done_rows = {
                tuple(r) for r in db.execute(
                    "SELECT request, run FROM gui_mandate_done WHERE scope=?",
                    (self.g.host.scope,),
                ).fetchall()
            }
        self.assertEqual(final_done_rows, {("A", run_a), ("C", run_c)})

    def test_mandate_done_multiple_runs_isolated_when_one_returned(self):
        from runtime import transaction

        self.queue("A")
        r1 = self._bind_run("A", "iso-1")
        r2 = self._bind_run("A", "iso-2")
        all_steps = ("scope", "spec", "red", "build", "test", "observe", "judge", "feedback")
        with transaction(self.g.host.path) as db:
            supervisor._ensure_mandate_tables(db)
            db.executemany(
                "INSERT INTO gui_mandate_done(scope, request, run) VALUES(?, ?, ?)",
                [(self.g.host.scope, "A", r1), (self.g.host.scope, "A", r2)],
            )

        # Query r1 (all steps received, no return) -> done.
        self._bind_run("A", "iso-1")
        fixture.cases.receipts(self.case.data, *all_steps, key="A")
        self.case.save()
        control_r1 = fixture.dev.read(self.g.host.development_path())
        with transaction(self.g.host.path) as db:
            overlaid_r1 = fixture.dev.mandate_done_overlay(self.g.host, db, control_r1)
            projected_r1 = fixture.dev.current(self.g.host, db)
        self.assertEqual(next(t["state"] for t in overlaid_r1["tasks"] if t["id"] == "A"), "done")
        self.assertEqual(next(t["state"] for t in projected_r1["board"]["tasks"] if t["id"] == "A"), "done")

        # Query r2 (all steps received, then spec returned to scope) -> open, never overwritten to done.
        self._bind_run("A", "iso-2")
        fixture.cases.receipts(self.case.data, *all_steps, key="A")
        spec_attempt = next(
            a for a in self.case.data["live"]["A"]["snapshot"]["attempts"] if a["step"] == "spec"
        )
        spec_attempt["cause"] = "目的と期待が不一致"
        self.case.data["live"]["A"]["returns"] = {spec_attempt["id"]: "目的と期待が不一致"}
        self.case.save()
        control_r2 = fixture.dev.read(self.g.host.development_path())
        with transaction(self.g.host.path) as db:
            overlaid_r2 = fixture.dev.mandate_done_overlay(self.g.host, db, control_r2)
            projected_r2 = fixture.dev.current(self.g.host, db)
        self.assertEqual(next(t["state"] for t in overlaid_r2["tasks"] if t["id"] == "A"), "open")
        self.assertEqual(next(t["state"] for t in projected_r2["board"]["tasks"] if t["id"] == "A"), "open")

        # materialize_permits prunes r2 while keeping historical r1 intact.
        mandate = self.make_mandate(id="iso-clean", features=("F-009",), steps=("scope",), max_operations=1)
        supervisor.materialize_permits(self.g.host, (mandate,))
        with transaction(self.g.host.path) as db:
            remaining_runs = {
                r[0] for r in db.execute(
                    "SELECT run FROM gui_mandate_done WHERE scope=? AND request='A'",
                    (self.g.host.scope,),
                ).fetchall()
            }
        self.assertEqual(remaining_runs, {r1})

    def test_take_after_booking_blocks_when_dependency_feedback_removed_without_tick(self):
        from runtime import transaction

        mandate, _op_by_key, _run_a, _run_c = self._prepare_ac_done_before_return(max_operations=4)
        # Book D (phase="offered").
        tick_d = next(self.loop(mandates=(mandate,)))
        booked = self.new(tick_d)
        self.assertEqual(len(booked), 1)
        op_d, actor_d = next(iter(booked.items()))
        self.assertEqual(op_d.split(":")[2], "D")
        task_d = self._task_for_op(op_d)

        # Acknowledge the booked offer first so negative and control checks exercise session.start() directly.
        session = self.g.ui[actor_d]
        notice, = [n for n in session.listen() if n["operation"] == op_d and n["kind"] == "request"]
        self.assertEqual(session.ack(notice["seq"]), "acknowledged")

        # Remove A's trailing feedback receipt and save control JSON WITHOUT running another tick.
        attempts_a = self.case.data["live"]["A"]["snapshot"]["attempts"]
        self.assertEqual(attempts_a[-1]["step"], "feedback")
        removed_feedback = attempts_a.pop()
        self.case.save()

        # Negative case: starting D must be refused and SQLite job must not reach started.
        with self.assertRaises(ValueError):
            session.start(op_d, 1, task_d.target, "q1")
        with transaction(self.g.host.path) as db:
            raw_job, = db.execute(
                "SELECT data FROM gui_jobs WHERE scope=? AND operation=? AND generation=1",
                (self.g.host.scope, op_d),
            ).fetchone()
        job_after_reject = json.loads(raw_job)
        self.assertNotEqual(job_after_reject["phase"], "started")
        self.assertNotIn("started", job_after_reject)

        # Control case: restoring A's feedback allows D to start cleanly without another tick.
        attempts_a.append(removed_feedback)
        self.case.save()
        started = session.start(op_d, 1, task_d.target, "q1")
        self.assertTrue(started["start"])
        with transaction(self.g.host.path) as db:
            raw_job_ok, = db.execute(
                "SELECT data FROM gui_jobs WHERE scope=? AND operation=? AND generation=1",
                (self.g.host.scope, op_d),
            ).fetchone()
        job_after_start = json.loads(raw_job_ok)
        self.assertEqual(job_after_start["phase"], "started")
        self.assertIn("started", job_after_start)

    def _inject_control_json_mandate_grant(self, path, mandate, key, step="scope"):
        external = json.loads(path.read_text(encoding="utf-8"))
        live = external["live"][key]
        snap = live["snapshot"]
        order = external["orders"][key]
        target_sha = fixture.dev.target(order, live)
        round_index = sum(
            1 for a in snap["attempts"]
            if (a["plan"], a["run"], a["step"]) == (snap["plan"], snap["run"], step)
            and a.get("received") is not None
        )
        digest = hashlib.sha256(json.dumps(
            [mandate.id, key, snap["run"], step, target_sha, round_index],
            separators=(",", ":"),
        ).encode("utf-8")).hexdigest()[:16]
        op = f"mandate:{mandate.id}:{key}:{step}:{digest}"
        live["grants"][step] = {
            "operation": op,
            "question": mandate.question,
            "workers": list(mandate.workers),
        }
        tmp = path.with_name(path.name + ".ext_tmp")
        tmp.write_text(json.dumps(external, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
        return op

    def test_materialize_rechecks_fresh_control_json_mandate_grants_inside_transaction(self):
        import runtime

        self._setup_roadmap_five_tasks()
        mandate = self.make_mandate(
            id="race-ctrl",
            features=("F-009", "F-019"),
            steps=("scope",),
            max_operations=1,
        )
        orig_tx = runtime.transaction
        injected_op = None

        def inject_before_tx(path, *args, **kwargs):
            nonlocal injected_op
            if injected_op is None:
                injected_op = self._inject_control_json_mandate_grant(
                    self.g.host.development_path(), mandate, "C", "scope"
                )
            return orig_tx(path, *args, **kwargs)

        with patch.object(runtime, "transaction", side_effect=inject_before_tx):
            auto, mandated = supervisor.materialize_permits(self.g.host, (mandate,))

        self.assertIsNotNone(injected_op)
        self.assertEqual(auto, {})
        self.assertEqual(mandated, {})
        self.assertFalse(any(op.startswith(f"mandate:{mandate.id}:A:") for op in auto))

        snap = fixture.dev.snapshot(self.g.host)
        prefix = f"mandate:{mandate.id}:"
        mandate_grants = [
            (key, step, grant["operation"])
            for key, step, grant in fixture.dev.granted(snap)
            if grant.get("operation", "").startswith(prefix)
        ]
        self.assertEqual(mandate_grants, [("C", "scope", injected_op)])

        offered = supervisor.offers(self.g.host, auto, _mandated_ops=mandated)
        self.assertFalse(any(op.startswith(f"mandate:{mandate.id}:A:") for op in offered))
        self.assertFalse(self.g.source.active())

    def test_offers_and_verify_reject_when_fresh_control_json_exceeds_mandate_cap(self):
        # (a) offers() rejects A with "mandate operation limit exceeded" when C appears in control JSON.
        self._setup_roadmap_five_tasks()
        mandate = self.make_mandate(
            id="cap-ctrl-offers",
            features=("F-009", "F-019"),
            steps=("scope",),
            max_operations=1,
        )
        auto, mandated = supervisor.materialize_permits(self.g.host, (mandate,))
        self.assertEqual(len(auto), 1)
        op_a = next(iter(auto))
        self.assertEqual(op_a.split(":")[2], "A")

        self._inject_control_json_mandate_grant(
            self.g.host.development_path(), mandate, "C", "scope"
        )
        offered = supervisor.offers(self.g.host, auto, _mandated_ops=mandated)
        self.assertEqual(offered[op_a], "mandate operation limit exceeded")

        # (b) verify() returns False and books nothing when C appears in control JSON after offers().
        self.case.data["live"]["C"]["grants"] = {}
        self.case.save()
        mandate2 = self.make_mandate(
            id="cap-ctrl-verify",
            features=("F-009", "F-019"),
            steps=("scope",),
            max_operations=1,
        )
        # Clear previous grant row for clean cap-ctrl-verify check with max_operations=1.
        from runtime import transaction
        with transaction(self.g.host.path) as db:
            db.execute("DELETE FROM gui_mandate_grants WHERE scope=?", (self.g.host.scope,))

        host = self.g.reopen()
        injected_for_verify = False

        def inject_before_verify(job):
            nonlocal injected_for_verify
            if not injected_for_verify:
                injected_for_verify = True
                self._inject_control_json_mandate_grant(
                    host.development_path(), mandate2, "C", "scope"
                )
            return True

        with patch.object(host, "verify", side_effect=inject_before_verify) as verified:
            result = next(supervisor.serve(host, self.g.source.peer, self.permits, self.stop,
                                           interval=1, mandates=(mandate2,)))
        self.assertTrue(verified.called)
        self.assertTrue(injected_for_verify)
        self.assertEqual(self.new(result), {})
        self.assertFalse(self.g.source.active())

    def test_explicit_grant_same_operation_narrowing_workers_blocks_mandate_booking(self):
        # Codex boundary: an explicit grant with the same operation ID but narrower workers
        # atomically replaces control JSON right after host.verify(job) returns True.
        self._setup_roadmap_five_tasks()
        mandate = self.make_mandate(
            id="narrow-explicit",
            features=("F-009", "F-019"),
            steps=("scope",),
            max_operations=1,
        )
        host = self.g.reopen()
        original_verify = host.verify
        injected = False

        def wrap_verify(job):
            nonlocal injected
            ok = original_verify(job)
            if ok and not injected:
                injected = True
                dev_path = host.development_path()
                raw = json.loads(dev_path.read_text(encoding="utf-8"))
                raw["live"]["A"]["grants"]["scope"] = {
                    "operation": job["operation"],
                    "question": "q1",
                    "workers": ["claude"],
                }
                tmp = dev_path.with_name(dev_path.name + ".tmp-narrow")
                tmp.write_text(json.dumps(raw, sort_keys=True), encoding="utf-8")
                os.replace(tmp, dev_path)
            return ok

        with patch.object(host, "verify", side_effect=wrap_verify):
            result = next(supervisor.serve(host, self.g.source.peer, self.permits, self.stop,
                                           interval=1, mandates=(mandate,)))
        self.assertTrue(injected)
        self.assertEqual(self.new(result), {})
        self.assertFalse(self.g.source.active())
        with fixture.gui.transaction(self.g.path) as db:
            rows = db.execute("SELECT COUNT(*) FROM gui_jobs WHERE scope=?", (self.g.host.scope,)).fetchone()[0]
        self.assertEqual(rows, 0)

        # offers() also refuses the mandate offer when an explicit grant is present on disk.
        auto, mandated = supervisor.materialize_permits(self.g.host, (mandate,))
        self.assertEqual(auto, {})
        # Even if a stale auto Permit is supplied to offers(), explicit grant supersedes it.
        op_a = fixture.dev.granted(fixture.dev.snapshot(self.g.host))[0][2]["operation"]
        stale_permit = supervisor.Permit("A", self.case.data["live"]["A"]["snapshot"]["run"], "scope", "q1", 400, ())
        offered = supervisor.offers(self.g.host, {op_a: stale_permit}, _mandated_ops={op_a: mandate})
        self.assertEqual(offered[op_a], "explicit grant supersedes mandate")

    def test_mandate_done_overlay_does_not_transfer_done_across_mismatched_control_run(self):
        # Codex boundary: mandate_done_overlay(host, db, old_control) must not transfer
        # done from a different current run on disk onto old_control's board.
        from runtime import transaction

        self.queue("A")
        all_steps = ("scope", "spec", "red", "build", "test", "observe", "judge", "feedback")
        task_a = next(t for t in self.case.data["board"]["tasks"] if t["id"] == "A")
        task_a["feature"] = "F-009"
        r_done = self._bind_run("A", "overlay-f009")
        fixture.cases.receipts(self.case.data, *all_steps, key="A")
        self.case.save()
        done_bytes = self.g.host.development_path().read_bytes()
        control_f009 = fixture.dev.read(self.g.host.development_path())

        with transaction(self.g.host.path) as db:
            supervisor._ensure_mandate_tables(db)
            db.execute(
                "INSERT INTO gui_mandate_done(scope, request, run) VALUES(?, ?, ?)",
                (self.g.host.scope, "A", r_done),
            )

        # Switch A to F-008 with a new run and empty attempts, and read old_control.
        task_a["feature"] = "F-008"
        r_other = self._bind_run("A", "overlay-f008")
        self.assertNotEqual(r_other, r_done)
        self.case.data["live"]["A"]["snapshot"]["attempts"] = []
        self.case.save()
        control_f008 = fixture.dev.read(self.g.host.development_path())

        with transaction(self.g.host.path) as db:
            before = fixture.dev.mandate_done_overlay(self.g.host, db, control_f008)
        self.assertEqual(next(t["state"] for t in before["tasks"] if t["id"] == "A"), "open")

        # Restore completed F-009 on disk right before DB read; old control_f008 must stay open.
        self.g.host.development_path().write_bytes(done_bytes)
        with transaction(self.g.host.path) as db:
            after_mismatch = fixture.dev.mandate_done_overlay(self.g.host, db, control_f008)
            after_match = fixture.dev.mandate_done_overlay(self.g.host, db, control_f009)
        self.assertEqual(next(t["state"] for t in after_mismatch["tasks"] if t["id"] == "A"), "open")
        self.assertEqual(next(t["state"] for t in after_match["tasks"] if t["id"] == "A"), "done")

    def test_route_approval_expired_at_grant_lock_leaves_no_permit_or_row(self):
        import runtime
        from runtime import transaction

        # Case 1: only route expires while waiting for the write lock -> no permit, no DB row.
        self._setup_roadmap_five_tasks()
        host = self.g.host
        original_lock = runtime.lock_step
        now = 11
        changed = False
        mandate = self.make_mandate(
            id="route-exp-all",
            features=("F-009",),
            steps=("scope",),
            workers=("ag", "claude"),
            routes=(self.make_route_grant("ag", approved_until=20),),
        )

        def expire_at_lock(db, *args, **kwargs):
            nonlocal now, changed
            result = original_lock(db, *args, **kwargs)
            if permit_candidate.called and not changed:
                changed = True
                now = 20
            return result

        with patch.object(host, "clock", side_effect=lambda: now), \
                patch.object(supervisor, "Permit", wraps=supervisor.Permit) as permit_candidate, \
                patch.object(runtime, "lock_step", expire_at_lock):
            permits, mandated = supervisor.materialize_permits(host, (mandate,))

        self.assertTrue(changed)
        self.assertEqual((permits, mandated), ({}, {}))
        with transaction(host.path) as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gui_mandate_grants'"
            ).fetchone()
            rows = db.execute(
                "SELECT request FROM gui_mandate_grants WHERE scope=?", (host.scope,)
            ).fetchall() if exists else []
        self.assertEqual(rows, [])

        # Case 2: one of two routes expires at lock -> expired route dropped, valid route kept.
        now = 11
        changed = False
        mandate_partial = self.make_mandate(
            id="route-exp-part",
            features=("F-009",),
            steps=("scope",),
            workers=("ag", "claude"),
            routes=(
                self.make_route_grant("ag", approved_until=20),
                self.make_route_grant("claude", approved_until=400),
            ),
        )
        with patch.object(host, "clock", side_effect=lambda: now), \
                patch.object(supervisor, "Permit", wraps=supervisor.Permit) as permit_candidate, \
                patch.object(runtime, "lock_step", expire_at_lock):
            permits_part, _ = supervisor.materialize_permits(host, (mandate_partial,))

        self.assertTrue(changed)
        self.assertEqual(len(permits_part), 1)
        permit = next(iter(permits_part.values()))
        self.assertEqual([peer.actor for peer, _ in permit.routes], ["claude"])
        with transaction(host.path) as db:
            grant_json, = db.execute(
                "SELECT grant_json FROM gui_mandate_grants WHERE scope=? AND request='A'",
                (host.scope,),
            ).fetchone()
        self.assertEqual(json.loads(grant_json)["workers"], ["claude"])

    def test_request_disabled_or_shortened_at_grant_lock_leaves_no_permit_or_row(self):
        import runtime
        from runtime import transaction

        def rewrite_live_a(path, update):
            raw = json.loads(path.read_text(encoding="utf-8"))
            update(raw["live"]["A"])
            tmp = path.with_name(path.name + ".tmp-lock")
            tmp.write_text(json.dumps(raw, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, path)

        self._setup_roadmap_five_tasks()
        host = self.g.host
        original_live_a = json.loads(json.dumps(self.case.data["live"]["A"]))
        original_lock = runtime.lock_step
        for change in ("disabled", "invalid_reason", "expired"):
            with self.subTest(change=change):
                self.case.data["live"]["A"] = json.loads(json.dumps(original_live_a))
                self.case.save()
                mandate = self.make_mandate(id=f"m-req-{change}", features=("F-009",), steps=("scope",))
                changed = False

                def acquire(db, *args, **kwargs):
                    nonlocal changed
                    result = original_lock(db, *args, **kwargs)
                    if permit_candidate.called and not changed:
                        changed = True
                        if change == "disabled":
                            rewrite_live_a(host.development_path(), lambda live: live.update(enabled=False))
                        elif change == "invalid_reason":
                            rewrite_live_a(host.development_path(),
                                           lambda live: live.update(invalid_reason="stopped"))
                        else:
                            rewrite_live_a(host.development_path(), lambda live: live.update(expires=11))
                    return result

                with patch.object(host, "clock", return_value=11), \
                        patch.object(supervisor, "Permit", wraps=supervisor.Permit) as permit_candidate, \
                        patch.object(runtime, "lock_step", acquire):
                    result = supervisor.materialize_permits(host, (mandate,))

                self.assertTrue(changed)
                self.assertEqual(result, ({}, {}))
                with transaction(host.path) as db:
                    exists = db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gui_mandate_grants'"
                    ).fetchone()
                    rows = db.execute(
                        "SELECT request FROM gui_mandate_grants WHERE scope=?", (host.scope,)
                    ).fetchall() if exists else []
                self.assertEqual(rows, [])

        # Shortened but still active: keep grant and tighten the permit deadline.
        self.case.data["live"]["A"] = json.loads(json.dumps(original_live_a))
        self.case.save()
        mandate_short = self.make_mandate(id="m-req-short", features=("F-009",), steps=("scope",))
        changed = False

        def shorten_at_lock(db, *args, **kwargs):
            nonlocal changed
            result = original_lock(db, *args, **kwargs)
            if permit_candidate.called and not changed:
                changed = True
                rewrite_live_a(host.development_path(), lambda live: live.update(expires=150))
            return result

        with patch.object(host, "clock", return_value=11), \
                patch.object(supervisor, "Permit", wraps=supervisor.Permit) as permit_candidate, \
                patch.object(runtime, "lock_step", shorten_at_lock):
            permits_short, _ = supervisor.materialize_permits(host, (mandate_short,))

        self.assertTrue(changed)
        self.assertEqual([permit.deadline for permit in permits_short.values()], [150])

    def test_mandate_replaced_with_valid_same_id_at_grant_lock_leaves_no_permit_or_row(self):
        import runtime
        from runtime import transaction

        self._setup_roadmap_five_tasks()
        host = self.g.host
        mandates = [self.make_mandate(id="m-replace-valid", features=("F-009",), steps=("scope",))]
        original_lock = runtime.lock_step
        changed = False

        def replace_at_lock(db, *args, **kwargs):
            nonlocal changed
            result = original_lock(db, *args, **kwargs)
            if permit_candidate.called and not changed:
                changed = True
                mandates[0] = replace(mandates[0], question="changed")
            return result

        with patch.object(supervisor, "Permit", wraps=supervisor.Permit) as permit_candidate, \
                patch.object(runtime, "lock_step", replace_at_lock):
            result = supervisor.materialize_permits(host, mandates)

        self.assertTrue(changed)
        self.assertEqual(result, ({}, {}))
        with transaction(host.path) as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gui_mandate_grants'"
            ).fetchone()
            rows = db.execute(
                "SELECT request FROM gui_mandate_grants WHERE scope=?", (host.scope,)
            ).fetchall() if exists else []
        self.assertEqual(rows, [])

    def test_valid_duplicate_added_during_revocation_recheck_blocks_grant(self):
        from runtime import transaction

        self._setup_roadmap_five_tasks()
        host = self.g.host
        calls = []

        def check():
            calls.append(True)
            if len(calls) == 2:
                mandates.append(replace(mandates[0], question="duplicate-active"))
            return False

        mandates = [self.make_mandate(id="m-dup-valid", is_revoked=check)]
        with transaction(host.path) as db:
            supervisor._ensure_mandate_tables(db)
        result = supervisor.materialize_permits(host, mandates)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result, ({}, {}))
        with transaction(host.path) as db:
            self.assertIsNone(db.execute(
                "SELECT 1 FROM gui_mandate_grants WHERE scope=?", (host.scope,)
            ).fetchone())

    def test_route_approval_deadline_seen_with_done_row_survives_clock_rollback(self):
        from runtime import transaction

        self._setup_roadmap_five_tasks()
        host = self.g.host
        mandates = (
            self.make_mandate(
                id="m-route-rb-a",
                features=("F-009",),
                expires=400,
                routes=(self.make_route_grant("ag", approved_until=20),),
            ),
            self.make_mandate(
                id="m-route-rb-c",
                features=("F-019",),
                expires=400,
                routes=(self.make_route_grant("claude", approved_until=21),),
            ),
        )
        with transaction(host.path) as db:
            supervisor._ensure_mandate_tables(db)
            db.execute("INSERT INTO gui_mandate_done(scope, request, run) VALUES(?, ?, ?)",
                       (host.scope, "A", "previous-run"))
        # Three reads precede the transaction. Inside the transaction only current() sees 20.
        with patch.object(host, "clock", side_effect=(11, 11, 11, 20, 19, 19)):
            permits, _ = supervisor.materialize_permits(host, mandates)
        self.assertEqual(len(permits), 1)
        self.assertEqual(next(iter(permits.values())).request, "C")
        with transaction(host.path) as db:
            rows = db.execute(
                "SELECT request FROM gui_mandate_grants WHERE scope=?", (host.scope,)
            ).fetchall()
        self.assertEqual([row[0] for row in rows], ["C"])


if __name__ == "__main__":
    unittest.main()
