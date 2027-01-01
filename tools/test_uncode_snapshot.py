"""Synthetic GUI ledger to the real UNCODE page. Needs Node.js, no browser, network or account."""
from contextlib import closing, redirect_stderr
from dataclasses import replace
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

import test_development_gui as development
from test_development_gui import gui

with patch("sys.path", [str(Path(gui.__file__).parent), *__import__("sys").path]):
    import supervised
    import uncode_snapshot as bridge
from allowance import Reading
from gui_relay import ReceiptDelegation, Session, Supervisor, Transfer
from runtime import transaction

ROOT = Path(__file__).resolve().parents[1]
IDS = gui.TASK.tenant, gui.TASK.contract
PROJECT = gui.TASK.project
# The real reader and page in one process. test_command also runs the two commands of the README.
READ = """import {readFileSync} from "node:fs"; import {readBoard, render} from "./uncode/view.mjs";
const board = readBoard(JSON.parse(readFileSync(0, "utf8")));
console.log(JSON.stringify([board.rows, render(board)]));"""


def node(*args, **kw):
    return subprocess.run(["node", *args], cwd=ROOT, check=True, capture_output=True, **kw).stdout


class Page(unittest.TestCase):
    """Shared steps. It has no test of its own."""
    def relay(self):
        g = gui.Relay()
        self.addCleanup(g.doCleanups)
        g.setUp()
        return g

    def snap(self, g, *projects, now=None):
        before = sha256(g.path.read_bytes()).digest(), sorted(p.name for p in g.path.parent.iterdir())
        data = bridge.snapshot(g.path, *IDS, projects or (PROJECT,), "pc-1",
                               clock=lambda: g.now if now is None else now)
        self.assertEqual((sha256(g.path.read_bytes()).digest(),
                          sorted(p.name for p in g.path.parent.iterdir())), before)
        return data

    def page(self, g, *projects, **kw):
        """Rows by title and the list part of each row in the HTML."""
        source = json.dumps(self.snap(g, *projects, **kw)).encode()
        rows, text = json.loads(node("--input-type=module", "-e", READ, input=source))
        rows = {r["title"]: r for r in rows}
        shown = {title: text.split(f'id="row-{row["key"]}"')[1].split("</li>")[0] for title, row in rows.items()}
        return rows, shown, text


class Steps(Page):
    """Shared steps on one relay. It has no test of its own either."""
    def setUp(self):
        self.g = self.relay()

    def offer(self, op, **kw):
        task = gui.task_for(op)
        until = kw.pop("deadline", None)
        brief = replace(gui.BRIEF, request=op, remaining=op)
        self.g.offer(task, brief=replace(brief, deadline=until) if until else brief, **kw)
        return task

    def submit(self, op):
        task = self.offer(op)
        run = self.g.take("ag", task)
        self.g.ui["ag"].report(op, 1, run, "done", "proof")
        return run

    def confirm(self, op):
        run = self.submit(op)
        self.g.host.confirm(op, 1, target="tree1", run=run, evidence="proof", observed=("ag", "gemini"),
                            decision="done", actuals={replace(gui.WEEK, source="ag"): 2})
        return run

    def stop(self, op):
        run = self.g.take("ag", self.offer(op))
        self.g.host.record_stop(op, 1, target="tree1", run=run, observed=("ag", "gemini"), reason="limit",
                                evidence="sealed", checkpoint="tree1", remaining=op + "-rest", contributors=(),
                                actuals={replace(gui.WEEK, source="ag"): 1}, terminated=True,
                                children_terminated=True, edits_saved=True)

    def run_main(self, ledger, *projects, output=None):
        output = output or self.g.path.with_name("out.json")
        error = io.StringIO()
        with redirect_stderr(error), patch.object(bridge, "now_ms", lambda: 11):
            code = bridge.main([str(ledger), str(output), *IDS, *(projects or (PROJECT,)), "--environment", "pc-1"])
        return code, error.getvalue(), output


class Work(Steps):
    def test_phases_without_a_name_for_the_next_step(self):
        self.offer("prepared", defer=True)
        self.offer("offered")
        ag = self.g.ui["ag"]
        self.offer("acknowledged")
        ag.ack(next(n["seq"] for n in ag.listen() if n["operation"] == "acknowledged"))
        self.g.take("ag", self.offer("started"))
        self.submit("submitted")
        run = self.confirm("confirmed")
        self.g.source.receive("received", 1, self.confirm("received"), "proof")
        self.stop("stopped")
        rows, shown, text = self.page(self.g)
        self.assertEqual({k: (r["state"], r["next"]) for k, r in rows.items()}, {
            "prepared": ("queued", None), "offered": ("queued", None), "acknowledged": ("assigned", None),
            "started": ("running", None), "submitted": ("reconciling", None), "confirmed": ("completed", None),
            "received": ("completed", None), "stopped": ("stopped", None)})
        self.assertNotIn("担当なし", text)
        for op in rows:
            self.assertIn('次の担当 <span class="badge missing">不明<', shown[op])
        for op, label in (("offered", "待機中"), ("started", "実行中"), ("stopped", "停止済み")):
            self.assertIn(label, shown[op])
        self.assertEqual(rows["confirmed"]["run"], run)
        self.assertEqual(rows["stopped"]["stop"], dict(reason="limit", resume="handoff", confirmed=True))
        self.assertTrue(all(r["fresh"] and r["worker"] == "ag" for r in rows.values()))
        # A receipt without the version in force is neither current nor outdated.
        self.assertEqual({k for k, r in rows.items() if r["accepted"] is None}, {"received"})
        self.assertEqual({r["accepted"] for k, r in rows.items() if k != "received"}, {"none"})
        # The ledger never records a question to a person. It must not read as "no reply needed".
        self.assertEqual({(r["question"], r["reply"], r["model"], r["usage"]) for r in rows.values()},
                         {(None, None, None, None)})
        self.assertIn("自分の回答が必要 不明 8件", text)

    def test_run_in_progress_is_only_as_fresh_as_its_start(self):
        self.g.take("ag", self.offer("started"))
        self.offer("offered")
        rows, shown, _ = self.page(self.g, now=609)
        self.assertEqual({r["connection"] for r in rows.values()}, {"connected"})
        self.assertEqual(rows["started"]["observed_at"], "1970-01-01T00:00:00.011Z")
        self.assertEqual(self.snap(self.g)["stale_after_seconds"], 900)
        rows, shown, _ = self.page(self.g, now=11 + 900_001)
        self.assertIn("観測が古く", shown["started"])
        self.assertEqual(rows["started"]["connection"], "disconnected")

    def reach(self, phase):
        """Work in this phase, and the real operation that the next person has to do."""
        g, ag = self.g, self.g.ui["ag"]
        notice = lambda: next(n["seq"] for n in ag.listen() if n["operation"] == phase)
        if phase == "prepared":
            self.offer(phase, defer=True)
            return "codex", lambda who: who.send(phase, 1)
        if phase in ("offered", "acknowledged"):
            self.offer(phase)
            seq = notice()
            if phase == "offered":
                return "ag", lambda who: who.ack(seq)
            ag.ack(seq)
            return "ag", lambda who: who.start(phase, 1, "tree1", gui.BRIEF.question)
        if phase == "started":
            run = g.take("ag", self.offer(phase))
            return "ag", lambda who: who.report(phase, 1, run, "done", "proof")
        run = self.confirm(phase)
        return "codex", lambda who: who.receive(phase, 1, run, "proof")

    def test_lost_connection_is_shown_and_never_read_as_nobody(self):
        for phase in ("prepared", "offered", "acknowledged", "started", "confirmed"):
            for actor in ("codex", "ag"):
                for change in ("same", "revoked", "replaced"):
                    with self.subTest(phase, actor=actor, change=change):
                        self.g = g = self.relay()
                        name, act = self.reach(phase)
                        if change == "revoked":
                            g.host.revoke(g.ui[actor].peer)
                        elif change == "replaced":
                            g.ui[actor] = g.host.bind(gui.Peer(actor, 2), gui.candidate(actor, gui.TASK).route,
                                                      gui.ACTORS[actor][1], 610)
                        row, = self.snap(g)["sessions"]
                        lost = actor == "ag" and change != "same"
                        self.assertEqual((row["next"], row["connection"]),
                                         (None, "disconnected" if lost else "connected"))
                        if lost and name == "ag":
                            with self.assertRaisesRegex(ValueError, "inactive connection|not assigned"):
                                act(g.ui[name])

    def test_work_without_its_worker_can_go_on_by_a_switch_or_a_new_connection(self):
        """Why a lost connection is no proof that nobody can act."""
        for phase in ("prepared", "offered", "acknowledged"):
            with self.subTest(phase):
                self.g = g = self.relay()
                self.reach(phase)
                g.host.revoke(g.ui["ag"].peer)
                self.assertIsNone(self.who())
                self.assertNotIn("担当なし", self.page(g)[2])
                g.offer(gui.task_for(phase), "claude", replace(gui.BRIEF, request=phase, remaining=phase),
                        switch=Transfer(1, "limit", "unused", "rest"))
                row, = self.snap(g)["sessions"]
                self.assertEqual((row["worker"], row["connection"]), ("claude", "connected"))
        self.g = g = self.relay()
        run = g.take("ag", self.offer("started"))
        g.host.revoke(g.ui["ag"].peer)
        self.assertIsNone(self.who())
        again = gui.Peer("ag", 2)
        g.host.bind(again, gui.candidate("ag", gui.TASK).route, gui.ACTORS["ag"][1], 610)
        g.host.reconnect(again, "started", 1, run, evidence="same-run")
        self.assertEqual(self.snap(g)["sessions"][0]["connection"], "connected")
        Session(g.host, again).report("started", 1, run, "done", "proof")

    def test_next_is_unknown_when_the_evidence_no_longer_holds(self):
        """Nothing in the ledger changes, so neither a name nor "unassigned" would be right."""
        for phase in ("prepared", "offered", "acknowledged", "started", "confirmed"):
            with self.subTest(phase):
                self.g = g = self.relay()
                name, act = self.reach(phase)
                g.current = False
                with self.assertRaisesRegex(ValueError, "changed evidence or authority"):
                    act(g.ui[name])
                row, = self.snap(g)["sessions"]
                self.assertEqual((row["next"], row["connection"]), (None, "connected"))
                g.current = True
                act(g.ui[name])

    def test_next_is_unknown_while_the_budget_is_blocked(self):
        name, act = self.reach("acknowledged")
        week = replace(gui.WEEK, source="ag")
        self.g.host.ledger.observe(week, Reading(11, 650, 0, blocked=True))
        with self.assertRaisesRegex(ValueError, "not ready"):
            act(self.g.ui[name])
        self.assertIsNone(self.who())
        self.g.now = 12
        self.g.host.ledger.observe(week, Reading(12, 650, 60))
        act(self.g.ui[name])

    def review(self, phase):
        """A review by claude in this phase, and the real operation that comes next."""
        g, claude, task = self.g, self.g.ui["claude"], gui.task_for("judge", "review")
        g.offer(task, "claude", replace(gui.BRIEF, request="judge", remaining="judge"),
                contributors=(("ag", "gemini"),), defer=phase == "prepared")
        if phase == "prepared":
            return lambda: g.source.send("judge", 1)
        if phase != "confirmed":
            seq = next(n["seq"] for n in claude.listen() if n["operation"] == "judge")
            if phase == "offered":
                return lambda: claude.ack(seq)
            claude.ack(seq)
            return lambda: claude.start("judge", 1, "tree1", gui.BRIEF.question)
        run = g.take("claude", task)
        claude.report("judge", 1, run, "pass", "proof")
        g.host.confirm("judge", 1, target="tree1", run=run, evidence="proof", observed=("claude", "claude"),
                       decision="pass", actuals={replace(gui.WEEK, source="claude"): 2}, blind=True,
                       contributors=(("ag", "gemini"),))
        return lambda: g.source.receive("judge", 1, run, "proof")

    def test_next_is_unknown_when_the_reviewer_is_no_longer_independent(self):
        for phase in ("prepared", "offered", "acknowledged", "confirmed"):
            for related, refusal in ((None, None), ("open", "unconfirmed-authors"),
                                     ("received", "reviewer not independent")):
                with self.subTest(phase, related=related):
                    self.g = g = self.relay()
                    act = self.review(phase)
                    if related:  # The reviewer then works on the version under review.
                        task = gui.task_for("change")
                        g.offer(task, "claude", replace(gui.BRIEF, request="change", remaining="change"))
                        if related == "open":
                            g.take("claude", task)
                        else:
                            g.complete("claude", task, "done", contributors=())
                    rows = {r["title"]: r["next"] for r in self.snap(g)["sessions"]}
                    self.assertEqual(rows, dict.fromkeys(rows))
                    if refusal:
                        with self.assertRaisesRegex(ValueError, refusal):
                            act()
                    else:
                        act()

    def test_connection_ends_with_the_lease(self):
        for actor in ("codex", "ag"):  # Here the lease ends before the deadline of the work.
            self.g.host.bind(gui.Peer(actor, 2), gui.candidate(actor, gui.TASK).route, gui.ACTORS[actor][1], 300)
            self.g.ui[actor] = Session(self.g.host, gui.Peer(actor, 2))
        self.g.source = self.g.ui["codex"]
        for phase in ("prepared", "offered", "acknowledged", "started", "confirmed"):
            self.reach(phase)
        for now, live in ((299, True), (300, False)):
            for row in self.snap(self.g, now=now)["sessions"]:
                self.assertEqual((row["next"], row["connection"]),
                                 (None, "connected" if live else "disconnected"), row["title"])

    def test_connection_is_the_workers_in_every_phase(self):
        for phase in ("prepared", "offered", "acknowledged", "started", "confirmed"):
            self.reach(phase)
        self.submit("submitted")
        self.stop("stopped")
        self.g.source.receive("received", 1, self.confirm("received"), "proof")
        task = self.offer("expired", deadline=20)
        self.g.now = 20
        self.g.host.expire(task.operation, 1, unused_proof="unused")
        self.assertEqual({r["connection"] for r in self.snap(self.g)["sessions"]}, {"connected"})
        self.g.host.revoke(self.g.ui["ag"].peer)
        rows, shown, text = self.page(self.g)
        self.assertEqual((len(rows), {r["connection"] for r in rows.values()}), (9, {"disconnected"}))
        # Once the work has ended, it no longer depends on that connection. Until then no value counts as current.
        self.assertIn("検収 <span class=\"badge idle\">未検収<", shown["confirmed"])
        self.assertIn("検収 <span class=\"badge missing\">不明（最終観測時は「未検収」）", shown["offered"])
        self.assertNotIn("担当なし", text)
        self.assertEqual(text.count("<dt>接続</dt><dd><span class=\"badge wait\">切断<"), 9)
        with closing(sqlite3.connect(self.g.path)) as db, db:
            db.execute("DELETE FROM gui_peers WHERE actor='ag'")
        rows, _, text = self.page(self.g)
        self.assertEqual({r["connection"] for r in rows.values()}, {None})
        self.assertEqual({r["next"] for r in rows.values()}, {None})
        self.assertEqual(text.count("<dt>接続</dt><dd><span class=\"badge missing\">未取得<"), 9)

    def test_unstarted_work_past_its_deadline(self):
        self.offer("prepared", defer=True)
        self.offer("one")
        self.offer("acknowledged")
        ag = self.g.ui["ag"]
        ag.ack(next(n["seq"] for n in ag.listen() if n["operation"] == "acknowledged"))
        rows = self.page(self.g, now=599)[0]
        self.assertEqual({k: (r["state"], r["stop"]) for k, r in rows.items()},
                         dict(prepared=("queued", None), one=("queued", None), acknowledged=("assigned", None)))
        self.g.now = 600
        for row in self.page(self.g)[0].values():
            self.assertEqual((row["state"], row["next"], row["stop"]),
                             ("reconciling", None, dict(reason="expired-unsettled", resume=None)))
        self.g.host.revoke(ag.peer)  # The host still has to check whether it was used.
        self.assertEqual([r["next"] for r in self.snap(self.g)["sessions"]], [None] * 3)
        self.g.host.expire("one", 1, unused_proof="unused")
        rows, shown, text = self.page(self.g)
        self.assertEqual((rows["one"]["worker"], rows["one"]["next"]), (None, None))
        detail = text.split(f'id="run-{rows["one"]["key"]}"')[1].split("</article>")[0]
        for part in (shown["one"], detail):
            self.assertIn('badge wait">期限切れ・未着手<', part)
            self.assertNotIn("未対応の値", part)
        self.assertNotIn("担当なし", text)

    def seal(self, *rows):
        """Records of refusals, as a relay that keeps them across a clock change writes them."""
        with closing(sqlite3.connect(self.g.path)) as db, db:
            db.execute("DROP TABLE IF EXISTS gui_job_seals")
            db.execute("""CREATE TABLE gui_job_seals(scope TEXT NOT NULL, operation TEXT NOT NULL,
                generation INTEGER NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL, min_next INTEGER NOT NULL,
                PRIMARY KEY(scope,operation,generation,kind,subject))""")
            db.executemany("INSERT INTO gui_job_seals VALUES(?,?,?,?,?,0)", rows)

    def test_recorded_refusal_outlasts_a_clock_that_went_back(self):
        unstarted = "prepared", "offered", "acknowledged"
        for op in (*unstarted, "started", "confirmed"):
            self.reach(op)
        scope, ops = self.g.host.scope, (*unstarted, "started", "confirmed")
        rows = lambda: {r["title"]: r for r in self.snap(self.g)["sessions"]}
        plain = rows()
        self.assertEqual([r["next"] for r in plain.values()], [None] * 5)
        for other in ([], [("other", 1, "start", "expires")], [(scope, 2, "start", "expires")],
                      [(scope, 1, kind, "expires") for kind in ("live", "peer", "reading")],
                      [(scope, 1, "start", "unknown")]):
            with self.subTest(other):
                self.seal(*((s, op, *rest) for op in ops for s, *rest in other))
                self.assertEqual(rows(), plain)
        for subject, ended in (("expires", unstarted), ("worker", ops), ("window", ())):
            with self.subTest(subject):
                self.seal(*((scope, op, 1, "start", subject) for op in ops))
                late = dict(state="reconciling", stop=dict(reason="expired-unsettled", resume=None))
                changed = late if subject == "expires" else dict(connection="disconnected")
                self.assertEqual(rows(), {op: {**r, **changed} if op in ended else r for op, r in plain.items()})
                self.seal((scope, "offered", 1, "start", subject))  # It says nothing about its neighbours.
                self.assertEqual({k: r for k, r in rows().items() if k != "offered"},
                                 {k: r for k, r in plain.items() if k != "offered"})
        self.seal((scope, "offered", 1, "start", "expires"))
        _, shown, _ = self.page(self.g)
        self.assertIn("照合中", shown["offered"])
        self.assertIn("待機中", shown["prepared"])
        self.seal((scope, "offered", 1, "start", "worker"))
        _, _, text = self.page(self.g)
        self.assertEqual((text.count('<dt>接続</dt><dd><span class="badge wait">切断<'),
                          text.count('<dt>接続</dt><dd><span class="badge idle">接続中<')), (1, 4))
        with closing(sqlite3.connect(self.g.path)) as db, db:
            db.execute("DELETE FROM gui_peers WHERE actor='ag'")  # The record of its end is still there.
        self.assertEqual({op: r["connection"] for op, r in rows().items()},
                         {op: "disconnected" if op == "offered" else None for op in ops})

    def test_refusal_of_an_earlier_assignment_does_not_count(self):
        self.offer("one")
        self.seal(*((self.g.host.scope, "one", 1, "start", subject) for subject in ("expires", "worker")))
        self.g.offer(gui.task_for("one"), "claude", replace(gui.BRIEF, request="one", remaining="one"),
                     switch=Transfer(1, "limit", "unused", "rest"))
        row, = self.snap(self.g)["sessions"]
        self.assertEqual((row["worker"], row["state"], row["stop"], row["connection"]),
                         ("claude", "queued", None, "connected"))

    def test_switch_shows_only_the_current_assignment(self):
        self.offer("one")
        self.g.offer(gui.task_for("one"), "claude", replace(gui.BRIEF, request="one", remaining="one"),
                     switch=Transfer(1, "limit", "unused", "rest"))
        rows, _, _ = self.page(self.g)
        self.assertEqual({k: r["worker"] for k, r in rows.items()}, {"one": "claude"})

    def test_a_late_clock_is_found_in_an_earlier_assignment(self):
        self.offer("one", defer=True)
        self.g.now = 200
        self.g.source.send("one", 1)
        self.g.now = 50  # The switch is recorded under a clock that went back.
        self.g.offer(gui.task_for("one"), "claude", replace(gui.BRIEF, request="one", remaining="one"),
                     switch=Transfer(1, "limit", "unused", "rest"))
        with self.assertRaisesRegex(ValueError, "later than the clock"):
            self.snap(self.g, now=199)
        self.assertEqual(len(self.snap(self.g, now=200)["sessions"]), 1)

    def test_stop_names_how_to_resume(self):
        self.stop("one")
        resume = lambda now: self.page(self.g, now=now)[0]["one"]["stop"]["resume"]
        deadline = gui.BRIEF.deadline
        self.assertEqual((resume(deadline - 1), resume(deadline)), ("handoff", "renewal-required"))
        self.g.offer(gui.task_for("two"), "claude",
                     replace(gui.BRIEF, request="one", remaining="one-rest", previous="one"))
        self.assertIsNone(resume(11))  # Somebody has it.

    def test_age_limit_is_whole_seconds(self):
        self.offer("one")
        read = lambda stale: bridge.snapshot(self.g.path, *IDS, [PROJECT], "pc-1", stale=stale, clock=lambda: 11)
        self.assertEqual([read(stale)["stale_after_seconds"] for stale in (0, 60)], [0, 60])
        for stale in (-1, True, 1.0, "900", None):
            with self.subTest(stale), self.assertRaisesRegex(ValueError, "whole seconds"):
                read(stale)

    def test_environment_is_the_given_name(self):
        self.offer("one")
        data = bridge.snapshot(self.g.path, *IDS, [PROJECT], "pc-2", clock=lambda: 11)
        self.assertEqual([r["environment"] for r in data["sessions"]], ["pc-2"])

    def test_assigned_remainder_is_not_unassigned(self):
        self.stop("one")
        self.g.offer(gui.task_for("two"), "claude",
                     replace(gui.BRIEF, request="one", remaining="one-rest", previous="one"))
        rows, _, _ = self.page(self.g)
        self.assertEqual((rows["one"]["next"], rows["two"]["next"], rows["two"]["worker"]), (None, None, "claude"))

    def delegated(self):
        """A confirmed result whose receipt is delegated, and what the real receive answers."""
        run = self.confirm("one")
        grant = ReceiptDelegation(self.g.host.ids, "one", "codex", "one", 1, "tree1", run, "proof",
                                  self.g.ui["claude"].peer, "owner", "approval", 90)
        valid = {grant}
        host = self.g.reopen(verify_receipt_delegation=valid.__contains__)
        self.g.now = 12
        host.delegate_receipt(grant)
        receive = lambda peer=grant.recipient: Session(host, peer).receive("one", 1, run, "proof")
        return host, grant, valid, receive

    def who(self, **kw):
        row, = self.snap(self.g, **kw)["sessions"]
        return row["next"]

    def test_delegated_receipt_is_never_named(self):
        host, grant, valid, receive = self.delegated()
        row, shown, _ = self.page(self.g)
        self.assertIsNone(row["one"]["next"])
        self.assertIn("次の担当 <span class=\"badge missing\">不明<", shown["one"])
        valid.clear()  # The reason for it no longer holds. Nothing in the ledger changes.
        with self.assertRaisesRegex(ValueError, "unverified receipt delegation"):
            receive()
        self.assertIsNone(self.who())
        valid.add(grant)
        self.assertIsNone(self.who(now=89))
        self.assertEqual(receive(), "done")  # So "unassigned" would have been wrong too.

    def test_receipt_that_cannot_happen_now_may_still_be_delegated(self):
        host, grant, valid, receive = self.delegated()
        host.revoke(grant.recipient)
        host.revoke(self.g.source.peer)
        host.revoke(self.g.ui["ag"].peer)
        with self.assertRaises(ValueError):
            receive()
        rows, shown, text = self.page(self.g)
        self.assertIsNone(rows["one"]["next"])
        self.assertNotIn("担当なし", text)
        host.bind(gui.Peer("claude", 2), gui.candidate("claude", gui.TASK).route, "claude", 610)
        again = replace(grant, recipient=gui.Peer("claude", 2), approval="approval-2", expires=900)
        valid.add(again)
        host.delegate_receipt(again)
        self.assertEqual([self.who(now=at) for at in (609, 610, 900)], [None] * 3)
        self.assertEqual(receive(again.recipient), "done")

    def test_outside_the_scope_leaves_no_trace(self):
        self.offer("one")
        for ids in (("other-org", IDS[1], PROJECT), (IDS[0], "other-plan", PROJECT), (*IDS, "secret-app")):
            host = Supervisor(self.g.host.ledger, *ids, verify=lambda j: True, clock=lambda: 11)
            for actor, (_, family) in gui.ACTORS.items():
                host.bind(gui.Peer(actor, 1), gui.candidate(actor, gui.TASK).route, family, 610)
            with transaction(self.g.path) as db:  # Same record under another scope, unreadable and later than the clock.
                data = json.loads(db.execute("SELECT data FROM gui_jobs WHERE operation='one'").fetchone()[0])
                data.update(operation="secret-op", phase="broken", issued=10**6)
                db.execute("INSERT INTO gui_jobs VALUES(?,?,1,?,?)",
                           (host.scope, "secret-op", "-".join(ids), json.dumps(data)))
            with closing(sqlite3.connect(self.g.path)) as db, db:  # A message there was read later than the clock.
                columns = [c[1] for c in db.execute("PRAGMA table_info(gui_mail)")]
                copied = ",".join({"scope": "?", "acknowledged": "1000000"}.get(c, c) for c in columns if c != "seq")
                db.execute(f"INSERT INTO gui_mail({','.join(c for c in columns if c != 'seq')}) "
                           f"SELECT {copied} FROM gui_mail LIMIT 1", (host.scope,))
        expected = self.snap(self.g)
        self.assertEqual([s["title"] for s in expected["sessions"]], ["one"])
        self.assertNotRegex(json.dumps(expected), "secret|other")
        _, _, text = self.page(self.g)
        self.assertIn("1件　回答待ち", text)
        self.assertNotRegex(text, "secret|other-")
        self.g.host.revoke(self.g.ui["ag"].peer)  # The same worker is still connected elsewhere.
        self.assertEqual(self.snap(self.g)["sessions"][0]["connection"], "disconnected")

    def test_same_operation_name_in_two_projects(self):
        self.offer("one")
        host = Supervisor(self.g.host.ledger, *IDS, "app-2", verify=lambda j: True, clock=lambda: 11)
        for actor, (_, family) in gui.ACTORS.items():
            host.bind(gui.Peer(actor, 1), gui.candidate(actor, gui.TASK).route, family, 610)
        self.assertEqual(len(self.snap(self.g, PROJECT, "app-2")["sessions"]), 1)
        task = replace(gui.task_for("one"), project="app-2")
        host.schedule(self.g.source.peer, gui.BRIEF, task, [gui.candidate("ag", task)])
        sessions = self.snap(self.g, PROJECT, "app-2")["sessions"]
        self.assertEqual([s["project"] for s in sessions], [PROJECT, "app-2"])
        self.page(self.g, PROJECT, "app-2")  # The reader rejects a duplicate session.

    def test_command_and_failures_never_look_like_an_empty_list(self):
        self.offer("one")
        ledger = self.g.path
        def refused(path, *projects, **kw):
            code, error, output = self.run_main(path, *projects, **kw)
            self.assertEqual(code, 1)
            self.assertIn("snapshot not written", error)
            return error, output
        original = ledger.read_bytes()
        broken = ledger.with_name("broken")
        cases = {"text": b"not a ledger" * 100, "empty": b"", "short": original[:19], "header": original[:100],
                 "cut": original[:len(original) // 2], "last page": original[:-4096],
                 "pages": original[:4096] + b"\xff" * (len(original) - 4096)}
        for name, content in cases.items():
            with self.subTest(name):
                broken.write_bytes(content)
                self.assertFalse(refused(broken)[1].exists())
                self.assertEqual(broken.read_bytes(), content)
        missing = ledger.with_name("missing")
        refused(missing)
        self.assertFalse(missing.exists())
        error, output = refused(ledger, PROJECT, "unknown-app")  # A misspelled project is not an empty one.
        self.assertFalse(output.exists())
        refused(ledger, output=ledger)  # The output can never replace the ledger.
        self.assertEqual(ledger.read_bytes(), original)
        side = ledger.with_name(ledger.name + ".watch")
        side.touch()
        refused(ledger)
        side.unlink()
        real = bridge.os.path.lexists  # A link whose target is gone. Windows lets few accounts make one.
        with patch.object(bridge.os.path, "lexists", lambda p: str(p) == str(side) or real(p)):
            refused(ledger)
        broken.write_bytes(original)
        with closing(sqlite3.connect(broken)) as db, db:
            db.execute("CREATE TABLE watch_pair(id)")  # Its second ledger is gone.
        refused(broken)
        refused(ledger, PROJECT, PROJECT)
        for name in ("", " pc-1", "\ufeffpc-1", "pc-1\ufeff", "\ufeff", "pc-1 \ufeff"):
            with self.subTest(name), self.assertRaisesRegex(ValueError, "environment"):
                bridge.snapshot(ledger, *IDS, [PROJECT], name)
        code, error, output = self.run_main(ledger)
        self.assertEqual((code, error), (0, ""))
        self.assertEqual([s["title"] for s in json.loads(output.read_text())["sessions"]], ["one"])
        html = output.with_suffix(".html")
        node("uncode/view.mjs", str(output), str(html))
        self.assertIn("1件　回答待ち", html.read_text(encoding="utf-8"))
        refused(ledger)  # An earlier page input is kept, not silently replaced.

    def test_clock_behind_the_ledger_is_refused(self):
        self.g.take("ag", self.offer("one"))
        with self.assertRaisesRegex(ValueError, "later than the clock"):
            self.snap(self.g, now=10)

    def test_every_recorded_time_is_compared_with_the_clock(self):
        self.assertEqual(bridge._iso(0, 0), "1970-01-01T00:00:00.000Z")
        for value in (-1, True, 1.0, "1"):
            with self.subTest(value), self.assertRaisesRegex(ValueError, "recorded time"):
                bridge._iso(value, 9)
        check = lambda job, now: bridge._check_times(json.dumps(job), now)
        grants = dict(receipt_delegations=[dict(granted=5), dict(granted=6)])
        for key in ("issued", "sent", "acknowledged", "started", "submitted", "confirmed", "received",
                    "stopped", "expired"):
            check({key: 9, **grants}, 9)
            with self.subTest(key), self.assertRaisesRegex(ValueError, "later than the clock"):
                check({key: 9}, 8)
        for now in (4, 5):
            with self.assertRaisesRegex(ValueError, "later than the clock"):
                check(grants, now)
        for withdrawn in (dict(granted=6), dict(granted=3, revoked=6)):  # An earlier delegation counts too.
            with self.assertRaisesRegex(ValueError, "later than the clock"):
                check(dict(receipt_delegations=[withdrawn, dict(granted=5)]), 5)
        self.g.now = 100
        for op, defer in (("offered", False), ("prepared", True)):
            self.offer(op, defer=defer)
        with self.assertRaisesRegex(ValueError, "later than the clock"):
            self.snap(self.g, now=99)
        self.assertEqual({r["state"] for r in self.page(self.g)[0].values()}, {"queued"})
        self.g.now = 200
        self.g.source.ack(next(n["seq"] for n in self.g.source.listen())) if self.g.source.listen() else \
            self.g.ui["ag"].ack(next(n["seq"] for n in self.g.ui["ag"].listen()))
        with closing(sqlite3.connect(self.g.path)) as db, db:  # Only the message itself was read that late.
            db.execute("UPDATE gui_jobs SET data=json_remove(data,'$.acknowledged')")
        with self.assertRaisesRegex(ValueError, "later than the clock"):
            self.snap(self.g, now=199)
        self.assertEqual(len(self.snap(self.g)["sessions"]), 2)

    def files(self):
        return {p.name: p.read_bytes() if p.is_file() else None for p in self.g.path.parent.iterdir()}

    def test_every_accepted_environment_is_text_for_the_page(self):
        """The two languages disagree on what counts as space."""
        self.offer("one")
        names = [name for c in map(chr, [*range(0xd800), *range(0xf900, 0x10000)])
                 if c.isspace() or c == "\ufeff" or not c.isprintable() for name in (c + "pc", "pc" + c, c + " pc")]
        accepted = []
        with patch.object(bridge, "_image", side_effect=OSError):  # It comes after the name.
            for name in names:
                try:
                    bridge.snapshot(self.g.path, *IDS, [PROJECT], name)
                except ValueError:
                    continue
                except OSError:
                    accepted.append(name)
        script = """import {readFileSync} from "node:fs"; import {readBoard} from "./uncode/view.mjs";
            const [s, names] = JSON.parse(readFileSync(0, "utf8"));
            for (const name of names) { s.sessions[0].environment = name; readBoard(s); }"""
        self.assertIn("\u200bpc", accepted)
        node("--input-type=module", "-e", script, input=json.dumps([self.snap(self.g), accepted]).encode())

    def after_read(self, *steps):
        """Run one step after each reading of the ledger file, as another process could."""
        steps, read = list(steps), Path.read_bytes
        def reading(path):
            data = read(path)
            if path == self.g.path.resolve() and steps:
                steps.pop(0)()
            return data
        return patch.object(Path, "read_bytes", reading)

    def change(self, title):
        with closing(sqlite3.connect(self.g.path)) as db, db:
            db.execute("UPDATE gui_jobs SET operation=?,data=json_set(data,'$.operation',?)", (title, title))

    def titles(self):
        data = bridge.snapshot(self.g.path, *IDS, [PROJECT], "pc-1", clock=lambda: 11)
        return [r["title"] for r in data["sessions"]]

    def test_ledger_that_turns_into_wal_gets_no_files_beside_it(self):
        connect = sqlite3.connect
        for moment in ("first reading", "last moment"):
            with self.subTest(moment):
                self.g = self.relay()
                self.offer("one")
                seen = []
                def turn():
                    with closing(connect(self.g.path)) as db:
                        db.execute("PRAGMA journal_mode=WAL")
                    seen.append(self.files())
                def late(*args, **kw):
                    if not seen:
                        turn()
                    return connect(*args, **kw)
                if moment == "first reading":
                    with self.after_read(turn), self.assertRaisesRegex(ValueError, "WAL ledger is not supported"):
                        self.titles()
                else:  # The list is then of the moment before.
                    with patch.object(bridge.sqlite3, "connect", late):
                        self.assertEqual(self.titles(), ["one"])
                self.assertEqual(seen, [self.files()])
                self.assertEqual(list(seen[0]), ["ledger"])

    def test_change_while_reading_is_read_again(self):
        self.offer("one")
        with self.after_read(lambda: self.change("two")):
            self.assertEqual(self.titles(), ["two"])
        with self.after_read(lambda: self.change("three"), lambda: None, lambda: self.change("four")):
            self.assertEqual(self.titles(), ["four"])

    def test_unfinished_change_is_waited_for_and_never_read(self):
        for mode in ("DELETE", "PERSIST", "TRUNCATE"):
            with self.subTest(mode):
                self.g = self.relay()
                self.unfinished(mode)

    def unfinished(self, mode):
        self.offer("one")
        before, time, waits = self.g.path.read_bytes(), [100.0], []
        writer = sqlite3.connect(self.g.path, isolation_level=None)
        self.addCleanup(writer.close)
        writer.execute(f"PRAGMA journal_mode={mode}")
        def begin():
            writer.execute("PRAGMA cache_size=1")  # It writes pages long before it commits.
            writer.execute("BEGIN IMMEDIATE")
            writer.execute("UPDATE gui_jobs SET operation='two',data=json_set(data,'$.operation','two')")
            writer.execute("CREATE TABLE filler(x)")
            writer.executemany("INSERT INTO filler VALUES(zeroblob(4000))", [()] * 50)
        def wait(seconds):
            waits.append(seconds)
            time[0] += seconds
            if end and len(waits) == 3:
                writer.execute(end)
        with patch.object(bridge, "sleep", wait), patch.object(bridge, "monotonic", lambda: time[0]):
            for end, title in (("ROLLBACK", "one"), ("COMMIT", "two")):
                with self.subTest(end):
                    waits.clear()
                    begin()
                    self.assertNotEqual(self.g.path.read_bytes(), before)
                    self.assertEqual(self.titles(), [title])
                    self.assertEqual(len(waits), 3)
            writer.execute("DROP TABLE filler")
            end = None
            waits.clear()
            begin()
            files = self.files()
            with self.assertRaisesRegex(ValueError, "being written or was left unfinished"):
                self.titles()
            self.assertAlmostEqual(sum(waits), 3, delta=0.05)
            self.assertEqual(self.files(), files)
            writer.execute("ROLLBACK")
            self.assertEqual(self.titles(), ["two"])

    def test_change_before_its_commit_is_missing_as_for_any_reader(self):
        """A revocation counts from its commit. The list and SQLite agree before and after it."""
        for mode in ("DELETE", "PERSIST", "TRUNCATE"):
            with self.subTest(mode):
                self.g = self.relay()
                self.offer("one")
                writer, reader = (sqlite3.connect(self.g.path, isolation_level=None) for _ in range(2))
                self.addCleanup(writer.close)
                self.addCleanup(reader.close)
                writer.execute(f"PRAGMA journal_mode={mode}")
                def read():
                    row, = bridge.snapshot(self.g.path, *IDS, [PROJECT], "pc-1", clock=lambda: 11)["sessions"]
                    expires, = reader.execute("SELECT expires FROM gui_peers WHERE actor='ag'").fetchone()
                    self.assertEqual(row["connection"], "connected" if 11 < expires else "disconnected")
                    return row["connection"]
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("UPDATE gui_peers SET expires=0 WHERE actor='ag'")
                with patch.object(bridge, "sleep", side_effect=AssertionError("waited")):
                    self.assertEqual(read(), "connected")
                    writer.execute("COMMIT")
                    self.assertEqual(read(), "disconnected")

    def test_change_cut_off_by_a_crash_is_refused_until_it_is_undone(self):
        self.offer("one")
        script = """import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1], isolation_level=None)
db.execute("PRAGMA cache_size=1")
db.execute("BEGIN IMMEDIATE")
db.execute("UPDATE gui_jobs SET operation='two'")
db.execute("CREATE TABLE filler(x)")
db.executemany("INSERT INTO filler VALUES(zeroblob(4000))", [()] * 50)
os._exit(17)"""
        self.assertEqual(subprocess.run([sys.executable, "-B", "-c", script, str(self.g.path)]).returncode, 17)
        before = self.files()
        self.assertEqual(sorted(before), ["ledger", "ledger-journal"])
        with patch.object(bridge, "monotonic", iter((0, 2.9, 3)).__next__):
            code, error, _ = self.run_main(self.g.path)
        self.assertEqual((code, error.strip()),
                         (1, "snapshot not written: ledger is being written or was left unfinished"))
        self.assertEqual(self.files(), before)
        with transaction(self.g.path):
            pass  # The host opens it, and SQLite undoes the change.
        self.assertEqual(self.titles(), ["one"])

    def test_journal_without_a_valid_header_is_no_unfinished_change(self):
        """SQLite commits by deleting, emptying or overwriting it, and ignores one without its first eight bytes."""
        self.offer("one")
        journal, magic = self.g.path.with_name("ledger-journal"), bytes.fromhex("d9d505f920a163d7")
        for content in (b"", bytes(4616), b"\0" + magic[1:] + bytes(504), magic[:7], b"x" * 600):
            with self.subTest(content[:9]), patch.object(bridge, "sleep", side_effect=AssertionError("waited")):
                journal.write_bytes(content)
                self.assertEqual(self.titles(), ["one"])
                self.assertEqual(journal.read_bytes(), content)
        journal.write_bytes(magic)
        with patch.object(bridge, "sleep", side_effect=InterruptedError), self.assertRaises(InterruptedError):
            self.titles()

    def test_committed_journal_that_is_kept_does_not_hide_the_ledger(self):
        for mode, size in (("PERSIST", 4616), ("TRUNCATE", 0)):
            with self.subTest(mode):
                self.g = g = self.relay()
                self.offer("offered")
                with closing(sqlite3.connect(g.path)) as db:
                    db.execute(f"PRAGMA journal_mode={mode}")
                    db.execute("PRAGMA user_version=7")
                    db.commit()
                kept = g.path.with_name("ledger-journal").read_bytes()
                self.assertEqual((len(kept), any(kept[:28])), (size, False))
                before = self.files()
                with patch.object(bridge, "sleep", side_effect=AssertionError("waited")):
                    code, error, output = self.run_main(g.path)
                self.assertEqual((code, error), (0, ""))
                self.assertEqual(json.loads(output.read_text())["sessions"][0]["title"], "offered")
                output.unlink()
                self.assertEqual(self.snap(g)["sessions"][0]["state"], "queued")
                self.assertEqual(self.files(), before)
                g.ui["ag"].ack(g.ui["ag"].listen()[0]["seq"])

    def test_journal_that_is_being_deleted_is_waited_for(self):
        """Windows refuses to open it at that moment."""
        self.offer("one")
        real, refused = open, []
        def opened(path, *args, **kw):
            if str(path).endswith("-journal") and not refused:
                refused.append(path)
                raise PermissionError(13, "secret-path")
            return real(path, *args, **kw)
        with patch.object(bridge, "open", opened, create=True), patch.object(bridge, "sleep") as wait:
            self.assertEqual(self.titles(), ["one"])
        self.assertEqual((len(refused), wait.call_count), (1, 1))

    def test_ledger_that_gets_a_second_one_while_waiting_is_refused(self):
        self.offer("one")
        self.g.path.with_name("ledger-journal").write_bytes(bytes.fromhex("d9d505f920a163d7"))
        with patch.object(bridge, "sleep", lambda _: self.g.path.with_name("ledger.watch").touch()), \
                self.assertRaisesRegex(ValueError, "paired ledger"):
            self.titles()

    def test_second_ledger_that_appears_during_the_reading_is_refused(self):
        self.offer("one")
        pairing = transaction(self.g.path)
        def pair():  # The first ledger does not name the second one before the commit.
            supervised.Watch(self.g.path, "owner", 1).initialize(pairing.__enter__())
        for hooks in ((pair,), (lambda: None, self.g.path.with_name("ledger.watch").touch)):
            with self.subTest(len(hooks)), self.after_read(*hooks), \
                    self.assertRaisesRegex(ValueError, "paired ledger"):
                self.titles()
            if len(hooks) == 1:
                pairing.__exit__(InterruptedError, InterruptedError(), None)
            self.g.path.with_name("ledger.watch").unlink(missing_ok=True)

    def test_wal_ledger_is_refused_before_it_is_opened(self):
        """Reading it would update the files beside it, and create them again once the writer has closed."""
        self.offer("one")
        original = self.g.path.read_bytes()
        refuse = patch.object(bridge.sqlite3, "connect", side_effect=AssertionError("opened"))
        def refused():
            with refuse, self.assertRaisesRegex(ValueError, "WAL ledger is not supported"):
                bridge.snapshot(self.g.path, *IDS, [PROJECT], "pc-1", clock=lambda: 11)
        with closing(sqlite3.connect(self.g.path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("UPDATE gui_jobs SET data=data")
            db.commit()
            refused()
        refused()
        for name in ("-wal", "-shm"):
            self.g.path.with_name(self.g.path.name + name).touch()  # One left by a crash, then both.
            refused()
        for mark in (b"\1\2", b"\2\1", b"\2\2"):
            with self.subTest(mark):
                self.g.path.write_bytes(original[:18] + mark + original[20:])
                refused()

    def test_supervised_ledger_is_refused_and_unchanged(self):
        self.offer("one")
        with transaction(self.g.path) as db:
            supervised.Watch(self.g.path, "owner", 1).initialize(db)
        self.assertEqual(self.g.host.status("one")["phase"], "offered")  # A good pair, only not for this command.
        before = self.files()
        code, error, _ = self.run_main(self.g.path)
        self.assertEqual((code, error.strip()), (1, "snapshot not written: paired ledger is not supported"))
        self.assertEqual(self.files(), before)

    def test_output_is_never_a_name_of_the_ledger(self):
        self.offer("one")
        ledger, folder = self.g.path, self.g.path.parent
        os.link(ledger, folder / "alias")
        outputs = [ledger, folder / "alias", folder / ".." / folder.name / "ledger-wal"]
        outputs += [folder / f"{base}{suffix}" for base in ("ledger", "alias", "other")
                    for suffix in (".watch", "-journal", "-wal", "-shm", "-WAL", ".Watch")]
        outputs += [folder / "ledger-wal.", folder / "ledger-shm "]  # Windows drops the last character.
        try:
            os.symlink(folder / "ledger-wal", folder / "link")  # Its target does not exist.
            outputs.append(folder / "link")
        except OSError:
            pass  # Windows lets few accounts make one.
        before = self.files()
        for output in outputs:
            with self.subTest(output.name), patch.object(bridge, "snapshot", side_effect=AssertionError("read")):
                code, error, _ = self.run_main(ledger, output=output)
                self.assertEqual((code, error.strip()),
                                 (1, "snapshot not written: output exists or has a name kept for a ledger"))
        self.assertEqual(self.files(), before)
        self.assertEqual(self.run_main(ledger, output=folder / "ledger.json")[0], 0)

    def test_a_process_that_ends_while_writing_leaves_no_list(self):
        self.offer("one")
        script = """
import os, pathlib, sys, tempfile
sys.path[:0] = [sys.argv[1]]
import uncode_snapshot as bridge
def cut(make):
    def made(*args, **kw):
        stream = make(*args, **kw)
        if "x" in args or "w" in args:
            write = stream.write
            def part(text):
                write(text[:10]); stream.flush(); os._exit(17)
            stream.write = part
        return stream
    return made
if sys.argv[2] == "write":
    pathlib.Path.open = cut(pathlib.Path.open)
    bridge.NamedTemporaryFile = cut(tempfile.NamedTemporaryFile)
else:
    os.link = lambda *args: os._exit(17)
sys.exit(bridge.main(sys.argv[3:]))"""
        output = self.g.path.with_name("out.json")
        for moment in ("write", "link"):
            with self.subTest(moment):
                done = subprocess.run([sys.executable, "-B", "-c", script, str(ROOT / "unharness"), moment, str(self.g.path),
                                       str(output), *IDS, PROJECT, "--environment", "pc-1"], capture_output=True)
                self.assertEqual((done.returncode, output.exists()), (17, False), done.stderr)
        self.assertEqual(self.run_main(self.g.path)[0], 0)  # What is left under other names is not in the way.

    def test_a_file_that_appears_while_writing_is_kept(self):
        self.offer("one")
        output, link = self.g.path.with_name("out.json"), os.link
        def late(source, target):
            output.write_text("theirs")
            link(source, target)
        with patch.object(bridge.os, "link", late):
            code, error, _ = self.run_main(self.g.path)
        self.assertEqual((code, error.strip()), (1, "snapshot not written: FileExistsError"))
        self.assertEqual(output.read_text(), "theirs")
        self.assertEqual(sorted(self.files()), ["ledger", "out.json"])

    def test_failed_write_leaves_nothing_and_no_detail(self):
        self.offer("one")
        other = self.g.path.with_name(".uncode-other")
        other.touch()  # Another run may be writing beside this one.
        before = self.files()
        with patch.object(bridge.os, "fsync", side_effect=OSError(28, "secret-path")):
            code, error, _ = self.run_main(self.g.path)
        self.assertEqual((code, error.strip()), (1, "snapshot not written: OSError"))
        self.assertEqual(self.files(), before)
        self.assertEqual(self.run_main(self.g.path)[0], 0)
        self.assertEqual(sorted(self.files()), [".uncode-other", "ledger", "out.json"])

    def test_names_are_not_split_into_letters(self):
        self.offer("one")
        for projects, environment in ((PROJECT, "pc-1"), ([], "pc-1"), ((), "pc-1"), ("ab", "pc-1"), ([PROJECT], ["pc-1"]), ([PROJECT], "pc-1 ")):
            with self.subTest(projects), self.assertRaisesRegex(ValueError, "expected (distinct|an env)"):
                bridge.snapshot(self.g.path, *IDS, projects, environment)


class Damaged(Steps):
    """One unreadable assignment between two good ones. The list names it and keeps the others unchanged."""
    def setUp(self):
        super().setUp()
        for op in "abc":
            self.offer(op)

    def put(self, raw, op="b", generation=1):
        with closing(sqlite3.connect(self.g.path)) as db, db:
            db.execute("DROP TRIGGER IF EXISTS gui_delegation_receipt")
            self.assertEqual(db.execute("UPDATE gui_jobs SET data=? WHERE operation=? AND generation=?",
                                        (raw, op, generation)).rowcount, 1)

    def raw(self, op="b"):
        with closing(sqlite3.connect(self.g.path)) as db:
            return db.execute("SELECT data FROM gui_jobs WHERE operation=?", (op,)).fetchone()[0]

    def rows(self):
        return {r["title"]: r for r in self.snap(self.g)["sessions"]}

    def unknown(self, op="b"):
        row = dict.fromkeys(self.good["a"])
        return dict(row, project=PROJECT, environment="pc-1", session=f"{PROJECT} {op}", title=op,
                    stop=dict(reason="unreadable: reconcile the saved assignment", resume=None))

    def check(self, *, damaged=True):
        rows = self.rows()
        self.assertEqual({k: rows[k] for k in "ac"}, {k: self.good[k] for k in "ac"})
        self.assertEqual(rows["b"], self.unknown() if damaged else self.good["b"])

    def stages(self):
        """The saved record of `b` in every phase that the relay can leave it in."""
        ag, result = self.g.ui["ag"], {"offered": self.raw()}
        ag.ack(next(n["seq"] for n in ag.listen() if n["operation"] == "b"))
        result["acknowledged"] = self.raw()
        run = ag.start("b", 1, "tree1", gui.BRIEF.question)["run"]
        result["started"] = self.raw()
        ag.report("b", 1, run, "done", "proof")
        result["submitted"] = self.raw()
        self.g.host.confirm("b", 1, target="tree1", run=run, evidence="proof", observed=("ag", "gemini"),
                            decision="done", actuals={replace(gui.WEEK, source="ag"): 2})
        result["confirmed"] = self.raw()
        self.g.source.receive("b", 1, run, "proof")
        result["received"] = self.raw()
        self.stop("s")
        result["stopped"] = json.dumps(dict(json.loads(self.raw("s")), operation="b"))
        with closing(sqlite3.connect(self.g.path)) as db, db:
            db.execute("DELETE FROM gui_jobs WHERE operation='s'")
        return result

    def test_every_missing_or_replaced_field_stays_in_its_own_row(self):
        boards, expected = [], {"offered": "queued", "acknowledged": "assigned", "started": "running",
                                "submitted": "reconciling", "confirmed": "completed", "received": "completed",
                                "stopped": "stopped"}
        needed = {"actor", "brief", "booking", "channel", "epoch", "expires", "family", "fixed", "generation",
                  "issued", "operation", "phase", "purpose", "route", "source", "stage", "target", "writers"}
        shown = {"actor", "epoch", "generation", "operation", "phase", "purpose"}
        later = dict(started={"run", "started"}, submitted={"run", "report", "submission"},
                     confirmed={"run", "report", "submission", "decision"}, stopped={"stop"})
        for phase, raw in self.stages().items():
            good = json.loads(raw)
            self.put(raw)
            self.good = self.rows()
            self.assertEqual(self.good["b"]["state"], expected[phase])
            for field in good:
                for value in (..., None, {}, 2**70, " x"):
                    with self.subTest(phase=phase, field=field, value=value):
                        job = dict(good, **{field: value})
                        if value is ...:
                            del job[field]
                        self.put(json.dumps(job))
                        rows = self.rows()
                        self.assertEqual({k: rows[k] for k in "ac"}, {k: self.good[k] for k in "ac"})
                        if value is ... and phase != "received":
                            damaged = field in needed | later.get(phase, set())
                            self.assertEqual(rows["b"], self.unknown() if damaged else dict(
                                self.good["b"], run=job.get("run")))
                        elif value is ... and field in needed - shown:  # Finished work needs no more than that.
                            self.assertEqual(rows["b"], self.good["b"])
                        elif rows["b"]["state"] is None:
                            self.assertEqual(rows["b"], self.unknown())
                        boards.append(rows["b"])
        # The page takes every one of these rows.
        data = self.snap(self.g)
        data["sessions"] = [dict(row, session=f"{i}") for i, row in enumerate(boards)]
        rows, _ = json.loads(node("--input-type=module", "-e", READ, input=json.dumps(data).encode()))
        self.assertEqual(len(rows), len(boards))

    def test_a_record_that_is_no_readable_text_or_object(self):
        self.good, good = self.rows(), json.loads(self.raw())
        broken = ["{", '{"secret', "[]", "null", "7", "", "[" * 200_000, b"\xff", None]
        broken += [json.dumps(dict(good, **change)) for change in (
            dict(phase="secret-x"), dict(generation=2), dict(generation=True), dict(operation="a"),
            dict(actor="\ud800"), dict(run="two words"), dict(receipt_delegations={}),
            dict(receipt_delegations=[{}]), dict(acknowledged="1"), dict(writers=[["ag"]]),
            dict(brief=dict(good["brief"], deadline="soon")), dict(brief=dict(good["brief"], other=1)))]
        for raw in broken:
            with self.subTest(raw=str(raw)[:60]):
                self.put(raw)
                self.check()
                self.assertNotIn("secret", json.dumps(self.snap(self.g)))
        with closing(sqlite3.connect(self.g.path)) as db, db:
            db.execute("UPDATE gui_jobs SET data=CAST(? AS TEXT) WHERE operation='b'",
                       (json.dumps(dict(good, note="?")).encode().replace(b"?", b"\xff"),))
        self.check()
        code, error, output = self.run_main(self.g.path)
        self.assertEqual((code, error, len(json.loads(output.read_text())["sessions"])), (0, "", 3))
        self.put(json.dumps(good))
        self.check(damaged=False)

    def test_the_page_asks_to_check_the_unknown_row(self):
        self.put("{")
        rows, shown, text = self.page(self.g)
        self.assertEqual([rows[op]["state"] for op in "abc"], ["queued", None, "queued"])
        self.assertIn("3件　回答待ち 0件　要確認 1件", text)
        for part in ('実行 <span class="badge missing">未取得<', '担当 <span class="missing">未取得<',
                     "一度も観測できていません", '検収 <span class="badge missing">不明<'):
            self.assertIn(part, shown["b"])
        detail = text.split(f'id="run-{rows["b"]["key"]}"')[1].split("</article>")[0]
        self.assertIn("<dt>理由</dt><dd>unreadable: reconcile the saved assignment</dd>", detail)

    def test_an_unreadable_latest_assignment_never_falls_back_to_an_earlier_one(self):
        before = self.raw()
        self.g.offer(gui.task_for("b"), "claude", replace(gui.BRIEF, request="b", remaining="b"),
                     switch=Transfer(1, "limit", "unused", "rest"))
        self.good = self.rows()
        self.assertEqual(self.good["b"]["worker"], "claude")
        with closing(sqlite3.connect(self.g.path)) as db:
            first, second = (raw for raw, in db.execute(
                "SELECT data FROM gui_jobs WHERE operation='b' ORDER BY generation"))
        self.put(before, generation=1)  # As tempting as it can be: readable and still open.
        for raw in ("{", b"\xff", first, json.dumps({k: v for k, v in json.loads(second).items() if k != "actor"})):
            with self.subTest(raw=raw[:20]):
                self.put(raw, generation=2)
                self.check()
        self.put(second, generation=2)
        for raw in ("{", b"\xff", None, "[]", json.dumps(dict(json.loads(first), issued="x"))):
            with self.subTest(earlier=str(raw)[:20]):  # Nobody works by it any more.
                self.put(raw, generation=1)
                self.check(damaged=False)

    def test_a_readable_time_counts_even_in_a_damaged_record(self):
        """A clock that went back concerns every row. A time that cannot be read says nothing about it."""
        self.good, good = self.rows(), json.loads(self.raw())
        del good["actor"]
        for change in (dict(issued=12), dict(issued="x", sent=12),
                       dict(receipt_delegations=[dict(granted=12), {}])):
            with self.subTest(change):
                self.put(json.dumps(dict(good, **change)))
                with self.assertRaisesRegex(ValueError, "later than the clock"):
                    self.snap(self.g)
        for value in ("12", 12.5, True, -1, 2**63, None, {}):
            with self.subTest(value):
                self.put(json.dumps(dict(good, issued=value)))
                self.check()
        self.put("{")  # The records beside it still tell.
        with self.assertRaisesRegex(ValueError, "later than the clock"):
            self.snap(self.g, now=10)

    def test_an_operation_column_that_is_no_name_is_shown_quoted(self):
        self.good = self.rows()
        for name, shown in (("", "''"), (" b", "' b'"), ("b\n", "'b\\n'"), (None, "None"), (b"b", "b'b'")):
            with self.subTest(name):
                with closing(sqlite3.connect(self.g.path)) as db, db:
                    db.execute("UPDATE gui_jobs SET operation=? WHERE json_extract(data,'$.operation')='b'", (name,))
                rows = self.page(self.g)[0]
                self.assertEqual(set(rows), {"a", "c", shown})
                self.assertEqual(self.rows()[shown], self.unknown(shown))


class Versions(Page):
    """The ledger alone cannot tell the version in force, so the page never shows a verdict or a current version."""
    def setUp(self):
        self.d = development.DevelopmentGUI()
        self.addCleanup(self.d.doCleanups)
        self.d.setUp()

    def unjudged(self, *waiting):
        """Every row except the named ones is received, and none of them claims a version or a verdict."""
        rows, _, text = self.page(self.d.g)
        self.assertEqual({(r["revision"], r["verdict"]) for r in rows.values()}, {(None, None)})
        self.assertEqual({k: r["accepted"] for k, r in rows.items()},
                         {k: "none" if k in waiting else None for k in rows})
        self.assertNotIn('badge good">合格', text)
        return rows

    def test_reviews_show_no_verdict_even_when_received(self):
        d = self.d
        d.failed_round()
        self.unjudged()
        d.round_step("build", "build.2", previous="judge.1", content=b"second")
        self.unjudged()

    def test_a_replaced_review_shows_no_verdict(self):
        d = self.d
        held = d.replaced_review("confirmed")  # observe.1 passed the first version, then build.2 moved it.
        self.unjudged("observe.1")
        d.release(held)  # It no longer counts, is withdrawn, and leaves nothing to take over.
        row = self.unjudged("observe.1")["observe.1"]
        self.assertEqual((row["state"], row["next"], row["stop"]["resume"]), ("stopped", None, None))


if __name__ == "__main__":
    unittest.main()
