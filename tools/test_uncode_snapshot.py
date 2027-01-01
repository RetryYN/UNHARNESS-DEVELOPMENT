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


class Work(Page):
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

    def test_phases_and_who_acts_next(self):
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
        self.assertEqual({k: (r["state"], r["next"] and r["next"].get("name", "-")) for k, r in rows.items()}, {
            "prepared": ("queued", "codex"), "offered": ("queued", "ag"), "acknowledged": ("assigned", "ag"),
            "started": ("running", "ag"), "submitted": ("reconciling", None), "confirmed": ("completed", "codex"),
            "received": ("completed", None), "stopped": ("stopped", "-")})
        for op, label in (("offered", "待機中"), ("started", "実行中"), ("stopped", "停止済み")):
            self.assertIn(label, shown[op])
        self.assertIn("担当なし", shown["stopped"])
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

    def test_next_is_named_only_if_that_person_can_really_act(self):
        for phase in ("prepared", "offered", "acknowledged", "started", "confirmed"):
            for actor, change in (("codex", "same"), *((a, c) for a in ("codex", "ag") for c in ("revoked", "replaced"))):
                with self.subTest(phase, actor=actor, change=change):
                    self.g = g = self.relay()
                    name, act = self.reach(phase)
                    if change == "revoked":
                        g.host.revoke(g.ui[actor].peer)
                    elif change == "replaced":
                        g.ui[actor] = g.host.bind(gui.Peer(actor, 2), gui.candidate(actor, gui.TASK).route,
                                                  gui.ACTORS[actor][1], 610)
                    row, = self.snap(g)["sessions"]
                    try:
                        act(g.ui[name])
                        able = True
                    except ValueError:
                        able = False
                    self.assertEqual(row["next"], dict(assigned=True, name=name) if able else dict(assigned=False))
                    self.assertEqual(row["connection"], "disconnected" if actor == "ag" else "connected")

    def test_next_ends_with_the_lease(self):
        for actor in ("codex", "ag"):  # Here the lease ends before the deadline of the work.
            self.g.host.bind(gui.Peer(actor, 2), gui.candidate(actor, gui.TASK).route, gui.ACTORS[actor][1], 300)
            self.g.ui[actor] = Session(self.g.host, gui.Peer(actor, 2))
        self.g.source = self.g.ui["codex"]
        for phase in ("prepared", "offered", "acknowledged", "started", "confirmed"):
            self.reach(phase)
        for now, live in ((299, True), (300, False)):
            for row in self.snap(self.g, now=now)["sessions"]:
                self.assertEqual((row["next"]["assigned"], row["connection"]),
                                 (live, "connected" if live else "disconnected"), row["title"])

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
        self.assertIn("次の担当 <span class=\"badge idle\">codex<", shown["confirmed"])
        self.assertIn("次の担当 <span class=\"badge missing\">不明（最終観測時は「担当なし」）", shown["offered"])
        self.assertEqual(text.count("<dt>接続</dt><dd><span class=\"badge wait\">切断<"), 9)
        with closing(sqlite3.connect(self.g.path)) as db, db:
            db.execute("DELETE FROM gui_peers WHERE actor='ag'")
        rows, _, text = self.page(self.g)
        self.assertEqual({r["connection"] for r in rows.values()}, {None})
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
        self.g.host.expire("one", 1, unused_proof="unused")
        rows, shown, text = self.page(self.g)
        self.assertEqual((rows["one"]["worker"], rows["one"]["next"]), (None, dict(assigned=False)))
        detail = text.split(f'id="run-{rows["one"]["key"]}"')[1].split("</article>")[0]
        for part in (shown["one"], detail):
            self.assertIn('badge wait">期限切れ・未着手<', part)
            self.assertNotIn("未対応の値", part)
        self.assertIn("担当なし", shown["one"])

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

    def test_assigned_remainder_names_nobody_twice(self):
        self.stop("one")
        self.g.offer(gui.task_for("two"), "claude",
                     replace(gui.BRIEF, request="one", remaining="one-rest", previous="one"))
        rows, _, _ = self.page(self.g)
        self.assertEqual((rows["one"]["next"], rows["two"]["next"]), (None, dict(assigned=True, name="claude")))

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

    def test_delegated_receipt_that_cannot_happen_is_unassigned(self):
        host, grant, valid, receive = self.delegated()
        self.assertEqual(self.who(now=90), dict(assigned=False))  # Never back to the former receiver.
        host.bind(gui.Peer("claude", 2), gui.candidate("claude", gui.TASK).route, "claude", 610)
        for peer in (grant.recipient, gui.Peer("claude", 2)):  # The new connection cannot use the old grant.
            with self.assertRaises(ValueError):
                receive(peer)
        self.assertEqual(self.who(), dict(assigned=False))
        again = replace(grant, recipient=gui.Peer("claude", 2), approval="approval-2", expires=900)
        valid.add(again)
        host.delegate_receipt(again)
        self.assertIsNone(self.who(now=609))
        self.assertEqual(self.who(now=610), dict(assigned=False))  # The lease ends before the grant.
        host.revoke_receipt(again)
        self.assertEqual(self.who(), dict(assigned=False))
        last = replace(again, approval="approval-3")
        valid.add(last)
        host.delegate_receipt(last)
        self.assertIsNone(self.who())
        host.revoke(last.recipient)
        self.assertEqual(self.who(), dict(assigned=False))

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

    def run_main(self, ledger, *projects, output=None):
        output = output or self.g.path.with_name("out.json")
        error = io.StringIO()
        with redirect_stderr(error), patch.object(bridge, "now_ms", lambda: 11):
            code = bridge.main([str(ledger), str(output), *IDS, *(projects or (PROJECT,)), "--environment", "pc-1"])
        return code, error.getvalue(), output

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
        cases = {"text": b"not a ledger" * 100, "empty": b"", "cut": original[:len(original) // 2]}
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
        for change in ("data='{\"secret'", "data=json_remove(data,'$.phase')", "data=json_set(data,'$.phase','secret-x')",
                       "data=json_set(data,'$.generation',2)", "data='" + "[" * 100_000 + "'"):
            with self.subTest(change):
                broken.write_bytes(original)
                with closing(sqlite3.connect(broken)) as db, db:
                    db.execute("UPDATE gui_jobs SET " + change)
                error, output = refused(broken)
                self.assertNotIn("secret", error)
                self.assertFalse(output.exists())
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
        grants = dict(receipt_delegations=[dict(granted=5), dict(granted=6)])
        for key in ("issued", "sent", "acknowledged", "started", "submitted", "confirmed", "received",
                    "stopped", "expired"):
            bridge._check_times({key: 9, **grants}, 9)
            with self.subTest(key), self.assertRaisesRegex(ValueError, "later than the clock"):
                bridge._check_times({key: 9}, 8)
        for now in (4, 5):
            with self.assertRaisesRegex(ValueError, "later than the clock"):
                bridge._check_times(grants, now)
        for withdrawn in (dict(granted=6), dict(granted=3, revoked=6)):  # An earlier delegation counts too.
            with self.assertRaisesRegex(ValueError, "later than the clock"):
                bridge._check_times(dict(receipt_delegations=[withdrawn, dict(granted=5)]), 5)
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
        with patch.object(bridge, "_check_files", side_effect=OSError):  # It comes after the name.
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
