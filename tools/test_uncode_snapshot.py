"""Synthetic GUI ledger to the real UNCODE page. Needs Node.js, no browser, network or account."""
from contextlib import closing, redirect_stderr
from dataclasses import replace
from hashlib import sha256
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import unittest
from unittest.mock import patch

import test_development_gui as development
from test_development_gui import gui

with patch("sys.path", [str(Path(gui.__file__).parent), *__import__("sys").path]):
    import uncode_snapshot as bridge
from gui_relay import ReceiptDelegation, Supervisor, Transfer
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
        self.g.offer(task, brief=replace(gui.BRIEF, request=op, remaining=op), **kw)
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

    def test_a_replaced_connection_is_disconnected_until_submission(self):
        self.g.take("ag", self.offer("started"))
        self.confirm("confirmed")
        self.offer("offered")
        self.offer("prepared", defer=True)
        ag = self.g.ui["ag"]
        self.offer("acknowledged")
        ag.ack(next(n["seq"] for n in ag.listen() if n["operation"] == "acknowledged"))
        self.submit("submitted")
        self.stop("stopped")
        self.g.source.receive("received", 1, self.confirm("received"), "proof")
        self.g.host.bind(gui.Peer("ag", 2), gui.candidate("ag", gui.TASK).route, "gemini", 610)
        rows, _, _ = self.page(self.g)
        self.assertEqual({k: r["connection"] for k, r in rows.items()},
                         dict.fromkeys(("prepared", "offered", "acknowledged", "started"), "disconnected")
                         | dict.fromkeys(("submitted", "confirmed", "received", "stopped"), "connected"))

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

    def test_delegated_receipt(self):
        run = self.confirm("one")
        recipient = self.g.ui["claude"].peer
        grant = ReceiptDelegation(self.g.host.ids, "one", "codex", "one", 1, "tree1", run, "proof",
                                  recipient, "owner", "approval", 90)
        host = self.g.reopen(verify_receipt_delegation=(grant,).__contains__)
        self.g.now = 12
        host.delegate_receipt(grant)
        who = lambda **kw: self.page(self.g, **kw)[0]["one"]["next"]
        self.assertEqual(who(), dict(assigned=True, name="claude"))
        self.assertEqual(who(now=90), dict(assigned=False))  # Never back to the former receiver.
        host.bind(replace(recipient, epoch=2), gui.candidate("claude", gui.TASK).route, "claude", 950)
        self.assertEqual(who(), dict(assigned=False))  # The new connection cannot use the old grant.
        again = replace(grant, recipient=replace(recipient, epoch=2), approval="approval-2", expires=900)
        host = self.g.reopen(verify_receipt_delegation=(grant, again).__contains__)
        host.delegate_receipt(again)
        self.assertEqual(who(now=899), dict(assigned=True, name="claude"))
        host.revoke(again.recipient)
        self.assertEqual(who(), dict(assigned=False))

    def test_delegated_receipt_ends_with_its_connection_or_withdrawal(self):
        run = self.confirm("one")
        grant = ReceiptDelegation(self.g.host.ids, "one", "codex", "one", 1, "tree1", run, "proof",
                                  self.g.ui["claude"].peer, "owner", "approval", 900)
        host = self.g.reopen(verify_receipt_delegation=(grant,).__contains__)
        host.delegate_receipt(grant)
        who = lambda **kw: self.page(self.g, **kw)[0]["one"]["next"]
        self.assertEqual(who(now=609), dict(assigned=True, name="claude"))
        self.assertEqual(who(now=610), dict(assigned=False))  # The lease ends before the grant.
        host.revoke_receipt(grant)
        self.assertEqual(who(), dict(assigned=False))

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
        for name in ("", " pc-1"):
            with self.assertRaisesRegex(ValueError, "environment"):
                bridge.snapshot(ledger, *IDS, [PROJECT], name)
        for change in ("data='{\"secret'", "data=json_remove(data,'$.phase')", "data=json_set(data,'$.phase','secret-x')",
                       "data=json_set(data,'$.generation',2)"):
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

    def test_wal_ledger_gets_no_new_files(self):
        self.offer("one")
        with closing(sqlite3.connect(self.g.path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("UPDATE gui_jobs SET data=data")
            db.commit()
            self.assertEqual(len(self.snap(self.g)["sessions"]), 1)  # Open elsewhere: both files exist.
        with self.assertRaisesRegex(ValueError, "closed WAL"):
            self.snap(self.g)
        for name in ("-wal", "-shm"):
            rest = self.g.path.with_name(self.g.path.name + name)
            rest.touch()  # Left by a crash: opening it would still add the other file.
            with self.assertRaisesRegex(ValueError, "closed WAL"):
                self.snap(self.g)
            rest.unlink()
        self.assertEqual([p.name for p in self.g.path.parent.iterdir() if p.name.endswith(("-wal", "-shm"))], [])

    def test_either_half_of_the_wal_mark_is_enough(self):
        self.offer("one")
        original = self.g.path.read_bytes()
        for mark in (b"\1\2", b"\2\1", b"\2\2"):
            with self.subTest(mark):
                self.g.path.write_bytes(original[:18] + mark + original[20:])
                with self.assertRaisesRegex(ValueError, "closed WAL"):
                    self.snap(self.g)
                self.assertEqual([p.name for p in self.g.path.parent.iterdir() if p.name.endswith(("-wal", "-shm"))], [])

    def test_failed_write_leaves_no_output_and_no_detail(self):
        self.offer("one")
        original = Path.open

        def cut(path, *args, **kw):
            stream = original(path, *args, **kw)
            if args and args[0] == "x":
                stream.write('{"contract')
                stream.write = lambda data: (_ for _ in ()).throw(OSError(28, "secret-path"))
            return stream

        with patch.object(Path, "open", cut):
            code, error, output = self.run_main(self.g.path)
        self.assertEqual((code, error.strip()), (1, "snapshot not written: OSError"))
        self.assertFalse(output.exists())
        self.assertEqual(self.run_main(self.g.path)[0], 0)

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
