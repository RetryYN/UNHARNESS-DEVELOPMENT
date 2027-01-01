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
import pending_decision
from instruction_watch import Watch
from pending_decision import Pending, standing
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
        # Receipt alone names no version, so it is neither accepted nor unaccepted.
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
        self.g.host.bind(gui.Peer("ag", 2), gui.candidate("ag", gui.TASK).route, "gemini", 610)
        rows, _, _ = self.page(self.g)
        self.assertEqual({k: r["connection"] for k, r in rows.items()},
                         dict.fromkeys(("prepared", "offered", "acknowledged", "started"), "disconnected")
                         | {"confirmed": "connected"})

    def test_unstarted_work_past_its_deadline(self):
        self.offer("one")
        self.g.now = 600
        row = self.page(self.g)[0]["one"]
        self.assertEqual((row["state"], row["next"], row["stop"]["reason"]), ("reconciling", None, "expired-unsettled"))
        self.g.host.expire("one", 1, unused_proof="unused")
        rows, shown, _ = self.page(self.g)
        self.assertEqual((rows["one"]["worker"], rows["one"]["next"]), (None, dict(assigned=False)))
        self.assertIn('badge wait">期限切れ・未着手', shown["one"])
        self.assertNotIn("未対応の値", shown["one"])
        self.assertIn("担当なし", shown["one"])

    def test_switch_shows_only_the_current_assignment(self):
        self.offer("one")
        self.g.offer(gui.task_for("one"), "claude", replace(gui.BRIEF, request="one", remaining="one"),
                     switch=Transfer(1, "limit", "unused", "rest"))
        rows, _, _ = self.page(self.g)
        self.assertEqual({k: r["worker"] for k, r in rows.items()}, {"one": "claude"})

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
            with transaction(self.g.path) as db:  # Same record under another scope, with an unreadable detail.
                data = json.loads(db.execute("SELECT data FROM gui_jobs WHERE operation='one'").fetchone()[0])
                data.update(operation="secret-op", phase="broken")
                db.execute("INSERT INTO gui_jobs VALUES(?,?,1,?,?)",
                           (host.scope, "secret-op", "-".join(ids), json.dumps(data)))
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
    """Only a development scope records the version a build produced."""
    def setUp(self):
        self.d = development.DevelopmentGUI()
        self.addCleanup(self.d.doCleanups)
        self.d.setUp()

    def test_acceptance_follows_the_version_of_the_request(self):
        d = self.d
        run = d.start_build()
        (d.repo.root / "area/owned").write_bytes(b"first")
        base, first = d.repo.base, d.repo.commit()
        d.head = first
        d.live.update(returns={"judge.1": "実装差"}, build_output=dict(operation="A-build", head=first))
        d.live["grants"]["judge"]["workers"] = ["claude"]
        d.save()
        d.finish_build(run)
        d.round_step("test", "test.1")
        d.round_step("observe", "observe.1", decision="pass")
        rows, shown, _ = self.page(d.g)
        self.assertEqual(rows["observe.1"]["revision"], dict(base=base, head=first, files=None))
        self.assertEqual({k: r["accepted"] for k, r in rows.items()},
                         {"A-build": "current", "test.1": None, "observe.1": "current"})
        self.assertEqual({k: (r["verdict"], r["acceptance"] and r["acceptance"]["verdict"]) for k, r in rows.items()},
                         {"A-build": (None, None), "test.1": (None, None), "observe.1": ("pass", "pass")})
        self.assertIn("合格（現在の版）", shown["observe.1"])
        self.assertNotIn("合格", shown["A-build"])  # Receipt of a build is not a verdict.

        d.round_step("judge", "judge.1", decision="fail")
        d.round_step("build", "build.2", previous="judge.1", content=b"partial", stop="rest")
        d.live["grants"]["build"].update(operation="build.3", remaining="rest", previous="build.2")
        d.save()
        rows, shown, _ = self.page(d.g)  # A saved checkpoint is already another version.
        self.assertEqual((rows["build.2"]["accepted"], rows["judge.1"]["accepted"]), ("none", "changed"))
        d.round_step("build", "build.3", previous="build.2", content=b"second")
        rows, shown, text = self.page(d.g)
        self.assertEqual(rows["observe.1"]["revision"], dict(base=base, head=d.head, files=None))
        self.assertEqual({k: rows[k]["accepted"] for k in ("observe.1", "judge.1", "A-build", "build.3")},
                         {"observe.1": "changed", "judge.1": "changed", "A-build": "changed", "build.3": "current"})
        self.assertIn("検収後に版が変更", shown["observe.1"])
        self.assertNotIn("合格（現在の版）", text)
        self.assertIn("検収後に版が変更 3件以上", text)

    @staticmethod
    def work(target, output=None, phase="received", **kw):
        return dict(purpose="work", phase=phase, target=target, output_head=output, **kw)

    @staticmethod
    def review(target, phase="received", decision="pass"):
        return dict(operation="r", phase=phase, received=5, purpose="review", decision=decision,
                    actor="x", source="y", target=target)

    def shown(self, line, *args):
        r = bridge._row(self.review(*args), "p", "e", line, lambda peer: True, 9)
        a = r["acceptance"]
        return r["verdict"], a and a["recorded"] and (a["base"], a["head"])

    def test_the_line_of_versions_has_to_be_proved(self):
        work, review = self.work, self.review
        known = [work("a", "b"), work("b", "c")]
        saved = dict(work("a", "b", "stopped"), stop=dict(checkpoint="c"))
        for name, jobs, line in (
            ("line", known, "abc"),
            ("any order", [review("b"), *known[::-1], review("a")], "abc"),
            ("repeated", [*known, work("a", "b")], "abc"),
            ("nothing changed", [*known, work("c", "c")], "abc"),
            ("checkpoint", [saved], "ac"),  # It is what a successor gets.
            ("running", [*known, work("c", phase="started")], "abc"),
            ("never started", [*known, work("c", phase="expired")], "abc"),
            ("other step", [*known, work("c", process_step="test")], "abc"),
            ("no version", [work("a", "a"), dict(review("a"), output_head="b")], ""),
            ("two inputs", [work("a", "c"), work("b", "c")], ""),
            ("two results", [work("a", "b"), work("a", "c")], ""),
            ("cycle", [work("a", "b"), work("b", "a")], ""),
            ("cycle beside a line", [work("a", "b"), work("x", "y"), work("y", "x")], ""),
            ("cycle behind a line", [work("a", "b"), work("b", "c"), work("c", "b")], ""),
            ("separate lines", [work("a", "b"), work("x", "y")], ""),
            ("review outside", [*known, review("z")], ""),
            ("next order outside", [*known, work("z", phase="started", process_step="scope")], ""),
            *((phase, [*known, work("c", phase=phase, **step)], "")
              for phase in ("submitted", "confirmed", "received") for step in ({}, dict(process_step="build"))),
        ):
            with self.subTest(name):
                self.assertEqual(bridge._line(jobs), list(line))
                if not line:
                    for job in jobs:
                        for phase in ("confirmed", "received"):  # Never a verdict, and never an old receipt as current.
                            self.assertIsNone(self.shown(bridge._line(jobs), job["target"], phase)[0])

    def test_a_verdict_is_shown_only_for_the_newest_version(self):
        line = ["a", "b", "c"]
        for decision in ("pass", "fail"):
            self.assertEqual(self.shown(line, "c", "confirmed", decision), (decision, False))
            self.assertEqual(self.shown(line, "c", "received", decision), (decision, ("a", "c")))
            for old in ("a", "b"):
                self.assertEqual(self.shown(line, old, "confirmed", decision), (None, False))
                self.assertEqual(self.shown(line, old, "received", decision), (decision, ("a", old)))
            self.assertEqual(self.shown([], "c", "confirmed", decision), (None, False))
            self.assertEqual(self.shown([], "c", "received", decision), (None, None))
        for name, job, head in (("made", self.work("b", "c"), "c"),
                                ("unnamed", self.work("c", process_step="test"), None)):
            with self.subTest(name):  # A receipt that names no version is unknown, not one on the newest version.
                shown = bridge._acceptance(dict(job, received=5), line, 9)
                self.assertEqual(shown and (shown["base"], shown["head"]), head and ("a", head))

    def test_a_replaced_order_leaves_no_pass_on_the_page(self):
        d = self.d
        d.first_build({})
        d.round_step("test", "test.1")
        d.round_step("observe", "observe.1", decision="pass")
        rows, _, text = self.page(d.g)
        self.assertEqual(rows["observe.1"]["accepted"], "current")
        self.assertIn('badge good">合格', text)
        with closing(sqlite3.connect(d.g.path)) as db, db:  # The next order starts from a version nothing here made.
            data = json.loads(db.execute("SELECT data FROM gui_jobs WHERE operation='test.1'").fetchone()[0])
            data.update(target="f" * 40)
            db.execute("UPDATE gui_jobs SET data=? WHERE operation='test.1'", (json.dumps(data),))
        rows, _, text = self.page(d.g)
        self.assertEqual({(r["revision"], r["verdict"]) for r in rows.values()}, {(None, None)})
        self.assertNotIn('badge good">合格', text)

    def test_old_reviews_never_read_as_a_pass_on_the_page(self):
        d = self.d
        held = d.replaced_review("confirmed")  # observe.1 passed the first version, then build.2 moved it.
        rows, _, text = self.page(d.g)
        self.assertEqual((rows["observe.1"]["accepted"], rows["observe.1"]["verdict"]), ("none", None))
        self.assertNotIn('badge good">合格', text)
        d.release(held)  # The review that no longer counts is withdrawn and leaves nothing to take over.
        row = {s["title"]: s for s in self.snap(d.g)["sessions"]}["observe.1"]
        self.assertEqual((row["state"], row["verdict"], row["next"]), ("stopped", None, None))


ISSUE, ASK = "https://github.com/example/project/issues/1", "merge sample-B"
V1, V2 = {"head": "h1", "base": "b1"}, {"head": "h2", "base": "b1"}


class Questions(Page):
    """Records made with the public functions, read beside the ledger by the real page."""
    def setUp(self):
        self.g, self.now, self.posts, self.text = self.relay(), 1, [], "b"
        self.g.offer(gui.task_for("one"), brief=replace(gui.BRIEF, request="one", remaining="one"))
        self.g.now = 400
        self.record, self.pending = self.open("pending.db")
        self.patrol()

    def open(self, name, issues=(ISSUE,)):
        path = self.g.path.with_name(name)
        watch = Watch(path, [*issues], ["owner"], mode="trial", clock=lambda: self.now)
        return path, Pending(watch)

    def patrol(self, handled=True, pending=None):
        """Read the Issue. The host handles each post as something other than an instruction, or not yet."""
        watch, self.now = (pending or self.pending).watch, self.now + 1
        row = lambda at, body="b", **kw: dict(user={"login": "owner"}, body=body, created_at=at, updated_at=at, **kw)
        issue = lambda url: row("1970-01-01T00:00:00Z", html_url=url, title="t", comments=len(self.posts))
        confirm = lambda item: handled and dict(
            {k: item[k] for k in ("reference", "version", "observation")}, dismiss="目的か回答") or None
        watch.patrol(lambda url: (issue(url), [row(f"1970-01-01T00:00:00.{at:03}Z", self.text, id=at, html_url=f"{url}#issuecomment-{at}")
                                          for at in self.posts]), confirm,
                     {"workers": ["w"], "observed": {}, "tasks": []}, begun=watch.begin())

    def post(self, **kw):
        self.now += 1
        self.posts.append(self.now)
        self.patrol(**kw)
        return f"{ISSUE}#issuecomment-{self.posts[-1]}"

    def hold(self, operation=ASK, pending=None, **changes):
        self.now += 1
        return (pending or self.pending).hold(dict(dict(
            operation=operation, task=None, target=V1, reason="decision", grounds="合流は許可が必要", release="利用者の回答",
            next="integration", requires=[], steps=["合流"], adoption=None, decider="Owner-1",
            question="この版を合流してよいか"), **changes))

    def answer(self, value="yes", target=V1, operation=ASK, **changes):
        self.now += 1
        self.pending.answer(dict(dict(operation=operation, value=value, target=target, by="Owner-1", scope="この版だけ",
                                      reference=f"chat:{self.now}", version=None, observation=None,
                                      issued=self.now), **changes))

    def resume(self, operation=ASK, done=False):
        self.now += 2
        refs = [ISSUE, *(f"{ISSUE}#issuecomment-{at}" for at in self.posts)]
        with transaction(self.record) as db:
            read = {r["ref"]: r["seen"] for r in db.execute("SELECT ref,seen FROM refs") if r["ref"] in refs}
            db.execute("UPDATE sources SET checked=?", (self.now,))
        return self.pending.resume({operation: dict(target=V1, checks={}, steps={"合流": done}, read=read)},
                                   {"workers": ["w"], "observed": {}, "tasks": []}, since=self.now - 1)

    def snap(self, g, *projects, now=None, viewer="Owner-1", pending=None):
        pairs = [(PROJECT, self.record)] if pending is None else pending
        before = {p.name: sha256(p.read_bytes()).digest() for p in g.path.parent.iterdir()}
        data = bridge.snapshot(g.path, *IDS, projects or (PROJECT,), "pc-1", pending=pairs, viewer=viewer,
                               clock=lambda: now or g.now)
        self.assertEqual({p.name: sha256(p.read_bytes()).digest() for p in g.path.parent.iterdir()}, before)
        return data

    def open_rows(self, **kw):
        rows, shown, text = self.page(self.g, **kw)
        self.assertIn("one", rows)
        return {k: r for k, r in rows.items() if r["question"]}, shown, text

    def assertNotAsked(self):
        rows, _, text = self.page(self.g)
        self.assertEqual(list(rows), ["one"])
        self.assertIn("1件　回答待ち 0件", text)
        self.assertNotIn("この版を合流してよいか", text)

    def test_my_question_is_first_until_it_is_answered(self):
        self.assertNotAsked()
        self.hold()
        self.hold("a-other", decider="someone")
        rows, shown, text = self.page(self.g)
        self.assertEqual(list(rows), [ASK, "a-other", "one"])
        mine = rows[ASK]
        self.assertEqual((mine["reply"], mine["state"], mine["next"]["name"], mine["notes"]),
                         ("mine", "waiting_reply", "Owner-1", []))
        self.assertEqual(mine["question"], dict(open=True, id=ASK + " 1", version="head=h1 base=b1", text="この版を合流してよいか"))
        self.assertEqual((rows["a-other"]["reply"], rows["one"]["reply"]), ("other", None))
        for label in ("回答待ち", "自分の回答", "必要"):
            self.assertIn(label, shown[ASK])
        self.assertIn("自分以外が回答", shown["a-other"])
        self.assertIn("3件　回答待ち 2件", text)
        self.assertIn("自分の回答が必要 1件以上（不明 1件）", text)
        self.assertIn("この版を合流してよいか", text)
        self.pending.asked(ASK, 1, "chat:asked")  # Having been put to the person is not an answer.
        self.assertEqual(self.open_rows()[0][ASK]["reply"], "mine")
        self.answer()
        self.assertEqual(list(self.open_rows()[0]), ["a-other"])

    def test_who_looks(self):
        self.hold()
        for viewer, reply in (("owner-1", "mine"), ("Owner-1", "mine"), ("Owner", "other"), (None, None)):
            with self.subTest(viewer):
                rows, _, text = self.open_rows(viewer=viewer)
                self.assertEqual(rows[ASK]["reply"], reply)
        self.assertIn("自分の回答が必要 不明 2件", text)
        for viewer in ("", " x", "x\u200by"):
            with self.subTest(viewer), self.assertRaisesRegex(ValueError, "viewer"):
                self.snap(self.g, viewer=viewer)

    def test_settled_questions_are_not_open(self):
        def refused():
            self.answer("no")
        def resumed():
            self.answer()
            self.assertEqual(len(self.resume()["resumed"]), 1)
        def done():
            self.assertEqual(len(self.resume(done=True)["done"]), 1)
        def conflicting():
            self.answer(reference="chat:1", issued=2)
            self.answer("no", reference="chat:1", issued=2)
        def barred():  # The decider was to go on after a refusal, so a yes from them would not count.
            self.hold(next="Owner-1", decider="else")
            self.hold()
            self.answer("no", by="else", reference="chat:1", issued=2)
            self.answer("no", V2, by="else", reference="chat:1", issued=2, correct=True)
        for case in (refused, resumed, done, conflicting, barred):
            with self.subTest(case.__name__):
                self.record, self.pending = self.open(case.__name__ + ".db")
                self.patrol()
                self.hold()
                self.assertEqual(list(self.open_rows()[0]), [ASK])
                case()
                self.assertNotAsked()

    def test_denied_and_read_failure_ask_nobody_without_a_question(self):
        self.hold(reason="denied", refusal="r1", decider=None, question=None)
        self.hold("read", reason="unavailable", decider=None, question=None)
        self.assertNotAsked()

    def test_another_version_is_another_question(self):
        self.hold()
        self.hold(target=V2, question="新しい版を合流してよいか")
        rows, _, text = self.open_rows()
        self.assertEqual(rows[ASK]["question"]["id"], ASK + " 2")
        self.assertEqual(rows[ASK]["question"]["version"], "head=h2 base=b1")
        self.assertNotIn("この版を合流してよいか", text)
        self.answer(target=V1)  # It answers the earlier version only.
        self.assertEqual(list(self.open_rows()[0]), [ASK])
        self.answer(target=V2)
        self.assertNotAsked()

    def answer_by_post(self):
        ref = self.post()
        with transaction(self.record) as db:
            version, seen = db.execute("SELECT current,seen FROM refs WHERE ref=?", (ref,)).fetchone()
        self.answer(reference=ref, version=version, observation=seen, issued=None)

    def test_a_resumed_operation_asks_nobody(self):
        self.hold()
        self.answer_by_post()
        self.assertEqual(len(self.resume()["resumed"]), 1)
        self.posts.clear()
        self.patrol()  # The host has to stop it first.
        self.assertNotAsked()

    def test_a_removed_answer_opens_the_question_again(self):
        self.hold()
        self.answer_by_post()
        self.assertNotAsked()
        self.posts.clear()
        self.patrol()
        self.assertEqual(self.open_rows()[0][ASK]["question"]["id"], ASK + " 2")

    def test_a_post_nobody_handled_may_be_the_answer(self):
        self.hold()
        self.post(handled=False)
        rows, shown, text = self.page(self.g)
        self.assertEqual((rows[ASK]["state"], rows[ASK]["question"], rows[ASK]["reply"]), (None, None, None))
        self.assertEqual(rows[ASK]["stop"]["reason"], "post-unread")
        self.assertIn("2件　回答待ち 0件　要確認 1件", text)
        self.assertNotIn("この版を合流してよいか", text)
        self.patrol()
        self.assertEqual(list(self.open_rows()[0]), [ASK])
        self.text = "edited"
        self.patrol(handled=False)
        self.assertEqual(self.page(self.g)[0][ASK]["stop"]["reason"], "post-unread")

    def test_the_least_recently_read_issue_dates_the_question(self):
        other = ISSUE[:-1] + "2"
        self.record, self.pending = self.open("two.db", (ISSUE, other))
        self.patrol()
        self.hold()
        for late, early in ((ISSUE, other), (other, ISSUE)):
            for checked, shown in ((3, "1970-01-01T00:00:00.003Z"), (None, None)):
                with self.subTest(early=early, checked=checked):
                    with transaction(self.record) as db:
                        db.execute("UPDATE sources SET checked=9 WHERE url=?", (late,))
                        db.execute("UPDATE sources SET checked=? WHERE url=?", (checked, early))
                    row = self.open_rows()[0][ASK]
                    self.assertEqual((row["observed_at"], row["fresh"]), (shown, shown is not None))

    def test_an_old_or_missing_read_of_the_issue_is_not_current(self):
        self.hold()
        checked = self.now - 1
        for now, fresh in ((checked + 900_000, True), (checked + 900_001, False)):
            self.assertEqual(self.open_rows(now=now)[0][ASK]["fresh"], fresh)
        self.assertIn("観測が古く", self.open_rows(now=checked + 900_001)[1][ASK])
        self.record, self.pending = self.open("unread.db")
        self.hold()
        rows, shown, _ = self.open_rows()
        self.assertFalse(rows[ASK]["fresh"])
        self.assertIn("観測なし", shown[ASK])

    def test_a_clock_behind_the_record_is_refused(self):
        other = ISSUE[:-1] + "2"
        for name, issues in (("held", (ISSUE,)), ("read", (ISSUE, other)), ("first", (ISSUE, other))):
            with self.subTest(name):
                self.now = 1
                self.record, self.pending = self.open(name + ".db", issues)
                self.patrol()
                checked = self.now
                if name == "held":  # Recorded after the last complete reading.
                    self.now = 950_000
                self.hold()
                last = self.now
                if name != "held":  # Only one of the Issues was read again, so the older reading is shown.
                    last = 950_000
                    with transaction(self.record) as db:
                        db.execute("UPDATE sources SET checked=? WHERE url=?",
                                   (last, other if name == "read" else ISSUE))
                for now in (400, last - 1):
                    with self.assertRaisesRegex(ValueError, "later than the clock"):
                        self.snap(self.g, now=now)
                row = self.open_rows(now=last)[0][ASK]
                self.assertEqual((row["observed_at"], row["fresh"]), (bridge._iso(checked, last), False))

    def test_the_record_alone_is_only_read(self):
        self.hold()
        uses = []
        connect = sqlite3.connect
        with patch("pending_decision.sqlite3.connect", lambda *a, **kw: uses.append((a[0], kw)) or connect(*a, **kw)):
            self.assertEqual([row["operation"] for row in standing(self.record)[2]], [ASK])
        self.assertTrue(uses and all(name.endswith("?mode=ro") and kw["uri"] for name, kw in uses))
        with closing(sqlite3.connect(self.record)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
        folder = self.record.parent
        for beside in ((), ("wal",), ("shm",)):
            extra = [folder / f"{self.record.name}-{name}" for name in beside]
            for path in extra:
                path.touch()
            before = sorted(p.name for p in folder.iterdir())
            with self.subTest(beside), self.assertRaisesRegex(ValueError, "closed WAL record"):
                standing(self.record)
            self.assertEqual(sorted(p.name for p in folder.iterdir()), before)
            for path in extra:
                path.unlink()

    def test_arguments_are_not_split_into_letters(self):
        self.hold()
        for pending in (["ab"], "ab", [(PROJECT,)],
                        [(PROJECT, self.record, "x")], [(1, self.record)], {PROJECT: 1}, None):
            with self.subTest(pending=pending), self.assertRaisesRegex(ValueError, "a project and its record"):
                bridge.snapshot(self.g.path, *IDS, [PROJECT, "a"], "pc-1", pending=pending, clock=lambda: self.g.now)
        for viewer in (123, "", " x", "a\nb", ["Owner-1"]):
            with self.subTest(viewer=viewer), self.assertRaisesRegex(ValueError, "viewer name"):
                self.snap(self.g, viewer=viewer)

    def test_text_the_record_allows_does_not_break_the_page(self):
        self.hold(" x\ufeff", question="\n はい？ ", grounds=" g ", release="\ufeff", target={" head": "h "})
        self.hold("x")
        rows, _, _ = self.page(self.g)
        self.assertEqual(len([r for r in rows if r == "x"]), 1)
        sessions = self.snap(self.g)["sessions"][1:]
        self.assertEqual([s["title"] for s in sessions], ["x", "x"])
        self.assertEqual(len({s["session"] for s in sessions}), 2)
        self.assertEqual(sessions[0]["question"]["text"], "はい？")

    def test_broken_row_hides_only_its_own_question(self):
        self.hold()
        self.hold("other")
        with transaction(self.record) as db:
            db.execute("UPDATE log SET data='{\"secret' WHERE kind='held' AND ref=?", (ASK,))
        rows, _, text = self.page(self.g)
        self.assertEqual((rows[ASK]["state"], rows[ASK]["question"], rows[ASK]["stop"]["reason"]),
                         (None, None, "record-unusable"))
        self.assertTrue(rows["other"]["question"]["open"])
        self.assertNotIn("secret", text)

    def test_projects_are_named_by_the_caller(self):
        self.hold()
        host = Supervisor(self.g.host.ledger, *IDS, "app-2", verify=lambda j: True, clock=lambda: 11)
        for actor, (_, family) in gui.ACTORS.items():
            host.bind(gui.Peer(actor, 1), gui.candidate(actor, gui.TASK).route, family, 610)
        other, pending = self.open("other.db")
        self.patrol(pending=pending)
        self.hold(pending=pending)
        both = [(PROJECT, self.record), ("app-2", other)]
        rows = self.snap(self.g, PROJECT, "app-2", pending=both)["sessions"]
        self.assertEqual([(s["project"], s["title"]) for s in rows if s["question"]], [(PROJECT, ASK), ("app-2", ASK)])
        for pairs in (both, [(PROJECT, self.record)] * 2, [(PROJECT, self.record), (PROJECT, other)],
                      [("secret-app", self.g.path.with_name("none"))]):
            with self.assertRaises(ValueError) as caught:
                self.snap(self.g, pending=pairs)
            self.assertNotRegex(str(caught.exception), "secret|app-2|merge")
        with self.assertRaisesRegex(ValueError, "one pending record"):
            self.snap(self.g, PROJECT, "app-2", pending=[(PROJECT, self.record), ("app-2", self.record)])
        alias = self.record.parent / ".." / self.record.parent.name / self.record.name
        with self.assertRaisesRegex(ValueError, "one pending record"):
            self.snap(self.g, PROJECT, "app-2", pending=[(PROJECT, self.record), ("app-2", alias)])

    def run_main(self, ledger, record, *more):
        output, error = self.g.path.with_name("out.json"), io.StringIO()
        with redirect_stderr(error), patch.dict(bridge.snapshot.__kwdefaults__, clock=lambda: self.g.now):
            code = bridge.main([str(ledger), str(output), *IDS, PROJECT, "--environment", "pc-1",
                                "--pending", PROJECT, str(record), *more])
        return code, error.getvalue(), output

    def test_one_unreadable_side_writes_nothing(self):
        self.hold()
        broken, empty = self.g.path.with_name("broken"), self.g.path.with_name("empty")
        broken.write_bytes(self.record.read_bytes()[:5000])
        empty.touch()
        missing = self.g.path.with_name("missing")
        for ledger, record in ((self.g.path, missing), (self.g.path, broken), (self.g.path, empty),
                               (self.g.path, self.g.path), (missing, self.record), (broken, self.record)):
            with self.subTest(ledger=ledger.name, record=record.name):
                code, error, output = self.run_main(ledger, record)
                self.assertEqual(code, 1)
                self.assertIn("snapshot not written", error)
                self.assertFalse(output.exists() or missing.exists())
        for name, change in (("blank", "DELETE FROM settings"),
                             ("deep", f"UPDATE settings SET authors='{'[' * 100_000}'"),
                             ("wal", "PRAGMA journal_mode=WAL")):
            with self.subTest(name):
                broken.write_bytes(self.record.read_bytes())
                with closing(sqlite3.connect(broken)) as db, db:
                    db.execute(change)
                before = sorted(p.name for p in broken.parent.iterdir())
                code, error, output = self.run_main(self.g.path, broken)
                self.assertEqual((code, sorted(p.name for p in broken.parent.iterdir())), (1, before))
                self.assertIn("snapshot not written", error)
        for locked in (self.g.path, self.record):
            with self.subTest(locked=locked.name), closing(sqlite3.connect(locked, isolation_level=None)) as db:
                db.execute("BEGIN EXCLUSIVE")
                code, _, output = self.run_main(self.g.path, self.record)
                self.assertEqual((code, output.exists()), (1, False))
        with patch.dict("sys.modules", pending_decision=None):  # A copy without tools/ cannot read the record.
            self.assertEqual(self.run_main(self.g.path, self.record)[0], 1)
        code, error, output = self.run_main(self.g.path, self.record, "--viewer", "Owner-1")
        self.assertEqual((code, error), (0, ""))
        html = output.with_suffix(".html")
        node("uncode/view.mjs", str(output), str(html))
        self.assertIn("自分の回答が必要 1件以上", html.read_text(encoding="utf-8"))

    def test_repeated_reads_do_not_grow_the_import_path(self):
        self.hold()
        tools = str(ROOT / "tools")
        with patch("sys.path", [p for p in __import__("sys").path if p != tools]):
            for _ in range(2):
                self.snap(self.g)
                self.assertEqual(__import__("sys").path.count(tools), 1)

    def test_without_a_record_nothing_changes(self):
        self.hold()
        data = self.snap(self.g, pending=(), viewer=None)
        self.assertEqual(data, bridge.snapshot(self.g.path, *IDS, [PROJECT], "pc-1", clock=lambda: self.g.now))
        self.assertEqual((data["viewer"], [s["title"] for s in data["sessions"]]), (None, ["one"]))


if __name__ == "__main__":
    unittest.main()
