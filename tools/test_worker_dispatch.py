"""Real Git and SQLite in temporary folders. Seats, threads and replies are synthetic."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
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

    def write(self, name, value):
        path = self.dir / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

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
        self.ok("sent", OP, "--message", "m-sent")

    def begin(self):
        self.send()
        run = self.ok(*self.reply("start", self.ack(), "m-start"))["run"]
        self.ok("sending", OP)
        self.ok("sent", OP, "--message", "m-run")
        return run

    def edited(self, change):
        """Write a changed copy of the configuration, as a hand edit would."""
        config = deepcopy(self.config)
        change(config)
        self.write("host.json", config)

    def records(self):
        with wd.transaction(self.dir / "ledger.sqlite") as db:
            log = [tuple(r) for r in db.execute("SELECT * FROM dispatch_log ORDER BY rowid")]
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
            self.ok("sent", OP, "--message", "m-sent")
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
        self.refused("message ID already used", "sent", OP, "--message", "m-sent")  # That was the letter.
        for _ in range(2):
            self.ok("sent", OP, "--message", "m-run")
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

    def test_no_resend_while_the_result_is_unknown(self):
        self.ok("reserve")
        self.refused("no open send", "sent", OP, "--message", "m-early")
        self.refused("not started", *self.reply("result", self.done("none", self.repo.base), "m-early"))
        self.ok("sending", OP)
        again = ("sending", OP, "--undelivered", "read the thread, no such message")
        for args in (("sending", OP), again, (*again, "--attempt", "2"), ("sending", OP, "--attempt", "1")):
            self.refused("unknown send result", *args)
        self.refused("record the sent letter", *self.reply("start", self.ack(), "m-start"))
        self.assertEqual(self.ok(*again, "--attempt", "1")["attempt"], 2)
        self.refused("unknown send result", *again, "--attempt", "1")  # A second caller checked the same attempt.
        self.refused("no message ID", "sent", OP, "--message", " ")
        self.ok("sent", OP, "--message", "m-sent")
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
        self.ok("sent", OP, "--message", "m-sent")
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
        self.refused("message ID already used", "sent", OP, "--message", "m-start")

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
        self.assertEqual(json.loads(self.control.read_bytes()), json.loads(before[1]))
        people = dict(children=[["sub1", "claude"]], imported=[["sub2", "gemini"]])
        self.assertEqual(self.ok(*self.reply("result", self.done(run, head, **people), "m-real"))["phase"], "received")
        dispatch = wd.Dispatch(self.host)
        authors = wd.dev.contributors(wd.dev.snapshot(dispatch.host), "A", head)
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
            self.refused("expired", "sending", OP)
        self.ok("sending", OP)
        self.ok("sent", OP, "--message", "m-sent")
        self.write("host.json", dict(self.config, permits={}))
        before = self.records()
        self.refused("permit withdrawn", *self.reply("start", self.ack(), "m-start"))
        self.assertEqual(self.records(), before)
        self.write("host.json", self.config)
        run = self.ok(*self.reply("start", self.ack(), "m-start"))["run"]
        self.ok("sending", OP)
        self.ok("sent", OP, "--message", "m-run")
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
            for number, change in enumerate(changes[:limit]):
                with self.subTest(number=number, steps=len(steps)):
                    write(change)
                    before = self.records()
                    for step in steps:
                        self.refused("request changed or stopped", *step)
                    if number < 5:
                        self.assertIn("request changed or stopped", self.ok("status")[0]["next"])
                    self.assertEqual(self.records(), before)
            write(lambda d: None)

        every_step_refuses(("letter", OP), limit=None)
        write(order(paths=["outside/"]))  # Changed after the check: the letter still never shows another scope.
        with patch.object(wd.Dispatch, "ready"):
            self.refused("not the booked order", "letter", OP)
        every_step_refuses(("sending", OP))
        self.ok("sending", OP)
        write(changes[0])
        self.ok("sent", OP, "--message", "m-sent")  # What already happened is still recorded.
        every_step_refuses(("letter", OP), self.reply("start", self.ack(), "m-start"))
        run = self.ok(*self.reply("start", self.ack(), "m-start"))["run"]
        every_step_refuses(("sending", OP))  # The confirmation lets the worker change files.
        self.ok("sending", OP)
        self.ok("sent", OP, "--message", "m-run")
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
        dispatch.host.bind(dispatch.peer("dev"), dispatch.route("dev"), "claude", self.config["window"][1])
        self.refused("connection changed", *result)
        dispatch.host.reconnect(dispatch.peer("dev"), OP, 1, run, evidence="same-run")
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
        def mistaken(config):
            config["seats"]["dev"]["family"] = "gpt"
            config["permits"][OP]["step"] = "test"

        self.edited(mistaken)
        self.refused("only the build step", "reserve")
        self.write("host.json", self.config)
        self.refused("the seat of dev changed", "reserve")
        self.edited(lambda c: c["seats"]["dev"].update(model="other", family="gpt"))
        self.refused("the seat of dev changed", "reserve")
        self.edited(lambda c: c["seats"]["dev"].update(epoch=0))
        self.refused("the seat of dev changed", "reserve")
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

        def last_moment(*args):
            with at(until):
                self.refused("expired", *args)
            with at(until - 1):
                return self.ok(*args)

        self.ok("reserve")
        last_moment("letter", OP)
        last_moment("sending", OP)
        self.ok("sent", OP, "--message", "m-sent")
        run = last_moment(*self.reply("start", self.ack(), "m-start"))["run"]
        last_moment("sending", OP)
        self.ok("sent", OP, "--message", "m-run")
        last_moment(*self.reply("result", self.done(run, self.commit()), "m-result"))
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
        wd.Dispatch(self.host).host.declare_origin(self.repo.base, "prior-step", (("check", "gemini"),))
        self.assertIn("no-review-route", json.dumps(self.ok("reserve")["held"]))
        self.assertEqual(self.ok("status")[0]["phase"], "unreserved")

    def test_two_commands_keep_both_outputs_in_the_control_file(self):
        data = json.loads(self.control.read_bytes())
        data["live"]["B"] = deepcopy(data["live"]["A"])
        self.write("control.json", data)
        wd.Dispatch(self.host).host.use_development(self.control)
        outputs = {key: dict(operation=key + "-build", head=key * 40) for key in ("A", "B")}
        sides = [wd.Dispatch(self.host) for _ in outputs]
        with ThreadPoolExecutor(2) as pool:
            for _ in range(10):
                self.write("control.json", data)
                list(pool.map(lambda side, key: side.register(key, outputs[key]), sides, outputs))
                live = json.loads(self.control.read_bytes())["live"]
                self.assertEqual({k: live[k]["build_output"] for k in outputs}, outputs)
        self.assertEqual(sides[0].register("A", None, expected=outputs["B"]), outputs["A"])  # Not ours to undo.
        self.assertEqual(json.loads(self.control.read_bytes())["live"]["A"]["build_output"], outputs["A"])

    def test_only_build_permits_are_used(self):
        self.config["permits"][OP]["step"] = "test"
        self.write("host.json", self.config)
        self.refused("only the build step", "reserve")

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
        steps = (("status",), ("reserve",), ("letter", OP), ("sending", OP), ("sent", OP, "--message", "m-sent"),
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
        self.ok("sent", OP, "--message", "m-sent")
        switched()
        self.ok(*self.reply("start", self.ack(), "m-start"))
        switched()
        # An object opened before the switch reads the same file for its own checks and those of the supervisor.
        dispatch = wd.Dispatch(self.host)
        dispatch.configured = self.dir / "other.json"
        self.assertIn("changed control path", dispatch.problem(dispatch.host.status(OP)))
        for step in (lambda: dispatch.sending(OP), lambda: dispatch.order(dispatch.host.status(OP)),
                     lambda: dispatch.sent(OP, "m"), lambda: dispatch.register("A", None), dispatch.status,
                     dispatch.reserve):
            with self.assertRaisesRegex(ValueError, "changed control path"):
                step()

    def test_a_registered_control_file_stays_before_any_booking(self):
        wd.Dispatch(self.host).host.use_development(self.control)
        self.write("other.json", json.loads(self.control.read_bytes()))
        self.write("host.json", dict(self.config, control="other.json"))
        for step in ("status", "reserve"):
            self.refused("changed control path", step)

    def test_a_ledger_without_a_control_file_is_refused(self):
        early = wd.Dispatch(self.host)
        self.assertEqual(early.status()[0]["phase"], "unreserved")
        self.ok("reserve")
        # Opened before the first booking, so this one never saw the control file of the ledger.
        self.assertIn("not enabled", early.problem(early.host.status(OP)))
        for step in (lambda: early.letter(OP), lambda: early.sending(OP), lambda: early.sent(OP, "m"), early.status):
            with self.assertRaisesRegex(ValueError, "development scope not enabled"):
                step()
        with wd.transaction(self.dir / "ledger.sqlite") as db:
            db.execute("DELETE FROM gui_development")
        for step in (("status",), ("reserve",), ("letter", OP), ("sending", OP), ("sent", OP, "--message", "m-sent"),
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
            wd.Dispatch(self.host).host.expire(OP, 1, unused_proof="unused")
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
        host = wd.Dispatch(self.host).host
        head = self.commit()
        with patch.object(wd, "now_ms", return_value=self.now + 1_800_000):
            host.record_stop(OP, 1, target=self.repo.base, run=run, observed=("dev", "claude"), reason="revoked",
                             evidence="stop-1", checkpoint=head, remaining="rest", contributors=(),
                             actuals={wd.Dispatch(self.host).window("dev"): 1}, terminated=True,
                             children_terminated=True, edits_saved=True)
        self.assertEqual(self.ok("status"), [])
        self.write("host.json", self.config)
        self.assertEqual(self.ok("status"), [])
        before = self.records()
        self.refused("already closed: stopped", *self.reply("result", self.done(run, head), "m-late"))
        self.assertEqual(self.records(), before)


if __name__ == "__main__":
    unittest.main()
