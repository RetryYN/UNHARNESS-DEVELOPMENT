"""Real Git and SQLite in temporary folders. Seats, threads and replies are synthetic."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from copy import copy, deepcopy
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

import test_development as cases
import test_work_scope
import worker_dispatch as wd
from gui_relay import _RUNNING, _UNSTARTED

OP = "A-build"


class WorkerDispatch(unittest.TestCase):
    def setUp(self):
        self.repo = test_work_scope.Scope()
        self.addCleanup(self.repo.doCleanups)
        self.repo.setUp()
        self.parent = self.repo.base
        self.repo.base = self.commit("area/target")
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name).resolve()
        now = wd.now_ms()
        data = cases.batch("A", self.repo.root, self.repo.base)
        task, live = data["board"]["tasks"][0], data["live"]["A"]
        data["board"]["workers"] = task["owners"] = data["free"] = ["dev"]
        for grant in live["grants"].values():
            grant["workers"] = ["dev"]
        live["snapshot"]["run"] = wd.dev.identity(task, data["orders"]["A"])["run"]
        live["expires"] = now + 3_600_000
        live["snapshot"]["origin_ms"] = now - 100_000
        cases.receipts(data, "scope", "spec", "red")
        self.control = self.write("control.json", data)
        rule = dict(revision="r1", conditions="c1", version="v1", cases=["repair"], required=["repair"], unit="runs")
        suites = {stage: dict(rule, min_correct=1) for stage in ("implementation", "review")}

        def proofs(name, provider):
            return {stage: dict(suite=dict(rule, stage=stage), actual_model=name + "-model", judged_at=1,
                                route=[provider, name + "-model", "t3-thread", "t3-reply/" + name, "v1"],
                                expires_at=now + 3_600_000, independent=True,
                                trials=[dict(case="repair", correct=True, elapsed_ms=1, usage=1, redos=0)])
                    for stage in suites}

        self.now = now
        seats = {name: dict(family=family, provider=provider, model=name + "-model", epoch=1,
                            thread="thread-" + name, proofs=proofs(name, provider))
                 for name, provider, family in (("lead", "openai", "gpt"), ("dev", "anthropic", "claude"),
                                                ("check", "gemini", "gemini"))}
        permit = dict(request="A", run=live["snapshot"]["run"], step="build", question="q1",
                      deadline=now + 1_800_000, worker="dev", reviewer="check", contributors=[])
        self.config = dict(ledger="ledger.sqlite", control="control.json", ids=["tenant", "contract", "project"],
                           window=[0, now + 7_200_000], runs=5, lead="lead", seats=seats, suites=suites, permits={OP: permit})
        self.host = self.write("host.json", self.config)
        dispatch = wd.Dispatch(self.host)
        self.letter_ticket = dispatch.ticket(self.ack(), "letter", 1)
        self.run_ticket = dispatch.ticket(self.ack(), "run", 1)

    def write(self, name, value):
        path = self.dir / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def supervisor(self, host=None):
        """External supervisor handle for lifecycle actions outside worker_dispatch.py."""
        dispatch = wd.Dispatch(host or self.host)
        ledger = wd.Ledger(dispatch._ledger_path)
        return wd.Supervisor(ledger, *dispatch._ids, verify=dispatch.verify, clock=lambda: wd.now_ms())

    def snapshot_all(self, *, ledger_name="ledger.sqlite", control=None):
        ledger_path = self.dir / ledger_name
        control_path = control or self.control
        exists = ledger_path.exists()
        raw_ledger = ledger_path.read_bytes() if exists else None
        master = []
        tables = {}
        if exists:
            db = sqlite3.connect(ledger_path.as_uri() + "?mode=ro", uri=True)
            try:
                master = [tuple(r) for r in db.execute(
                    "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name")]
                for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
                    rows = [tuple(r) for r in db.execute(f'SELECT * FROM "{name}"')]
                    tables[name] = sorted(rows, key=lambda r: repr(r))
            finally:
                db.close()
        return dict(exists=exists, raw_ledger=raw_ledger, master=master, tables=tables,
                    control=control_path.read_bytes())

    def run_cli(self, *args, host=None):
        """A new object for every command, as after a restart of the supervisor."""
        out = io.StringIO()
        with redirect_stdout(out):
            code = wd.main([str(host or self.host), *args])
        text = out.getvalue()
        return code, text if args[0] == "letter" and not code else json.loads(text)

    def ok(self, *args):
        code, out = self.run_cli(*args)
        self.assertEqual(code, 0, out)
        return out

    def refused(self, reason, *args, **kw):
        code, out = self.run_cli(*args, **kw)
        self.assertEqual(code, 1, out)
        self.assertIn(reason, out["refused"])

    def reply(self, command, value, message, sender="thread-dev", model="dev-model", operation=OP):
        path = self.write(f"reply-{message}.json", value)
        extra = ("--model", model) if command == "result" else ()
        return (command, operation, "--reply", str(path), "--sender", sender, "--message", message, *extra)

    def ack(self, **changed):
        return dict(dict(operation=OP, generation=1), **changed)

    def send(self):
        self.ok("reserve")
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent")

    def begin(self):
        self.send()
        run = self.ok(*self.reply("start", self.ack(), "m-start"))["run"]
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.run_ticket, "--message", "m-run")
        return run

    def edited(self, change):
        """Write a changed copy of the configuration, as a hand edit would."""
        config = deepcopy(self.config)
        change(config)
        self.write("host.json", config)

    def records(self):
        ledger_path = self.dir / "ledger.sqlite"
        if not ledger_path.exists():
            return [], self.control.read_bytes()
        with wd.transaction(ledger_path) as db:
            has = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='dispatch_log'").fetchone()
            log = [tuple(r) for r in db.execute("SELECT * FROM dispatch_log ORDER BY rowid")] if has else []
        return log, self.control.read_bytes()

    def commit(self, path="area/done"):
        (self.repo.root / path).write_bytes(b"built")
        return self.repo.commit()

    def done(self, run, head, **changed):
        return dict(dict(operation=OP, generation=1, run=run, verdict="done", output=head, summary="built",
                         checks=[dict(command="unit", exit=0)], children=[], imported=[]), **changed)

    def phase(self):
        return wd.Dispatch(self.host).job(OP)["phase"]

    def test_one_operation_from_reservation_to_receipt_with_restarts(self):
        self.assertEqual(self.ok("status"), [dict(operation=OP, phase="unreserved", next="reserve")])
        self.assertFalse((self.dir / "ledger.sqlite").exists())
        self.assertEqual(self.ok("reserve")["scheduled"]["dev"]["state"], "reserved")
        self.assertEqual(self.ok("reserve")["assigned"].get("dev", {}).get("operation"), OP)
        letter = self.ok("letter", OP)
        self.assertEqual(letter, self.ok("letter", OP))
        for part in (OP, self.repo.base, "area/", "q1", "build", '"verdict": "done"',
                     "他の系譜の変更を持ち込んだら、受領時に元のコミットか担当を申告してください。"):
            self.assertIn(part, letter)
        self.assertEqual(self.ok("status")[0]["next"], "letter, then sending")
        self.assertEqual(self.ok("sending", OP)["send"], "thread-dev")
        self.assertIn("--undelivered --attempt 1", self.ok("status")[0]["next"])
        for _ in range(2):
            self.ok("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent")
        start = self.reply("start", self.ack(), "m-start")
        first, again = self.ok(*start), self.ok(*start)
        self.assertEqual((first["start"], again["start"], again["run"]), (True, False, first["run"]))
        # The start confirmation can be recovered and is recorded like the letter.
        self.refused("already accepted", "letter", OP)
        row, = self.ok("status")
        self.assertEqual((row["next"], first["run"] in row["text"]), ("sending, for the start confirmation", True))
        early = self.commit()  # Before the confirmation nothing may change, whoever did it.
        self.refused("record the sent run", *self.reply("result", self.done(first["run"], early), "m-early"))
        self.refused("HEAD changed", "sending", OP)
        self.repo.git("checkout", "-q", "--detach", self.repo.base)
        self.assertEqual(self.ok("sending", OP)["text"], row["text"])
        self.refused("unknown send result", "sending", OP)
        self.refused("message ID already used", "sent", OP, "--ticket", self.run_ticket, "--message", "m-sent")  # That was the letter.
        for _ in range(2):
            self.ok("sent", OP, "--ticket", self.run_ticket, "--message", "m-run")
        self.refused("already sent", "sending", OP)
        head = self.commit()
        self.assertEqual(self.ok("status")[0]["next"], "result")
        result = self.reply("result", self.done(first["run"], head), "m-result")
        with patch.object(wd.Supervisor, "confirm", side_effect=OSError("stopped here")):
            self.refused("stopped here", *result)
        self.assertEqual((self.phase(), self.ok("status")[0]["next"]), ("submitted", "result again"))
        for _ in range(2):
            self.assertEqual(self.ok(*result), dict(phase="received", decision="done"))
        self.assertEqual(self.ok("status"), [])
        self.assertEqual(self.ok("reserve")["assigned"], {})
        with wd.transaction(self.dir / "ledger.sqlite") as db:
            self.assertEqual(db.execute("SELECT count(*),sum(actual) FROM portions WHERE actual IS NOT NULL")
                             .fetchone()[:], (1, 1))
            self.assertEqual([r[0] for r in db.execute("SELECT kind FROM dispatch_log ORDER BY rowid")],
                             ["letter sending", "letter sent", "start", "run sending", "run sent", "result"])

    def test_letter_check_cannot_open_run_after_concurrent_start(self):
        self.ok("reserve")
        dispatch = wd.Dispatch(self.host)
        observe = dispatch.observe

        def concurrent_start(job, **options):
            check = observe(job, **options)
            ticket = self.ok("sending", OP)["ticket"]
            self.ok("sent", OP, "--ticket", ticket, "--message", "letter")
            self.ok(*self.reply("start", self.ack(), "ack"))
            return check

        with patch.object(dispatch, "observe", concurrent_start):
            with self.assertRaisesRegex(ValueError, "send target changed"):
                dispatch.sending(OP)
        self.assertEqual(self.ok("sending", OP)["ticket"], self.run_ticket)

    def test_delivery_during_retry_check_prevents_second_send(self):
        self.ok("reserve")
        first = self.ok("sending", OP)["ticket"]
        retry, callback = wd.Dispatch(self.host), wd.Dispatch(self.host)
        observe = retry.observe

        def delivery_between_transactions(job, **options):
            check = observe(job, **options)
            callback.sent(OP, "delivered", first)
            return check

        with patch.object(retry, "observe", delivery_between_transactions):
            with self.assertRaisesRegex(ValueError, "already sent"):
                retry.sending(OP, undelivered="checked the thread", attempt=1, ticket=first)
        log, _ = self.records()
        self.assertEqual([(row[3], row[4]) for row in log],
                         [("letter sending", None), ("letter sent", "delivered")])
        self.assertNotIn("ticket", self.ok("status")[0])

    def test_late_completion_cannot_claim_a_retry_or_start_confirmation(self):
        self.ok("reserve")
        first = self.ok("sending", OP)["ticket"]
        retry = ("sending", OP, "--undelivered", "checked the thread", "--attempt", "1")
        self.refused("stale send ticket", *retry, "--ticket", wd.Dispatch(self.host).ticket(self.ack(generation=2), "letter", 1))
        second = self.ok(*retry, "--ticket", first)["ticket"]
        self.assertEqual(self.ok("status")[0]["ticket"], second)
        before = self.snapshot_all()
        self.refused("stale send ticket", "sent", OP, "--message", "late")
        self.refused("stale send ticket", "sent", OP, "--message", "late", "--ticket", first)
        self.assertEqual(before, self.snapshot_all())
        self.ok("sent", OP, "--message", "letter2", "--ticket", second)
        self.refused("stale send ticket", "sent", OP, "--message", "letter2", "--ticket", first)
        self.ok(*self.reply("start", self.ack(), "ack"))
        run = self.ok("sending", OP)["ticket"]
        before = self.snapshot_all()
        dispatch = wd.Dispatch(self.host)
        other = wd.Dispatch(self.host)
        other._scope = "other"
        for stale in (first, second, dispatch.ticket(self.ack(generation=2), "run", 1),
                      dispatch.ticket(self.ack(operation="other"), "run", 1),
                      other.ticket(self.ack(), "run", 1)):
            self.refused("stale send ticket", "sent", OP, "--message", "late", "--ticket", stale)
        self.assertEqual(before, self.snapshot_all())
        self.ok("sent", OP, "--message", "run1", "--ticket", run)
        self.assertEqual(self.ok("sent", OP, "--message", "run1", "--ticket", run)["recorded"], "existing")

    def test_no_resend_while_the_result_is_unknown(self):
        self.ok("reserve")
        self.refused("no open send", "sent", OP, "--ticket", self.letter_ticket, "--message", "m-early")
        self.refused("not started", *self.reply("result", self.done("none", self.repo.base), "m-early"))
        self.ok("sending", OP)
        again = ("sending", OP, "--undelivered", "read the thread, no such message")
        for args in (("sending", OP), again, (*again, "--attempt", "2"), ("sending", OP, "--attempt", "1")):
            self.refused("unknown send result", *args)
        self.refused("record the sent letter", *self.reply("start", self.ack(), "m-start"))
        second = self.ok(*again, "--attempt", "1", "--ticket", self.letter_ticket)
        self.assertEqual(second["attempt"], 2)
        self.refused("unknown send result", *again, "--attempt", "1")  # A second caller checked the same attempt.
        self.refused("no message ID", "sent", OP, "--ticket", second["ticket"], "--message", " ")
        self.ok("sent", OP, "--ticket", second["ticket"], "--message", "m-sent")
        self.refused("already sent", *again, "--attempt", "2")
        self.ok(*self.reply("start", self.ack(), "m-start"))
        with patch.object(wd.Dispatch, "part", return_value="letter"):
            self.refused("already sent", "sending", OP)
        with wd.transaction(self.dir / "ledger.sqlite") as db:
            job = json.loads(db.execute("SELECT data FROM gui_jobs").fetchone()[0])
            db.execute("UPDATE gui_jobs SET data=?", (json.dumps(dict(job, phase="submitted")),))
        self.refused("nothing to send in phase submitted", "sending", OP)

    def test_start_requires_the_matching_reply(self):
        self.ok("reserve")
        self.refused("record the sent letter", *self.reply("start", self.ack(), "m-unsent"))
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent")
        for reason, value, message, sender in (
                ("another operation", self.ack(operation="A-test"), "m-1", "thread-dev"),
                ("another generation", self.ack(generation=2), "m-2", "thread-dev"),
                ("another generation", self.ack(generation=True), "m-2", "thread-dev"),
                ("no message ID", self.ack(), " ", "thread-dev"),
                ("not from the assigned worker", self.ack(), "m-3", "thread-check"),
                ("message ID already used", self.ack(), "m-sent", "thread-dev")):
            with self.subTest(reason):
                self.refused(reason, *self.reply("start", value, message, sender))
        self.assertEqual(self.phase(), "offered")
        self.ok(*self.reply("start", self.ack(), "m-start"))
        self.refused("different content", *self.reply("start", self.ack(note="changed"), "m-start"))
        self.refused("message ID already used", "sent", OP, "--ticket", self.run_ticket, "--message", "m-start")

    def test_result_is_checked_against_git_and_the_run(self):
        run = self.begin()
        before = self.records()

        def refuse(reason, message, value, **kw):
            with self.subTest(reason, message=message):
                self.refused(reason, *self.reply("result", value, message, **kw))
                self.assertEqual(self.records(), before)  # A refusal writes nothing.

        refuse("no new commit", "r-0", self.done(run, self.repo.base))
        head = self.commit()
        refuse("another run", "r-1", self.done("other", head))
        refuse("checks did not pass", "r-2", self.done(run, head, checks=[dict(command="unit", exit=1)]))
        for checks in ([], [dict(command=" ", exit=0)], [dict(command="unit", exit=False)]):
            refuse("checks did not pass", "r-3", self.done(run, head, checks=checks))
        for changed in (dict(verdict="fail"), dict(summary=" ")):
            refuse("missing verdict or summary", "r-3", self.done(run, head, **changed))
        for name in ("children", "imported"):
            for people in ([dict(actor="sub", family="gemini")], ["ag"], ["sub"], [["sub"]], [["sub", "unknown"]],
                           [["sub", "不明"]], [["sub", 1]], "ag", {}, None):
                refuse("[actor, family] pairs", "r-3", self.done(run, head, **{name: people}))
        refuse("observed model", "r-4", self.done(run, head), model="other-model")
        refuse("message ID already used", "m-start", self.done(run, head))
        (self.repo.root / "area" / "loose").write_bytes(b"x")
        refuse("uncommitted changes", "r-5", self.done(run, head))
        (self.repo.root / "area" / "loose").unlink()
        outside = self.commit("outside")
        refuse("outside the permitted paths", "r-6", self.done(run, outside))
        self.repo.git("checkout", "-q", "--detach", self.parent)
        refuse("descend", "r-7", self.done(run, self.commit("area/sibling")))
        self.assertEqual(self.phase(), "started")
        # The same message can be read again after a copying mistake.
        self.repo.git("checkout", "-q", "--detach", head)
        refuse("another run", "m-real", self.done("typo", head))
        self.write("host.json", dict(self.config, permits={}))
        refuse("permit withdrawn", "m-real", self.done(run, head))
        self.write("host.json", self.config)
        data = json.loads(before[1])
        data["live"]["A"]["enabled"] = False
        disabled = self.write("control.json", data).read_bytes()
        self.refused("request disabled", *self.reply("result", self.done(run, head), "m-real"))
        self.assertEqual(self.control.read_bytes(), disabled)
        data["live"]["A"]["enabled"] = True
        data["live"]["A"]["snapshot"]["plan"] = "other"
        unusable = self.write("control.json", data).read_bytes()
        self.refused("snapshot.plan", *self.reply("result", self.done(run, head), "m-real"))
        self.assertEqual(self.control.read_bytes(), unusable)
        self.control.write_bytes(before[1])
        with patch.object(wd.Session, "report", side_effect=OSError("stopped here")):
            self.refused("stopped here", *self.reply("result", self.done(run, head), "m-real"))
        self.assertEqual(self.records()[0], before[0])
        self.assertEqual(self.control.read_bytes(), before[1])
        people = dict(children=[["sub1", "claude"]], imported=[["sub2", "gemini"]])
        self.assertEqual(self.ok(*self.reply("result", self.done(run, head, **people), "m-real"))["phase"], "received")
        authors = wd.dev.contributors(wd.dev.snapshot(self.supervisor()), "A", head)
        self.assertEqual(authors, {("dev", "claude"), ("sub1", "claude"), ("sub2", "gemini")})
        self.assertFalse(wd.dev.independent("check", "gemini", authors))

    def test_a_submitted_result_cannot_change(self):
        run = self.begin()
        head = self.commit()
        with patch.object(wd.Supervisor, "confirm", side_effect=OSError("stopped here")):
            self.refused("stopped here", *self.reply("result", self.done(run, head), "m-result"))
        self.refused("cannot change", *self.reply("result", self.done(run, head, summary="other"), "m-second"))

    def test_a_changed_or_expired_permit_stops_every_step(self):
        self.ok("reserve")
        permit = self.config["permits"][OP]
        for change in (
                lambda c: c.update(permits={}), lambda c: c["permits"][OP].update(deadline=self.now - 1000),
                lambda c: c["permits"][OP].update(deadline=permit["deadline"] + 1),
                lambda c: c["permits"][OP].update(step="test"), lambda c: c["permits"][OP].update(reviewer="dev"),
                lambda c: c["permits"][OP].update(question="q2"), lambda c: c["seats"]["dev"].update(model="other"),
                lambda c: c["seats"]["dev"].update(thread="other"),
                lambda c: c["seats"]["check"].update(family="claude"), lambda c: c.update(lead="check"),
                lambda c: c["window"].__setitem__(0, 1),
                lambda c: c["suites"]["implementation"].update(min_correct=0)):
            self.edited(change)
            self.assertIn("permit withdrawn", self.ok("status")[0]["next"])
            self.refused("permit withdrawn", "sending", OP)
        self.write("host.json", self.config)
        job = wd.Dispatch(self.host).job(OP)
        self.assertIn("withdrawn", wd.Dispatch(self.host).problem(dict(job, actor="check")))
        with patch.object(wd, "now_ms", return_value=self.now + 1_800_000):
            self.assertIn("expired", self.ok("status")[0]["next"])
        # Seal an unstarted sending at the deadline on a saved copy, then verify rollback still refuses.
        ledger_path = self.dir / "ledger.sqlite"
        saved_ledger = ledger_path.read_bytes()
        with patch.object(wd, "now_ms", return_value=self.now + 1_800_000):
            self.refused("expired", "sending", OP)
        self.refused("expired", "sending", OP)
        ledger_path.write_bytes(saved_ledger)
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent")
        self.write("host.json", dict(self.config, permits={}))
        before = self.records()
        self.refused("permit withdrawn", *self.reply("start", self.ack(), "m-start"))
        self.assertEqual(self.records(), before)
        self.write("host.json", self.config)
        run = self.ok(*self.reply("start", self.ack(), "m-start"))["run"]
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.run_ticket, "--message", "m-run")
        result = self.reply("result", self.done(run, self.commit()), "m-result")
        late = patch.object(wd, "now_ms", return_value=self.now + 2_400_000)  # The request itself is still open.
        with late:
            self.refused("expired", *result)
            self.assertIn("expired", self.ok("status")[0]["next"])
        with patch.object(wd.Supervisor, "confirm", side_effect=OSError("stopped here")):
            self.refused("stopped here", *result)
        with late:  # Handed in on time, so an interruption does not lose it.
            self.assertEqual(self.ok(*result)["phase"], "received")

    def test_a_changed_or_stopped_request_sends_nothing(self):
        self.ok("reserve")
        booked = json.loads(self.control.read_bytes())

        def write(change):
            data = deepcopy(booked)
            change(data)
            self.write("control.json", data)

        def order(**changes):
            return lambda d: d["orders"]["A"].update(changes)

        def live(**changes):
            return lambda d: d["live"]["A"].update(changes)

        def snapshot(**changes):
            return lambda d: d["live"]["A"]["snapshot"].update(changes)

        def grant(**changes):
            return lambda d: d["live"]["A"]["grants"]["build"].update(changes)

        def board(**changes):
            return lambda d: d["board"]["tasks"][0].update(changes)

        # The first ones are repeated at every step.
        changes = (snapshot(holds={"build": "security"}), order(paths=["outside/"]), live(enabled=False),
                   grant(remaining="less"), lambda d: d["live"]["A"]["grants"].update(build=None),
                   order(root=str(self.repo.root / "area")), order(reference="issue-2"),
                   order(head=self.parent), order(base=self.parent), order(target="release"),
                   lambda d: d["orders"].pop("A"), board(title="other work"), board(state="done"),
                   lambda d: d["board"]["tasks"].clear(), live(enabled=1), live(expires=self.now - 1),
                   lambda d: d["live"].pop("A"), snapshot(run="process:other"), snapshot(plan="other"),
                   snapshot(target="other"), lambda d: d["live"]["A"].pop("grants"),
                   lambda d: d["live"]["A"]["grants"].pop("build"),
                   lambda d: d["live"]["A"]["snapshot"]["attempts"][1].update(cause="目的と期待が不一致"),
                   grant(operation="A-other"), grant(question="q2"), grant(workers=["check"]), grant(previous="A-old"))

        def every_step_refuses(*steps, limit=5):
            ledger_path = self.dir / "ledger.sqlite"
            for number, change in enumerate(changes[:limit]):
                with self.subTest(number=number, steps=len(steps)):
                    saved = ledger_path.read_bytes() if number == 15 else None
                    before_snap = self.snapshot_all() if number == 15 else None
                    write(change)
                    before = self.records()
                    for step in steps:
                        self.refused("request changed or stopped", *step)
                    if number < 5:
                        self.assertIn("request changed or stopped", self.ok("status")[0]["next"])
                    if saved is not None:
                        after_snap = self.snapshot_all()
                        self.assertEqual(
                            {k: v for k, v in after_snap["tables"].items() if k != "gui_job_seals"},
                            {k: v for k, v in before_snap["tables"].items() if k != "gui_job_seals"})
                        self.assertTrue(after_snap["tables"].get("gui_job_seals"))
                        ledger_path.write_bytes(saved)
                    else:
                        self.assertEqual(self.records(), before)
            write(lambda d: None)

        every_step_refuses(("letter", OP), limit=None)
        write(order(paths=["outside/"]))  # Changed after the check: the letter still never shows another scope.
        with patch.object(wd.Dispatch, "ready"):
            self.refused("not the booked order", "letter", OP)
        every_step_refuses(("sending", OP))
        self.ok("sending", OP)
        write(changes[0])
        self.ok("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent")  # What already happened is still recorded.
        every_step_refuses(("letter", OP), self.reply("start", self.ack(), "m-start"))
        run = self.ok(*self.reply("start", self.ack(), "m-start"))["run"]
        every_step_refuses(("sending", OP))  # The confirmation lets the worker change files.
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.run_ticket, "--message", "m-run")
        result = self.reply("result", self.done(run, self.commit()), "m-result")
        every_step_refuses(result, limit=0)
        write(live(enabled=False))
        self.refused("request changed or stopped", *result)
        write(lambda d: d["board"]["tasks"][0].update(priority=1))  # The order of work is not part of the request.
        with patch.object(wd.Supervisor, "confirm", side_effect=OSError("stopped here")):
            self.refused("stopped here", *result)
        self.assertEqual(self.phase(), "submitted")
        submitted = json.loads(self.control.read_bytes())
        self.write("control.json", dict(submitted, live=dict(A=dict(submitted["live"]["A"], enabled=False))))
        self.assertIn("request disabled", self.ok("status")[0]["next"])
        self.refused("request disabled", *result)
        self.write("control.json", submitted)
        self.assertEqual(self.ok("status")[0]["next"], "result again")
        self.assertEqual(self.ok(*result)["phase"], "received")

    def test_a_refused_start_does_not_use_up_the_reply(self):
        self.send()
        loose = self.repo.root / "area" / "loose"
        loose.write_bytes(b"x")
        before = self.records()
        self.refused("unattributed worktree edits", *self.reply("start", self.ack(typo="x"), "m-start"))
        self.assertEqual(self.records(), before)
        loose.unlink()
        self.ok(*self.reply("start", self.ack(), "m-start"))

    def test_the_connection_stays_as_booked(self):
        def moved(actor, epoch=2):
            self.edited(lambda c: c["seats"][actor].update(epoch=epoch))

        self.ok("reserve")
        moved("dev")
        self.assertIn("connection changed", self.ok("status")[0]["next"])
        self.refused("connection changed", "sending", OP)
        self.refused("still uses epoch 1", "reserve")  # Binding it would strand the booking.
        self.write("host.json", self.config)
        run = self.begin()
        moved("dev")
        result = self.reply("result", self.done(run, self.commit()), "m-result")
        before = self.records()
        self.refused("connection changed", *result)
        self.refused("still uses epoch 1", "reserve")
        moved("lead")
        self.assertIn("inactive connection: lead", self.ok("status")[0]["next"])
        self.refused("inactive connection: lead", *result)
        self.assertEqual(self.records(), before)
        # The supervisor binds the new connection and confirms the same run. Then the seat may follow.
        moved("dev")
        dispatch = wd.Dispatch(self.host)
        sup = self.supervisor()
        sup.bind(dispatch.peer("dev"), dispatch.route("dev"), "claude", self.config["window"][1])
        self.refused("connection changed", *result)
        sup.reconnect(dispatch.peer("dev"), OP, 1, run, evidence="same-run")
        self.ok("reserve")
        self.assertEqual(self.ok(*result)["phase"], "received")

    def test_a_later_booking_does_not_accept_the_former_permit(self):
        self.ok("reserve")
        dispatch = wd.Dispatch(self.host)
        job, permit = dispatch.job(OP), self.config["permits"][OP]
        own, other = dispatch.terms(OP, permit), "permit:other"

        def problem(operation, *evidence):
            return dispatch.problem(dict(job, operation=operation, brief=dict(job["brief"], evidence=evidence)))

        dispatch.config["permits"]["A-build-2"] = permit
        self.assertIsNone(problem(OP, other, "stop", own))
        for operation, evidence in ((OP, (own, "stop", other)), ("A-build-2", (own,)), (OP, ())):
            self.assertIn("permit withdrawn", problem(operation, *evidence))
        reviewer = dict(actor="check", family="gemini", route=dispatch.route("check").key())
        for wrong in (dict(family="gpt"), dict(route="other"), reviewer):
            self.assertIn("permit withdrawn", dispatch.problem(dict(job, **wrong)))

    def test_a_seat_bound_by_mistake_is_not_kept(self):
        def invalid_step(config):
            config["seats"]["dev"]["family"] = "gpt"
            config["permits"][OP]["step"] = "test"

        before = self.snapshot_all()
        self.edited(invalid_step)
        self.refused("only the build step", "reserve")
        self.assertEqual(self.snapshot_all(), before)

        # Register a mistaken seat via a valid reserve (no permits) so the ledger records dev as gpt.
        def mistaken_valid(config):
            config["seats"]["dev"]["family"] = "gpt"
            config["permits"] = {}

        self.edited(mistaken_valid)
        self.assertEqual(self.ok("reserve")["assigned"], {})
        self.write("host.json", self.config)
        self.refused("the seat of dev changed", "reserve")
        self.edited(lambda c: c["seats"]["dev"].update(model="other", family="gpt"))
        self.refused("the seat of dev changed", "reserve")
        self.edited(lambda c: c["seats"]["dev"].update(epoch=0))
        self.refused("invalid epoch of dev", "reserve")
        self.edited(lambda c: c["seats"]["dev"].update(epoch=2, family="unknown"))
        self.refused("unknown family of dev", "reserve")
        self.edited(lambda c: c["seats"]["dev"].update(epoch=2))
        self.assertEqual(self.ok("reserve")["scheduled"]["dev"]["state"], "reserved")
        self.assertEqual(wd.Dispatch(self.host).job(OP)["family"], "claude")
        self.edited(lambda c: (c["seats"]["dev"].update(epoch=2), c["seats"].pop("check")))
        self.assertIn("permit withdrawn", self.ok("status")[0]["next"])  # A broken entry does not hide the state.
        self.edited(lambda c: (c["seats"]["dev"].update(epoch=2), c["seats"].pop("lead")))
        self.assertEqual(self.ok("status")[0]["next"], "missing seat: lead")
        self.refused("missing seat: lead", "sending", OP)
        self.edited(lambda c: c["seats"]["dev"].pop("epoch"))
        self.assertIn("connection changed", self.ok("status")[0]["next"])

    def test_the_deadline_itself_is_too_late(self):
        until = self.config["permits"][OP]["deadline"]

        def at(ms):
            return patch.object(wd, "now_ms", return_value=ms)

        def last_moment(*args, unstarted=True):
            if unstarted:
                ledger_path = self.dir / "ledger.sqlite"
                saved_ledger = ledger_path.read_bytes()
                with at(until):
                    self.refused("expired", *args)
                with at(until - 1):
                    self.refused("expired", *args)
                ledger_path.write_bytes(saved_ledger)
                with at(until - 1):
                    return self.ok(*args)
            with at(until):
                self.refused("expired", *args)
            with at(until - 1):
                return self.ok(*args)

        self.ok("reserve")
        last_moment("letter", OP)
        last_moment("sending", OP)
        self.ok("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent")
        run = last_moment(*self.reply("start", self.ack(), "m-start"))["run"]
        last_moment("sending", OP, unstarted=False)
        self.ok("sent", OP, "--ticket", self.run_ticket, "--message", "m-run")
        last_moment(*self.reply("result", self.done(run, self.commit()), "m-result"), unstarted=False)
        # An approval of the worker can end before the work. It limits only the start.
        job = dict(phase="offered", expires=self.now, brief=dict(deadline=until))
        dispatch = wd.Dispatch(self.host)
        booked = dict(dispatch.job(OP), **job)
        booked["brief"] = dict(dispatch.job(OP)["brief"])
        with at(self.now):
            self.assertIn("expired", dispatch.problem(booked))
            self.assertIsNone(dispatch.problem(dict(booked, phase="started")))

    def test_the_booking_ends_with_the_grading_record_of_the_worker(self):
        until = self.now + 60_000
        self.edited(lambda c: c["seats"]["dev"]["proofs"]["implementation"].update(expires_at=until))
        self.ok("reserve")
        self.assertEqual(wd.Dispatch(self.host).job(OP)["brief"]["deadline"], until)
        with patch.object(wd, "now_ms", return_value=until):
            self.refused("expired", "sending", OP)

    def test_only_a_matching_grading_record_is_booked(self):
        def proof(seat, stage="implementation", **changes):
            return lambda c: c["seats"][seat]["proofs"][stage].update(changes)

        failed = [dict(case="repair", correct=False, elapsed_ms=1, usage=1, redos=0)]
        for epoch, (reason, change) in enumerate((
                ("benchmark-route", lambda c: c["seats"]["dev"].update(model="unjudged")),
                ("benchmark-unmeasured", lambda c: c["seats"]["dev"].update(proofs={})),
                ("benchmark-suite", lambda c: c["seats"]["dev"]["proofs"].update(
                    implementation=c["seats"]["dev"]["proofs"]["review"])),
                ("benchmark-suite", lambda c: c["suites"]["implementation"].update(revision="r2")),
                ("benchmark-route", proof("dev", actual_model="other")),
                ("benchmark-independence", proof("dev", independent=False)),
                ("benchmark-required", proof("dev", trials=failed)),
                ("benchmark-time", proof("dev", judged_at=self.now + 3_000_000)),
                ("no-review-route", proof("check", "review", trials=failed)),
                ("no-review-route", lambda c: c["seats"]["check"].update(proofs={}))), 1):
            def reconnected(config):
                change(config)
                for seat in config["seats"].values():
                    seat["epoch"] = epoch

            with self.subTest(reason, epoch=epoch):
                self.edited(reconnected)
                out = self.ok("reserve")
                self.assertFalse(out["assigned"])
                self.assertIn(reason, json.dumps(out["held"]))

    def test_earlier_contributors_leave_no_independent_reviewer(self):
        self.edited(lambda c: c["permits"][OP].update(contributors=[["someone", "gemini"]]))
        self.assertIn("no-review-route", json.dumps(self.ok("reserve")["held"]))
        # The reviewer is of the family of the worker, who is not yet in the ledger.
        self.edited(lambda c: c["seats"]["check"].update(family="claude", epoch=2))
        self.assertIn("no-review-route", json.dumps(self.ok("reserve")["held"]))
        self.config["seats"]["check"]["epoch"] = 3
        self.edited(lambda c: c["permits"][OP].pop("contributors"))
        self.refused("contributors", "reserve")  # Unknown is not the same as none.
        self.write("host.json", self.config)
        with patch.object(wd.dev, "contributors", side_effect=wd.dev.LineageHold("unexplained")):
            self.assertIn("unknown lineage", json.dumps(self.ok("reserve")["held"]))
        self.supervisor().declare_origin(self.repo.base, "prior-step", (("check", "gemini"),))
        self.assertIn("no-review-route", json.dumps(self.ok("reserve")["held"]))
        self.assertEqual(self.ok("status")[0]["phase"], "unreserved")

    def test_two_commands_keep_both_outputs_in_the_control_file(self):
        data = json.loads(self.control.read_bytes())
        data["live"]["B"] = deepcopy(data["live"]["A"])
        self.write("control.json", data)
        self.supervisor().use_development(self.control)
        outputs = {key: dict(operation=key + "-build", head=key * 40) for key in ("A", "B")}
        sides = [wd.Dispatch(self.host) for _ in outputs]
        with ThreadPoolExecutor(2) as pool:
            for _ in range(10):
                self.write("control.json", data)
                list(pool.map(lambda side, key: side.register(key, outputs[key]), sides, outputs))
                live = json.loads(self.control.read_bytes())["live"]
                self.assertEqual({k: live[k]["build_output"] for k in outputs}, outputs)
        self.assertEqual(sides[0].register("A", None, expected=outputs["B"])[0], outputs["A"])  # Not ours to undo.
        self.assertEqual(json.loads(self.control.read_bytes())["live"]["A"]["build_output"], outputs["A"])

    def test_only_build_permits_are_used(self):
        self.config["permits"][OP]["step"] = "test"
        self.write("host.json", self.config)
        self.refused("only the build step", "reserve")

    def test_reserve_reloads_mandate_revocation_after_grant_lock(self):
        import runtime

        mandate = dict(step="build", features=["F-009"], targets=[self.repo.base], question="q1",
                       expires=self.now + 1_800_000, max_operations=1, worker="dev", reviewer="check",
                       contributors=[], revoked=False)
        config = deepcopy(self.config)
        config["permits"] = {}
        config["mandates"] = {"m1": mandate}
        control = json.loads(self.control.read_text(encoding="utf-8"))
        mandate["targets"] = [wd.dev.target(control["orders"]["A"], control["live"]["A"])]
        control["board"]["tasks"][0]["feature"] = "F-009"
        control["live"]["A"]["snapshot"]["attempts"] = []
        control["live"]["A"]["grants"].pop("build", None)
        identity = wd.dev.identity(control["board"]["tasks"][0], control["orders"]["A"])
        control["live"]["A"]["snapshot"].update(plan=identity["plan"], run=identity["run"],
                                                 covered=identity["steps"])
        cases.receipts(control, "scope", "spec", "red")
        self.write("control.json", control)
        self.write("host.json", config)
        original_lock = runtime.lock_step
        changed = False

        def acquire(db, *args, **kwargs):
            nonlocal changed
            result = original_lock(db, *args, **kwargs)
            if permit_candidate.called and not changed:
                changed = True
                current = json.loads(self.host.read_text(encoding="utf-8"))
                current["mandates"]["m1"]["revoked"] = True
                self.write("host.json", current)
            return result

        with patch.object(wd.ds, "Permit", wraps=wd.ds.Permit) as permit_candidate, \
                patch.object(runtime, "lock_step", acquire):
            result = self.ok("reserve")
        self.assertTrue(changed, result)
        self.assertEqual(result["assigned"], {})
        dispatch = wd.Dispatch(self.host)
        with wd.transaction(dispatch._ledger_path) as db:
            exists = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='gui_mandate_grants'"
            ).fetchone()
            rows = db.execute(
                "SELECT request FROM gui_mandate_grants WHERE scope=?", (dispatch._scope,)
            ).fetchall() if exists else []
        self.assertEqual(rows, [])

    def test_configuration_and_records_stay_outside_worktrees(self):
        inside = self.repo.root / "area" / "host.json"
        config = dict(self.config, control=str(self.control), ledger=str(self.dir / "ledger.sqlite"))
        inside.write_text(json.dumps(config), encoding="utf-8")
        self.refused("OutputOverlap", "status", host=inside)
        self.write("host.json", dict(self.config, ledger=str(self.repo.root / "area" / "ledger")))
        self.refused("OutputOverlap", "status")
        self.assertFalse((self.repo.root / "area" / "ledger").exists())
        with patch.object(wd.dev, "ROOT", self.dir / "checkout"):
            (self.dir / "checkout").mkdir()
            for name, config in (("checkout/host.json", dict(config)),
                                 ("host.json", dict(self.config, ledger="checkout/ledger.sqlite"))):
                path = self.write(name, config)
                self.refused("must be outside the checkout", "status", host=path)

    def test_the_ledger_stays_with_its_control_file(self):
        self.ok("reserve")
        self.write("other.json", json.loads(self.control.read_bytes()))
        elsewhere = dict(self.config, control="other.json")
        steps = (("status",), ("reserve",), ("letter", OP), ("sending", OP), ("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent"),
                 self.reply("start", self.ack(), "m-start"), self.reply("result", self.done("r", self.repo.base), "m-r"))

        def switched():
            before = self.records()
            self.write("host.json", elsewhere)
            for step in steps:
                with self.subTest(step[0]):
                    self.refused("changed control path", *step)
            self.write("host.json", self.config)
            self.assertEqual(self.records(), before)

        switched()
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent")
        switched()
        self.ok(*self.reply("start", self.ack(), "m-start"))
        switched()
        # An object opened before the switch reads the same file for its own checks and those of the supervisor.
        dispatch = wd.Dispatch(self.host)
        job = dispatch.job(OP)
        dispatch.configured = self.dir / "other.json"
        self.assertIn("changed control path", dispatch.problem(job))
        for step in (lambda: dispatch.sending(OP), lambda: dispatch.order(job),
                     lambda: dispatch.sent(OP, "m"), lambda: dispatch.register("A", None), dispatch.status,
                     dispatch.reserve):
            with self.assertRaisesRegex(ValueError, "changed control path"):
                step()

    def test_a_registered_control_file_stays_before_any_booking(self):
        self.supervisor().use_development(self.control)
        self.write("other.json", json.loads(self.control.read_bytes()))
        self.write("host.json", dict(self.config, control="other.json"))
        for step in ("status", "reserve"):
            self.refused("changed control path", step)

    def test_a_ledger_without_a_control_file_is_refused(self):
        early = wd.Dispatch(self.host)
        self.assertEqual(early.status()[0]["phase"], "unreserved")
        self.assertFalse((self.dir / "ledger.sqlite").exists())
        self.ok("reserve")
        job = self.supervisor().status(OP)
        with wd.transaction(self.dir / "ledger.sqlite") as db:
            db.execute("DELETE FROM gui_development")
        # Even an already constructed Dispatch refuses every command once gui_development is removed.
        self.assertIn("not enabled", early.problem(job))
        for step in (lambda: early.letter(OP), lambda: early.sending(OP), lambda: early.sent(OP, "m"),
                     lambda: early.observe(job), early.status):
            with self.assertRaisesRegex(ValueError, "development scope not enabled"):
                step()
        for step in (("status",), ("reserve",), ("letter", OP), ("sending", OP), ("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent"),
                     self.reply("start", self.ack(), "m-start")):
            with self.subTest(step[0]):
                self.refused("development scope not enabled", *step)

    def test_every_phase_of_the_ledger_is_classified(self):
        source = (wd.dev.ROOT / "unharness" / "gui_relay.py").read_text(encoding="utf-8")
        written = set(re.findall(r'phase="([a-z]+)"', source))
        self.assertEqual(set(wd.PHASES), written)
        groups = {}
        for phase, (limit, _) in wd.PHASES.items():
            groups.setdefault(limit, set()).add(phase)
        self.assertEqual(groups["offer"], set(_UNSTARTED))
        self.assertEqual((groups["work"], groups["handed in"]), ({"started"}, set(_RUNNING) - {"started"}))
        self.assertEqual(groups["closed"], written - wd.dev.ACTIVE)
        self.ok("reserve")
        dispatch = wd.Dispatch(self.host)
        job, late = dispatch.job(OP), self.now + 3_000_000
        dispatch.config["permits"] = {}
        for phase, (limit, _) in wd.PHASES.items():
            with self.subTest(phase):
                why = dispatch.problem(dict(job, phase=phase))
                self.assertEqual(why is None, limit == "closed", why)
        dispatch.config["permits"] = self.config["permits"]
        with patch.object(wd, "now_ms", return_value=late):
            for phase, (limit, _) in wd.PHASES.items():
                with self.subTest(phase, late=True):
                    why = dispatch.problem(dict(job, phase=phase))
                    self.assertEqual("expired" in (why or ""), limit in ("offer", "work"), why)
        self.assertEqual(dispatch.problem(dict(job, phase="new")), "unknown phase")

    def test_the_supervisor_can_close_late_or_withdrawn_work(self):
        self.ok("reserve")
        late = patch.object(wd, "now_ms", return_value=self.now + 1_800_000)
        with late:
            self.assertIn("expired", self.ok("status")[0]["next"])
            self.supervisor().expire(OP, 1, unused_proof="unused")
        for change in (lambda c: None, lambda c: c.update(permits={}), lambda c: c["seats"]["dev"].update(epoch=2)):
            self.edited(change)
            self.assertEqual(self.ok("status"), [])  # No advice to restore or to stop it again.
        self.write("host.json", self.config)
        for step in (("letter", OP), ("sending", OP), self.reply("start", self.ack(), "m-late")):
            self.refused("", *step)
        self.assertEqual(self.phase(), "expired")

    def test_stopped_work_stays_closed(self):
        run = self.begin()
        self.write("host.json", dict(self.config, permits={}))
        sup = self.supervisor()
        head = self.commit()
        with patch.object(wd, "now_ms", return_value=self.now + 1_800_000):
            sup.record_stop(OP, 1, target=self.repo.base, run=run, observed=("dev", "claude"), reason="revoked",
                            evidence="stop-1", checkpoint=head, remaining="rest", contributors=(),
                            actuals={wd.Dispatch(self.host).window("dev"): 1}, terminated=True,
                            children_terminated=True, edits_saved=True)
        self.assertEqual(self.ok("status"), [])
        self.write("host.json", self.config)
        self.assertEqual(self.ok("status"), [])
        before = self.records()
        self.refused("already closed: stopped", *self.reply("result", self.done(run, head), "m-late"))
        self.assertEqual(self.records(), before)

    def test_concurrent_initial_reserves_bind_one_control_without_contamination(self):
        control_b = self.write("other.json", json.loads(self.control.read_bytes()))
        config_b = deepcopy(self.config)
        config_b["control"] = control_b.name
        config_b["runs"] = 99
        config_b["seats"]["dev"]["family"] = "gpt"
        config_b["seats"]["dev"]["epoch"] = 9
        config_b["seats"]["lead"]["family"] = "claude"
        config_b["seats"]["lead"]["epoch"] = 9
        config_b["seats"]["check"]["epoch"] = 9
        host_b = self.write("host-b.json", config_b)

        worker_script = (
            "import json, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import worker_dispatch as wd\n"
            "sys.stdout.write('READY\\n')\n"
            "sys.stdout.flush()\n"
            "sys.stdin.readline()\n"
            "raise SystemExit(wd.main([sys.argv[2], 'reserve']))\n"
        )
        tools_dir = str(wd.dev.ROOT / "tools")
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")

        def launch(host_path):
            return subprocess.Popen(
                [sys.executable, "-B", "-c", worker_script, tools_dir, str(host_path)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", env=env,
            )

        def run_race(mode):
            ledger_path = self.dir / "ledger.sqlite"
            if ledger_path.exists():
                ledger_path.unlink()
            blocker = None
            if mode == "sqlite_barrier":
                wd.Ledger(ledger_path)
                blocker = sqlite3.connect(str(ledger_path), isolation_level=None, timeout=30)
                blocker.execute("BEGIN IMMEDIATE")
            p1, p2 = launch(self.host), launch(host_b)
            try:
                self.assertEqual(p1.stdout.readline().strip(), "READY")
                self.assertEqual(p2.stdout.readline().strip(), "READY")
                p1.stdin.write("GO\n")
                p1.stdin.flush()
                p2.stdin.write("GO\n")
                p2.stdin.flush()
                if blocker is not None:
                    time.sleep(0.25)
                    blocker.execute("ROLLBACK")
                    blocker.close()
                    blocker = None
                out1, err1 = p1.communicate(timeout=30)
                out2, err2 = p2.communicate(timeout=30)
            finally:
                if blocker is not None:
                    blocker.execute("ROLLBACK")
                    blocker.close()
            results = [(p1.returncode, json.loads(out1), err1), (p2.returncode, json.loads(out2), err2)]
            codes = {r[0] for r in results}
            self.assertEqual(codes, {0, 1}, results)
            winner_idx = 0 if results[0][0] == 0 else 1
            loser_idx = 1 - winner_idx
            winner_cfg = self.config if winner_idx == 0 else config_b
            loser_cfg = config_b if winner_idx == 0 else self.config
            winner_out = results[winner_idx][1]
            loser_out = results[loser_idx][1]
            self.assertEqual(winner_out["scheduled"]["dev"]["state"], "reserved")
            self.assertIn("changed control path", loser_out["refused"])

            db = sqlite3.connect(ledger_path.as_uri() + "?mode=ro", uri=True)
            db.row_factory = sqlite3.Row
            try:
                bound_rows = [dict(r) for r in db.execute("SELECT * FROM gui_development")]
                self.assertEqual(len(bound_rows), 1)
                expected_control = str((self.dir / winner_cfg["control"]).resolve())
                loser_control = str((self.dir / loser_cfg["control"]).resolve())
                self.assertEqual(bound_rows[0]["control"], expected_control)
                self.assertNotEqual(bound_rows[0]["control"], loser_control)

                allow_rows = [dict(r) for r in db.execute("SELECT * FROM allowance")]
                self.assertTrue(allow_rows)
                caps = [wd.Policy(*json.loads(r["policy"])).cap for r in allow_rows]
                self.assertTrue(all(c == winner_cfg["runs"] for c in caps))
                self.assertFalse(any(c == loser_cfg["runs"] for c in caps))

                peer_rows = [dict(r) for r in db.execute("SELECT * FROM gui_peers")]
                self.assertEqual(len(peer_rows), 3)
                expected_epoch = winner_cfg["seats"]["dev"]["epoch"]
                expected_family = winner_cfg["seats"]["dev"]["family"]
                self.assertTrue(all(r["epoch"] == expected_epoch for r in peer_rows))
                dev_peer = next(r for r in peer_rows if r["actor"] == "dev")
                self.assertEqual(dev_peer["family"], expected_family)

                for table in ("gui_jobs", "placements", "portions", "gui_subjects", "gui_mail"):
                    rows = [tuple(r) for r in db.execute(f"SELECT * FROM {table}")]
                    blob = json.dumps(rows, ensure_ascii=False)
                    self.assertNotIn(loser_control, blob)
            finally:
                db.close()

        for mode in ("sqlite_barrier", "no_db_barrier"):
            with self.subTest(mode=mode):
                run_race(mode)

    def test_a_first_reserve_is_judged_on_one_state_of_the_ledger(self):
        # Another first reserve commits before any chosen step of this one, or as soon as SQLite lets it.
        other = deepcopy(self.config)
        other["control"] = self.write("other.json", json.loads(self.control.read_bytes())).name
        other["seats"]["dev"]["family"] = "gpt"
        for seat in other["seats"].values():
            seat["epoch"] = 9
        host_b, ledger = self.write("host-b.json", other), self.dir / "ledger.sqlite"
        finished = {}
        for host in (self.host, host_b):
            self.assertEqual(self.run_cli("reserve", host=host)[0], 0)
            finished[host] = self.snapshot_all()["tables"]
            ledger.unlink()
        step, open_ledger = None, wd.Ledger

        class Reads(sqlite3.Connection):
            def execute(self, sql, *args):
                if sql.startswith("SELECT"):
                    step()
                return super().execute(sql, *args)

            def close(self):
                super().close()
                step(closed=True)

        def connect_ro(dispatch):
            return sqlite3.connect(dispatch._ledger_path.as_uri() + "?mode=ro", uri=True, factory=Reads)

        def opened(path):  # After the checks without a lock, before the transaction that registers.
            step()
            return open_ledger(path)

        def race(first, second, moment):
            """What refused second, and whether first committed during its setup."""
            nonlocal step
            ledger.unlink(missing_ok=True)
            wd.Supervisor(open_ledger(ledger), *self.config["ids"], verify=None)  # Empty tables only.
            steps, state = 0, "waiting"

            def step(closed=False):
                nonlocal steps, state
                steps += not closed
                if state != ("locked" if closed else "waiting") or steps < moment:
                    return
                db = sqlite3.connect(ledger, timeout=0, isolation_level=None)
                try:
                    db.execute("BEGIN IMMEDIATE")
                    for table, rows in finished[first].items():
                        for row in rows if not table.startswith("sqlite_") else ():
                            db.execute(f"INSERT INTO {table} VALUES({','.join('?' * len(row))})", row)
                    db.execute("COMMIT")
                    state = "done"
                except sqlite3.OperationalError as exc:
                    self.assertEqual((str(exc), closed), ("database is locked", False))
                    state = "locked"  # second is reading, so first has to wait.
                finally:
                    db.close()

            why = None
            try:
                wd.Dispatch(second).setup()
            except wd.dev.INVALID as exc:
                why = f"{type(exc).__name__}: {exc}"
            self.assertNotEqual(state, "locked")
            return why, state == "done"

        with patch.object(wd.Dispatch, "_connect_ro", connect_ro), patch.object(wd, "Ledger", opened):
            for first, second in ((self.host, host_b), (host_b, self.host), (self.host, self.host)):
                moment, ran = 0, True
                while ran:
                    moment += 1
                    with self.subTest(first=first.name, second=second.name, moment=moment):
                        why, ran = race(first, second, moment)
                        refused = ran and first != second
                        self.assertEqual(why, "ValueError: changed control path" if refused else None)
                        if ran:  # Nothing of second was written.
                            self.assertEqual(self.snapshot_all()["tables"], finished[first])
                self.assertGreater(moment, 2)  # At least one read and the opening were interrupted.

    def test_every_refusal_leaves_all_tables_and_control_unchanged(self):
        # (1) Before ledger.sqlite exists
        self.assertFalse((self.dir / "ledger.sqlite").exists())
        before = self.snapshot_all()
        self.assertEqual(self.ok("status"), [dict(operation=OP, phase="unreserved", next="reserve")])
        self.assertFalse((self.dir / "ledger.sqlite").exists())
        for step in (
                ("letter", OP), ("sending", OP), ("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent"),
                self.reply("start", self.ack(), "m-start"),
                self.reply("result", self.done("r", self.repo.base), "m-result")):
            with self.subTest(stage="no_db", step=step[0]):
                self.refused("development scope not enabled", *step)
                self.assertEqual(self.snapshot_all(), before)
        dispatch = wd.Dispatch(self.host)
        with self.assertRaisesRegex(ValueError, "development scope not enabled"):
            dispatch.observe(dict(operation=OP, phase="offered"))
        with self.assertRaisesRegex(ValueError, "development scope not enabled"):
            dispatch.register("A", dict(operation=OP, head=self.repo.base))
        self.assertEqual(self.snapshot_all(), before)
        self.edited(lambda c: c["permits"][OP].update(step="test"))
        self.refused("only the build step", "reserve")
        self.assertEqual(self.snapshot_all(), before)
        self.write("host.json", self.config)

        # (2) After gui_development row is deleted
        self.ok("reserve")
        job_offered = wd.Dispatch(self.host).job(OP)
        with wd.transaction(self.dir / "ledger.sqlite") as db:
            db.execute("DELETE FROM gui_development")
        before = self.snapshot_all()
        for step in (
                ("status",), ("reserve",), ("letter", OP), ("sending", OP),
                ("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent"),
                self.reply("start", self.ack(), "m-start"),
                self.reply("result", self.done("r", self.repo.base), "m-result")):
            with self.subTest(stage="missing_dev", step=step[0]):
                self.refused("development scope not enabled", *step)
                self.assertEqual(self.snapshot_all(), before)
        with self.assertRaisesRegex(ValueError, "development scope not enabled"):
            wd.Dispatch(self.host).observe(job_offered)
        self.assertEqual(self.snapshot_all(), before)

        # Recreate clean ledger and move to started with a premature commit in the clone.
        (self.dir / "ledger.sqlite").unlink()
        self.ok("reserve")
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent")
        run = self.ok(*self.reply("start", self.ack(), "m-start"))["run"]
        early_head = self.commit("area/early")
        job_started = wd.Dispatch(self.host).job(OP)

        # (3) Switched control file with premature commit & unsent=True
        self.write("other.json", json.loads(self.control.read_bytes()))
        switched_cfg = deepcopy(self.config)
        switched_cfg["control"] = "other.json"
        switched_cfg["seats"]["dev"]["epoch"] = 2
        self.write("host.json", switched_cfg)
        before = self.snapshot_all()
        for step in (
                ("status",), ("reserve",), ("letter", OP), ("sending", OP),
                ("sent", OP, "--ticket", self.run_ticket, "--message", "m-run"),
                self.reply("start", self.ack(), "m-start"),
                self.reply("result", self.done(run, early_head), "m-result")):
            with self.subTest(stage="switched_control", step=step[0]):
                self.refused("changed control path", *step)
                self.assertEqual(self.snapshot_all(), before)
        with self.assertRaisesRegex(ValueError, "changed control path"):
            wd.Dispatch(self.host).observe(job_started, unsent=True)
        self.assertEqual(self.snapshot_all(), before)

        # (4) Business refusals on the same control file (including unsent=True with enabled=False)
        self.write("host.json", self.config)
        booked_control = self.control.read_bytes()
        disabled = json.loads(booked_control)
        disabled["live"]["A"]["enabled"] = False
        self.write("control.json", disabled)
        before = self.snapshot_all()
        wd.Dispatch(self.host).observe(job_started, unsent=True)
        self.assertEqual(self.snapshot_all(), before)
        self.refused("request disabled", "sending", OP)
        self.assertEqual(self.snapshot_all(), before)
        self.control.write_bytes(booked_control)

        self.repo.git("checkout", "-q", "--detach", self.repo.base)
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.run_ticket, "--message", "m-run")
        self.repo.git("checkout", "-q", "--detach", early_head)
        # enabled=False during result
        self.write("control.json", disabled)
        before = self.snapshot_all()
        self.refused("request disabled", *self.reply("result", self.done(run, early_head), "m-disabled"))
        self.assertEqual(self.snapshot_all(), before)
        self.control.write_bytes(booked_control)

        # permit withdrawn
        self.write("host.json", dict(self.config, permits={}))
        before = self.snapshot_all()
        self.refused("permit withdrawn", *self.reply("result", self.done(run, early_head), "m-no-permit"))
        self.assertEqual(self.snapshot_all(), before)
        self.write("host.json", self.config)

        # expired
        with patch.object(wd, "now_ms", return_value=self.now + 2_400_000):
            before = self.snapshot_all()
            self.refused("expired", *self.reply("result", self.done(run, early_head), "m-expired"))
            self.assertEqual(self.snapshot_all(), before)

        # epoch mismatch
        self.edited(lambda c: c["seats"]["dev"].update(epoch=2))
        before = self.snapshot_all()
        self.refused("connection changed", *self.reply("result", self.done(run, early_head), "m-epoch"))
        self.assertEqual(self.snapshot_all(), before)
        self.write("host.json", self.config)

        # Session.report failure restores exact control.json raw bytes
        raw_before_report = self.control.read_bytes()
        before = self.snapshot_all()
        with patch.object(wd.Session, "report", side_effect=OSError("boom")):
            self.refused("boom", *self.reply("result", self.done(run, early_head), "m-boom"))
        self.assertEqual(self.control.read_bytes(), raw_before_report)
        self.assertEqual(self.snapshot_all(), before)

        # Stopped work stays closed without mutation
        self.write("host.json", dict(self.config, permits={}))
        with patch.object(wd, "now_ms", return_value=self.now + 1_800_000):
            self.supervisor().record_stop(
                OP, 1, target=self.repo.base, run=run, observed=("dev", "claude"), reason="revoked",
                evidence="stop-1", checkpoint=early_head, remaining="rest", contributors=(),
                actuals={wd.Dispatch(self.host).window("dev"): 1}, terminated=True,
                children_terminated=True, edits_saved=True)
        self.write("host.json", self.config)
        before = self.snapshot_all()
        self.refused("already closed: stopped", *self.reply("result", self.done(run, early_head), "m-stopped"))
        self.assertEqual(self.snapshot_all(), before)

    def test_invalid_permit_request_with_raised_lead_epoch_never_contaminates(self):
        # Codex boundary: permits[OP].request='missing' + seats.lead.epoch=2 + runs=2
        # must refuse before touching gui_development, allowance, or gui_peers on both
        # a brand-new ledger and an already-booked ledger.
        bad = deepcopy(self.config)
        bad["permits"][OP]["request"] = "missing"
        bad["seats"]["lead"]["epoch"] = 2
        bad["runs"] = 2

        # (1) Brand-new ledger: rejected before creating ledger.sqlite; original config succeeds.
        self.write("host.json", bad)
        before_new = self.snapshot_all()
        self.refused("missing", "reserve")
        self.assertFalse((self.dir / "ledger.sqlite").exists())
        self.assertEqual(self.snapshot_all(), before_new)

        self.write("host.json", self.config)
        self.assertEqual(self.ok("reserve")["scheduled"]["dev"]["state"], "reserved")

        # (2) Already-booked ledger: rejected without changing allowance or gui_peers;
        # original config continues cleanly.
        self.write("host.json", bad)
        before_booked = self.snapshot_all()
        self.refused("missing", "reserve")
        self.assertEqual(self.snapshot_all(), before_booked)

        self.write("host.json", self.config)
        self.assertEqual(self.ok("reserve")["scheduled"]["dev"]["state"], "existing")

    def test_malformed_control_top_level_fields_never_contaminate_ledger(self):
        # Codex boundary (fields94 / effect94): missing or invalid top-level control fields
        # (board, orders, live, free, proposals) with runs=50 + lead.epoch=2 must be refused
        # before creating or mutating gui_development, allowance, or gui_peers.
        good_control = json.loads(self.control.read_bytes())
        bad_cfg = deepcopy(self.config)
        bad_cfg["runs"] = 50
        bad_cfg["seats"]["lead"]["epoch"] = 2

        mutations = [
            ("missing_board", lambda d: d.pop("board")),
            ("missing_orders", lambda d: d.pop("orders")),
            ("missing_live", lambda d: d.pop("live")),
            ("missing_free", lambda d: d.pop("free")),
            ("bad_board_type", lambda d: d.__setitem__("board", None)),
            ("bad_free_type", lambda d: d.__setitem__("free", 123)),
            ("bad_proposals_type", lambda d: d.__setitem__("proposals", [])),
        ]

        # (1) Brand-new ledger: none of the malformed controls create ledger.sqlite or leak cap=50.
        self.write("host.json", bad_cfg)
        for label, mutate in mutations:
            with self.subTest(stage="new_ledger", case=label):
                broken = deepcopy(good_control)
                mutate(broken)
                self.write("control.json", broken)
                before = self.snapshot_all()
                self.refused("", "reserve")
                self.assertFalse((self.dir / "ledger.sqlite").exists())
                self.assertEqual(self.snapshot_all(), before)

        # Restoring valid control with runs=0 must NOT book dev (proves cap=50 never leaked).
        self.write("control.json", good_control)
        zero_cfg = deepcopy(self.config)
        zero_cfg["runs"] = 0
        self.write("host.json", zero_cfg)
        res_zero = self.ok("reserve")
        self.assertEqual(res_zero["assigned"], {})
        self.assertEqual(res_zero["scheduled"], {})

        # (2) Already-initialized ledger: malformed controls leave all tables & raw bytes untouched.
        self.write("host.json", bad_cfg)
        for label, mutate in mutations:
            with self.subTest(stage="existing_ledger", case=label):
                broken = deepcopy(good_control)
                mutate(broken)
                self.write("control.json", broken)
                before = self.snapshot_all()
                self.refused("", "reserve")
                self.assertEqual(self.snapshot_all(), before)

    def test_period94_case1_and_scope94_invalid_epoch_leaves_ledger_clean(self):
        # Codex period94 Case 1: runs=50 + trailing extra seat with epoch=2**63 must be refused
        # without writing gui_development, allowance, or gui_peers on new or existing ledgers.
        bad = deepcopy(self.config)
        bad["runs"] = 50
        extra = deepcopy(bad["seats"]["dev"])
        extra.update(epoch=2 ** 63, thread="thread-extra", model="extra-model")
        extra["proofs"] = {}
        bad["seats"]["extra"] = extra

        # (1) New ledger
        self.write("host.json", bad)
        before_new = self.snapshot_all()
        self.refused("invalid epoch of extra", "reserve")
        self.assertFalse((self.dir / "ledger.sqlite").exists())
        self.assertEqual(self.snapshot_all(), before_new)

        zero_cfg = deepcopy(self.config)
        zero_cfg["runs"] = 0
        self.write("host.json", zero_cfg)
        res_zero = self.ok("reserve")
        self.assertEqual(res_zero["assigned"], {})
        self.assertEqual(res_zero["scheduled"], {})

        # (2) Existing ledger (same project A)
        self.write("host.json", bad)
        before_existing = self.snapshot_all()
        self.refused("invalid epoch of extra", "reserve")
        self.assertEqual(self.snapshot_all(), before_existing)

        self.write("host.json", zero_cfg)
        res_zero_again = self.ok("reserve")
        self.assertEqual(res_zero_again["assigned"], {})
        self.assertEqual(res_zero_again["scheduled"], {})

        # (3) scope94: different project B sharing ledger, tenant & contract
        control_b = self.write("control-b.json", json.loads(self.control.read_bytes()))
        cfg_b = deepcopy(bad)
        cfg_b["control"] = control_b.name
        cfg_b["ids"] = ["tenant", "contract", "project-b"]
        host_b = self.write("host-b.json", cfg_b)
        before_scope = self.snapshot_all()
        self.refused("invalid epoch of extra", "reserve", host=host_b)
        self.assertEqual(self.snapshot_all(), before_scope)
        res_a = self.ok("reserve")
        self.assertEqual(res_a["assigned"], {})
        self.assertEqual(res_a["scheduled"], {})

    def test_period94_case2_expired_window_leaves_ledger_clean(self):
        # Codex period94 Case 2: expired window=[0, now-1] must be refused without creating or
        # polluting allowance, so a subsequent valid window=[0, now+7_200_000] succeeds cleanly.
        expired = deepcopy(self.config)
        expired["window"] = [0, self.now - 1]
        expired["runs"] = 50

        # (1) New ledger
        self.write("host.json", expired)
        before_new = self.snapshot_all()
        self.refused("unknown identity or lease", "reserve")
        self.assertFalse((self.dir / "ledger.sqlite").exists())
        self.assertEqual(self.snapshot_all(), before_new)

        self.write("host.json", self.config)
        self.assertEqual(self.ok("reserve")["scheduled"]["dev"]["state"], "reserved")

        # (2) Existing ledger
        self.write("host.json", expired)
        before_existing = self.snapshot_all()
        self.refused("unknown identity or lease", "reserve")
        self.assertEqual(self.snapshot_all(), before_existing)

        self.write("host.json", self.config)
        self.assertEqual(self.ok("reserve")["scheduled"]["dev"]["state"], "existing")

    def test_setup_single_transaction_rolls_back_on_error(self):
        # Layer 2 rollback: errors passing Layer 1 must roll back gui_development, allowance,
        # gui_peers, and never mutate host._control in memory.
        dispatch = wd.Dispatch(self.host)

        # (a) Inject failure on 2nd seat bind_in on a fresh ledger -> 0 rows left in all tables.
        real_bind_in = wd.Supervisor.bind_in
        calls = {"n": 0}
        seen_hosts = []

        def flaky_bind_in(sup_self, db, peer, route, family, expires, *, channel="gui"):
            seen_hosts.append(sup_self)
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("boom on second bind")
            return real_bind_in(sup_self, db, peer, route, family, expires, channel=channel)

        with patch.object(wd.Supervisor, "bind_in", flaky_bind_in):
            with self.assertRaisesRegex(RuntimeError, "boom on second bind"):
                dispatch.setup()
        self.assertTrue(seen_hosts)
        self.assertIsNone(seen_hosts[0]._control)
        snap = self.snapshot_all()
        self.assertEqual(snap["tables"]["gui_development"], [])
        self.assertEqual(snap["tables"]["allowance"], [])
        self.assertEqual(snap["tables"]["gui_peers"], [])

        # (b) Inject failure on 2nd seat configure_in on a fresh ledger -> 0 rows left.
        real_configure_in = wd.configure_in
        cfg_calls = {"n": 0}
        seen_hosts_cfg = []

        def flaky_configure_in(db, w, policy):
            cfg_calls["n"] += 1
            if cfg_calls["n"] == 2:
                raise RuntimeError("boom on second configure")
            return real_configure_in(db, w, policy)

        with patch.object(wd, "configure_in", flaky_configure_in):
            with self.assertRaisesRegex(RuntimeError, "boom on second configure"):
                dispatch.setup()
        snap = self.snapshot_all()
        self.assertEqual(snap["tables"]["gui_development"], [])
        self.assertEqual(snap["tables"]["allowance"], [])
        self.assertEqual(snap["tables"]["gui_peers"], [])

        # (c) Real overlapping period error on an existing ledger -> full table rollback.
        self.ok("reserve")
        overlap = deepcopy(self.config)
        overlap["window"] = [1000, self.now + 7_200_000]
        overlap["seats"]["lead"]["epoch"] = 2
        overlap["seats"]["check"]["epoch"] = 2
        self.write("host.json", overlap)
        before_overlap = self.snapshot_all()
        self.refused("overlapping period or changed unit", "reserve")
        self.assertEqual(self.snapshot_all(), before_overlap)

    def test_invalid_runs_and_window_bounds_refused_without_writes(self):
        cases_bad = [
            ("runs_negative", lambda c: c.update(runs=-1), "invalid allocation"),
            ("runs_overflow", lambda c: c.update(runs=2 ** 63), "invalid allocation"),
            ("window_reversed", lambda c: c.update(window=[10, 5]), "unknown identity or lease"),
        ]
        # (1) New ledger
        for label, mutate, expected in cases_bad:
            with self.subTest(stage="new_ledger", case=label):
                self.edited(mutate)
                before = self.snapshot_all()
                self.refused(expected, "reserve")
                self.assertFalse((self.dir / "ledger.sqlite").exists())
                self.assertEqual(self.snapshot_all(), before)

        self.write("host.json", self.config)
        self.assertEqual(self.ok("reserve")["scheduled"]["dev"]["state"], "reserved")

        # (2) Existing ledger
        for label, mutate, expected in cases_bad:
            with self.subTest(stage="existing_ledger", case=label):
                self.edited(mutate)
                before = self.snapshot_all()
                self.refused(expected, "reserve")
                self.assertEqual(self.snapshot_all(), before)

    def test_live_expires_seals_permanently_even_when_control_board_is_broken(self):
        data = json.loads(self.control.read_bytes())
        live_exp = self.now + 600_000
        data["live"]["A"]["expires"] = live_exp
        self.write("control.json", data)
        self.ok("reserve")
        booked = json.loads(self.control.read_bytes())
        # (a) Break control.json board so current() raises ValueError, advance to live["expires"]
        broken = json.loads(self.control.read_bytes())
        broken.pop("board")
        self.write("control.json", broken)
        with patch.object(wd, "now_ms", return_value=live_exp):
            self.refused("", "sending", OP)
        # Repair control.json and roll clock back 1ms before live["expires"]
        self.write("control.json", booked)
        with patch.object(wd, "now_ms", return_value=live_exp - 1):
            self.refused("expired", "sending", OP)

    def test_split_clock_in_session_start_cannot_start_at_live_expires(self):
        data = json.loads(self.control.read_bytes())
        live_exp = self.now + 600_000
        data["live"]["A"]["expires"] = live_exp
        self.write("control.json", data)
        self.ok("reserve")
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent")
        host, _ = wd.Dispatch(self.host)._open()
        job = host.status(OP)
        session = wd.Dispatch(self.host).session(host, job["actor"])
        for notice in session.listen():
            if (notice["operation"], notice["kind"]) == (OP, "request"):
                session.ack(notice["seq"])
        # (b) Split clock checks with live_exp < job["expires"]:
        # (1) If the clock advances to live_exp right after _freeze_clock pins live_exp - 1,
        #     commit tx stays pinned to live_exp - 1 so started >= live_exp never happens.
        ledger_path = self.dir / "ledger.sqlite"
        saved_ledger = ledger_path.read_bytes()
        orig_freeze = host._freeze_clock
        freeze_count = [0]
        tx_entered = [False]

        @wd.contextmanager
        def tracking_freeze(fixed=None):
            with orig_freeze(fixed=fixed) as at:
                freeze_count[0] += 1
                if freeze_count[0] == 2:
                    tx_entered[0] = True
                yield at

        host.clock = lambda: live_exp if tx_entered[0] else live_exp - 1
        with patch.object(host, "_freeze_clock", tracking_freeze):
            started = session.start(OP, job["generation"], job["target"], job["brief"]["question"])
        self.assertTrue(started["start"])
        self.assertEqual(host.status(OP)["started"], live_exp - 1)
        self.assertLess(host.status(OP)["started"], live_exp)

        # (2) When prep_now is live_exp - 1 and commit tx reads live_exp, start is refused and sealed,
        #     and rolling the clock back to live_exp - 1 keeps refusing.
        ledger_path.write_bytes(saved_ledger)
        tx_entered[0] = False
        orig_process = host._process

        def process_at_minus_one(operation, **kw):
            host.clock = lambda: live_exp - 1
            proc = orig_process(operation, **kw)
            host.clock = lambda: live_exp
            return proc

        with patch.object(host, "_process", process_at_minus_one):
            with self.assertRaises(ValueError):
                session.start(OP, job["generation"], job["target"], job["brief"]["question"])
        self.assertEqual(host.status(OP)["phase"], "acknowledged")
        host.clock = lambda: live_exp - 1
        with self.assertRaises(ValueError):
            session.start(OP, job["generation"], job["target"], job["brief"]["question"])
        self.assertEqual(host.status(OP)["phase"], "acknowledged")

    def test_a_copied_supervisor_checks_work_at_its_own_clock(self):
        self.ok("reserve")
        self.ok("sending", OP)
        host, _ = wd.Dispatch(self.host)._open()
        job = host.status(OP)
        deadline = job["expires"]
        for make in (copy, deepcopy):
            with self.subTest(make.__name__):
                other = make(host)
                host.clock, other.clock = lambda: deadline, lambda: deadline - 1
                self.assertEqual([host.verify(job), other.verify(job)], [False, True])
                host.clock, other.clock = other.clock, host.clock
                self.assertEqual([host.verify(job), other.verify(job)], [True, False])
                with host._freeze_clock(deadline):
                    other.clock = lambda: deadline - 1
                    self.assertEqual([host.verify(job), other.verify(job)], [False, True])

    def test_kth_read_in_session_start_cannot_bypass_seal_via_verify(self):
        self.ok("reserve")
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent")
        host, _ = wd.Dispatch(self.host)._open()
        job = host.status(OP)
        deadline = job["expires"]
        session = wd.Dispatch(self.host).session(host, job["actor"])
        for notice in session.listen():
            if (notice["operation"], notice["kind"]) == (OP, "request"):
                session.ack(notice["seq"])
        ledger_path = self.dir / "ledger.sqlite"
        saved_ledger = ledger_path.read_bytes()

        # First measure total clock reads N during Session.start at deadline - 1.
        reads = [0]

        def count_clock():
            reads[0] += 1
            return deadline - 1

        with patch.object(wd, "now_ms", side_effect=count_clock):
            session.start(OP, job["generation"], job["target"], job["brief"]["question"])
        total = reads[0]
        self.assertGreater(total, 0)

        # For every k in 1..total, if k-th read hits deadline and refuses, retrying at deadline - 1 must fail.
        for k in range(1, total + 1):
            ledger_path.write_bytes(saved_ledger)
            seen = [0]

            def kth_clock():
                seen[0] += 1
                return deadline if seen[0] == k else deadline - 1

            with patch.object(wd, "now_ms", side_effect=kth_clock):
                try:
                    out = session.start(OP, job["generation"], job["target"], job["brief"]["question"])
                    refused = False
                except ValueError:
                    refused = True
            if refused:
                with self.subTest(k=k, total=total):
                    with patch.object(wd, "now_ms", return_value=deadline - 1):
                        with self.assertRaises(ValueError):
                            session.start(OP, job["generation"], job["target"], job["brief"]["question"])
            else:
                self.assertTrue(out["start"])

    def test_kth_read_in_dispatch_start_seals_job_and_lead_expiry(self):
        self.ok("reserve")
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent")
        host, _ = wd.Dispatch(self.host)._open()
        job = host.status(OP)
        ack_args = self.reply("start", self.ack(), "m-start")
        ledger_path = self.dir / "ledger.sqlite"
        base_ledger = ledger_path.read_bytes()
        base_control = self.control.read_bytes()
        from allowance import Reading

        for axis in ("job_expires", "lead_peer", "worker_peer", "live_expires", "reading_fresh", "window_end"):
            ledger_path.write_bytes(base_ledger)
            self.control.write_bytes(base_control)
            if axis == "job_expires":
                deadline = job["expires"]
            elif axis == "lead_peer":
                deadline = self.now + 600_000
                with wd.transaction(host.path) as db:
                    db.execute("UPDATE gui_peers SET expires=? WHERE scope=? AND actor=?",
                               (deadline, host.scope, self.config["lead"]))
            elif axis == "worker_peer":
                deadline = self.now + 600_000
                with wd.transaction(host.path) as db:
                    db.execute("UPDATE gui_peers SET expires=? WHERE scope=? AND actor=?",
                               (deadline, host.scope, job["actor"]))
            elif axis == "live_expires":
                deadline = self.now + 600_000
                shortened = json.loads(base_control)
                shortened["live"]["A"]["expires"] = deadline
                self.write("control.json", shortened)
            elif axis == "reading_fresh":
                deadline = self.now + 600_000
                w = wd.Dispatch(self.host).window(job["actor"])
                host.ledger.configure(w, wd.Policy(cap=self.config["runs"], protect=True))
                host.ledger.observe(w, Reading(1, deadline, self.config["runs"]))
            else:  # window_end: peers, job expires, and live.expires all extend past w.end
                deadline = self.config["window"][1]
                w = wd.Dispatch(self.host).window(job["actor"])
                host.ledger.configure(w, wd.Policy(cap=self.config["runs"], protect=False))
                extended = json.loads(base_control)
                extended["live"]["A"]["expires"] = deadline + 600_000
                self.write("control.json", extended)
                with wd.transaction(host.path) as db:
                    db.execute("UPDATE gui_peers SET expires=? WHERE scope=?",
                               (deadline + 600_000, host.scope))
                    raw = json.loads(db.execute(
                        "SELECT data FROM gui_jobs WHERE scope=? AND operation=? AND generation=?",
                        (host.scope, OP, job["generation"])).fetchone()[0])
                    raw["expires"] = deadline + 300_000
                    raw["brief"]["deadline"] = deadline + 600_000
                    db.execute(
                        "UPDATE gui_jobs SET data=? WHERE scope=? AND operation=? AND generation=?",
                        (json.dumps(raw), host.scope, OP, job["generation"]))
            saved_ledger = ledger_path.read_bytes()

            reads = [0]

            def count_clock():
                reads[0] += 1
                return deadline - 1

            with patch.object(wd, "now_ms", side_effect=count_clock):
                code, out = self.run_cli(*ack_args)
            self.assertEqual(code, 0, f"axis={axis}: {out}")
            total = reads[0]
            self.assertGreater(total, 0)

            for k in range(1, total + 1):
                ledger_path.write_bytes(saved_ledger)
                seen = [0]

                def kth_clock():
                    seen[0] += 1
                    return deadline if seen[0] == k else deadline - 1

                with patch.object(wd, "now_ms", side_effect=kth_clock):
                    code, out = self.run_cli(*ack_args)
                if code == 1:
                    with self.subTest(axis=axis, k=k, total=total):
                        with patch.object(wd, "now_ms", return_value=deadline - 1):
                            retry_code, retry_out = self.run_cli(*ack_args)
                        self.assertEqual(retry_code, 1, retry_out)
                else:
                    self.assertEqual(code, 0, out)
                    self.assertTrue(out["start"])
        self.control.write_bytes(base_control)

    def test_letter_and_sending_seal_and_block_rollback_on_expires_live_and_prep_now(self):
        self.ok("reserve")
        host, _ = wd.Dispatch(self.host)._open()
        job = host.status(OP)
        deadline = job["expires"]
        ledger_path = self.dir / "ledger.sqlite"
        base_ledger = ledger_path.read_bytes()
        base_control = self.control.read_bytes()

        # 1) letter() at job["expires"] seals so rollback letter() and sending() both refuse
        with patch.object(wd, "now_ms", return_value=deadline):
            self.refused("expired", "letter", OP)
        with patch.object(wd, "now_ms", return_value=deadline - 1):
            self.refused("expired", "letter", OP)
            self.refused("expired", "sending", OP)

        # 2) sending() at live.A.expires seals so rollback letter() and sending() both refuse
        ledger_path.write_bytes(base_ledger)
        live_exp = self.now + 600_000
        shortened = json.loads(base_control)
        shortened["live"]["A"]["expires"] = live_exp
        self.write("control.json", shortened)
        with patch.object(wd, "now_ms", return_value=live_exp):
            self.refused("", "sending", OP)
        with patch.object(wd, "now_ms", return_value=live_exp - 1):
            self.refused("live expires", "letter", OP)
            self.refused("live expires", "sending", OP)

        # 3) sending() seals using prep_now when only observe() (k=2) hits live_exp
        ledger_path.write_bytes(base_ledger)
        seen = [0]

        def second_read_expires():
            seen[0] += 1
            return live_exp if seen[0] == 2 else live_exp - 1

        with patch.object(wd, "now_ms", side_effect=second_read_expires):
            code, out = self.run_cli("sending", OP)
        self.assertEqual(code, 1, out)
        with patch.object(wd, "now_ms", return_value=live_exp - 1):
            self.refused("live expires", "sending", OP)
        self.control.write_bytes(base_control)

    def test_lead_expiry_in_precheck_seals_until_next_epoch_reconnect(self):
        self.ok("reserve")
        host, _ = wd.Dispatch(self.host)._open()
        job = host.status(OP)
        lead_exp = job["issued"] + 600_000
        self.assertLess(lead_exp, job["expires"])
        with wd.transaction(host.path) as db:
            db.execute("UPDATE gui_peers SET expires=? WHERE scope=? AND actor=?",
                       (lead_exp, host.scope, self.config["lead"]))
        # Expire lead in _precheck, then roll clock back 1ms
        with patch.object(wd, "now_ms", return_value=lead_exp):
            self.refused("inactive connection", "sending", OP)
        # Same lead expires stays refused via Dispatch even after rollback
        with patch.object(wd, "now_ms", return_value=lead_exp - 1):
            self.refused("inactive connection", "sending", OP)
        # Low 4: epoch + 1 with the SAME expires stays refused on rollback
        with wd.transaction(host.path) as db:
            db.execute("UPDATE gui_peers SET epoch=epoch+1, expires=? WHERE scope=? AND actor=?",
                       (lead_exp, host.scope, self.config["lead"]))
        self.edited(lambda c: c["seats"]["lead"].update(epoch=c["seats"]["lead"]["epoch"] + 1))
        with patch.object(wd, "now_ms", return_value=lead_exp - 1):
            self.refused("inactive connection", "sending", OP)
        # Reconnect lead with epoch + 2 AND extended expires > lead_exp -> succeeds
        with wd.transaction(host.path) as db:
            db.execute("UPDATE gui_peers SET epoch=epoch+1, expires=? WHERE scope=? AND actor=?",
                       (self.config["window"][1], host.scope, self.config["lead"]))
        self.edited(lambda c: c["seats"]["lead"].update(epoch=c["seats"]["lead"]["epoch"] + 2))
        with patch.object(wd, "now_ms", return_value=lead_exp - 1):
            self.ok("sending", OP)

    def test_direct_session_ack_and_start_succeed_after_dispatch_lead_refusal_on_normal_clock(self):
        # Medium 2: prior Dispatch.sending refusal on lead expiry must not block direct Session.ack/start
        self.ok("reserve")
        host, _ = wd.Dispatch(self.host)._open()
        job = host.status(OP)
        lead_exp = job["issued"] + 600_000
        self.assertLess(lead_exp, job["expires"])
        with wd.transaction(host.path) as db:
            db.execute("UPDATE gui_peers SET expires=? WHERE scope=? AND actor=?",
                       (lead_exp, host.scope, self.config["lead"]))
        with patch.object(wd, "now_ms", return_value=lead_exp):
            self.refused("inactive connection: lead", "sending", OP)
        session = wd.Dispatch(self.host).session(host, job["actor"])
        host.clock = lambda: lead_exp + 1
        notices = [n for n in session.listen() if (n["operation"], n["kind"]) == (OP, "request")]
        self.assertEqual(len(notices), 1)
        self.assertEqual(session.ack(notices[0]["seq"]), "acknowledged")
        host.clock = lambda: lead_exp + 2
        out = session.start(OP, job["generation"], job["target"], job["brief"]["question"])
        self.assertTrue(out["start"])

    def test_live_expires_allows_normal_clock_session_ack_and_extend_start(self):
        # Medium 1: live.expires must not refuse Session.ack on normal clock
        self.ok("reserve")
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent")
        host, _ = wd.Dispatch(self.host)._open()
        job = host.status(OP)
        booked = json.loads(self.control.read_bytes())
        short_exp = job["issued"] + 600_000
        self.assertLess(short_exp, job["expires"])
        shortened = deepcopy(booked)
        shortened["live"]["A"]["expires"] = short_exp
        self.write("control.json", shortened)
        session = wd.Dispatch(self.host).session(host, job["actor"])
        host.clock = lambda: short_exp + 1
        notices = [n for n in session.listen() if (n["operation"], n["kind"]) == (OP, "request")]
        self.assertEqual(len(notices), 1)
        self.assertEqual(session.ack(notices[0]["seq"]), "acknowledged")
        self.write("control.json", booked)
        host.clock = lambda: short_exp + 2
        out = session.start(OP, job["generation"], job["target"], job["brief"]["question"])
        self.assertTrue(out["start"])

    def test_stale_reading_does_not_block_letter_or_sending(self):
        # Medium 1: protect=True stale reading must not stop Dispatch.letter or Dispatch.sending
        self.ok("reserve")
        host, _ = wd.Dispatch(self.host)._open()
        job = host.status(OP)
        w = wd.Dispatch(self.host).window(job["actor"])
        host.ledger.configure(w, wd.Policy(cap=self.config["runs"], protect=True))
        from allowance import Reading
        stale_at = self.now + 100
        host.ledger.observe(w, Reading(1, stale_at, 60))
        with patch.object(wd, "now_ms", return_value=stale_at):
            self.ok("letter", OP)
            self.ok("sending", OP)

    def test_a_start_refused_for_a_stale_reading_still_records_the_receipt(self):
        from allowance import Reading
        self.ok("reserve")
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent")
        host, _ = wd.Dispatch(self.host)._open()
        job, w = host.status(OP), wd.Dispatch(self.host).window("dev")
        stale = self.now + 600_000
        host.ledger.configure(w, wd.Policy(cap=self.config["runs"], protect=True))
        host.ledger.observe(w, Reading(1, stale, self.config["runs"]))
        session = wd.Dispatch(self.host).session(host, job["actor"])
        args = self.reply("start", self.ack(), "m-start")
        with patch.object(wd, "now_ms", return_value=stale):
            self.refused("not ready", *args)
            self.assertEqual(host.status(OP)["phase"], "acknowledged")
            self.assertEqual([row["phase"] for row in session.active()], ["acknowledged"])
            self.assertEqual(session.listen(), [])
        with patch.object(wd, "now_ms", return_value=stale - 1):  # The clock went back: the same reading stays spent.
            self.refused("stale balance reading", *args)
        with patch.object(wd, "now_ms", return_value=stale + 1):
            host.ledger.observe(w, Reading(stale + 1, stale + 600_000, self.config["runs"]))
            self.assertTrue(session.start(OP, job["generation"], job["target"], job["brief"]["question"])["start"])

    def test_direct_session_start_succeeds_after_lead_expiry_on_normal_clock(self):
        # Medium 2: Session.start must not seal lead itself on a normal clock
        self.ok("reserve")
        host, _ = wd.Dispatch(self.host)._open()
        job = host.status(OP)
        lead_exp = job["issued"] + 100
        self.assertLess(lead_exp, job["expires"])
        with wd.transaction(host.path) as db:
            db.execute("UPDATE gui_peers SET expires=? WHERE scope=? AND actor=?",
                       (lead_exp, host.scope, self.config["lead"]))
        session = wd.Dispatch(self.host).session(host, job["actor"])
        host.clock = lambda: lead_exp + 1
        notices = [n for n in session.listen() if (n["operation"], n["kind"]) == (OP, "request")]
        self.assertEqual(len(notices), 1)
        self.assertEqual(session.ack(notices[0]["seq"]), "acknowledged")
        out = session.start(OP, job["generation"], job["target"], job["brief"]["question"])
        self.assertTrue(out["start"])

    def test_shortened_live_expires_seals_rollback_and_recovers_when_extended(self):
        # Medium 4 & Low 9: shorten live.A.expires < job["expires"] after reserve
        self.ok("reserve")
        self.ok("sending", OP)
        self.ok("sent", OP, "--ticket", self.letter_ticket, "--message", "m-sent")
        host, _ = wd.Dispatch(self.host)._open()
        job = host.status(OP)
        booked = json.loads(self.control.read_bytes())
        orig_exp = booked["live"]["A"]["expires"]
        short_exp = job["issued"] + 600_000
        self.assertLess(short_exp, job["expires"])
        self.assertLess(short_exp, orig_exp)
        shortened = deepcopy(booked)
        shortened["live"]["A"]["expires"] = short_exp
        self.write("control.json", shortened)
        ack_args = self.reply("start", self.ack(), "m-start")
        # Exact boundary refuses and seals ('live', 'A', short_exp)
        with patch.object(wd, "now_ms", return_value=short_exp):
            self.refused("", *ack_args)
        # 1ms rollback still refuses while live.A.expires == short_exp
        with patch.object(wd, "now_ms", return_value=short_exp - 1):
            self.refused("live expires", *ack_args)
        # Restoring original live.A.expires > short_exp lets start succeed
        self.write("control.json", booked)
        with patch.object(wd, "now_ms", return_value=short_exp + 1):
            out = self.ok(*ack_args)
        self.assertTrue(out["start"])

    def test_sealed_assignment_hidden_from_listen_and_active_after_rollback(self):
        # Low 10: permanently sealed job must not reappear in listen()/active() after clock rollback
        self.ok("reserve")
        host, _ = wd.Dispatch(self.host)._open()
        job = host.status(OP)
        session = wd.Dispatch(self.host).session(host, job["actor"])
        deadline = job["expires"]
        with patch.object(wd, "now_ms", return_value=deadline):
            self.refused("expired", "sending", OP)
        host.clock = lambda: deadline - 1
        self.assertFalse(any(n["operation"] == OP for n in session.listen()))
        self.assertFalse(any(a["operation"] == OP for a in session.active()))

    def test_ticket_retry_and_sent_seal_expiry_before_ticket_check(self):
        # Expiry must seal before ticket / undelivered / attempt checks, even when they fail.
        self.ok("reserve")
        first = self.ok("sending", OP)["ticket"]
        host, _ = wd.Dispatch(self.host)._open()
        deadline = host.status(OP)["expires"]
        ledger_path = self.dir / "ledger.sqlite"
        saved_ledger = ledger_path.read_bytes()

        # 1) Retry sending with wrong ticket at expiry: rejected as expired, sealed against rollback.
        with patch.object(wd, "now_ms", return_value=deadline):
            self.refused("expired", "sending", OP, "--undelivered", "checked", "--attempt", "1", "--ticket", "wrong")
        with patch.object(wd, "now_ms", return_value=deadline - 1):
            self.refused("expired", "sending", OP, "--undelivered", "checked", "--attempt", "1", "--ticket", first)

        # 2) Retry sending when expiry is reached only between the first tx and observe():
        #    second _tx seals and rejects as expired before ticket check runs.
        ledger_path.write_bytes(saved_ledger)
        dispatch = wd.Dispatch(self.host)
        orig_observe = dispatch.observe
        clock_now = [deadline - 1]

        def expire_during_observe(job, **options):
            check = orig_observe(job, **options)
            clock_now[0] = deadline
            return check

        with patch.object(wd, "now_ms", side_effect=lambda: clock_now[0]):
            with patch.object(dispatch, "observe", expire_during_observe):
                with self.assertRaisesRegex(ValueError, "expired"):
                    dispatch.sending(OP, undelivered="checked", attempt=1, ticket="wrong")
        with patch.object(wd, "now_ms", return_value=deadline - 1):
            self.refused("expired", "sending", OP, "--undelivered", "checked", "--attempt", "1", "--ticket", first)

        # 3) sent() with wrong ticket at expiry: preserves "stale send ticket" error,
        #    but still records the seal so subsequent rollback sending/start is rejected.
        ledger_path.write_bytes(saved_ledger)
        with patch.object(wd, "now_ms", return_value=deadline):
            self.refused("stale send ticket", "sent", OP, "--ticket", "wrong", "--message", "m-bad")
        with patch.object(wd, "now_ms", return_value=deadline - 1):
            self.refused("expired", "sending", OP, "--undelivered", "checked", "--attempt", "1", "--ticket", first)

        # 4) sent() with valid ticket at expiry: preserves normal-clock behavior (records sent),
        #    and still records the seal so subsequent rollback start is rejected.
        ledger_path.write_bytes(saved_ledger)
        with patch.object(wd, "now_ms", return_value=deadline):
            self.assertEqual(self.ok("sent", OP, "--ticket", first, "--message", "m-sent")["recorded"], "letter sent")
        with patch.object(wd, "now_ms", return_value=deadline - 1):
            self.refused("expired", *self.reply("start", self.ack(), "m-start"))


if __name__ == "__main__":
    unittest.main()
