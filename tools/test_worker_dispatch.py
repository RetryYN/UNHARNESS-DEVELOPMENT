"""Real Git and SQLite in temporary folders. Seats, threads and replies are synthetic."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import test_development as cases
import test_work_scope
import worker_dispatch as wd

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
        proof = dict(judged_at=1, expires_at=now + 3_600_000, elapsed_ms=1, usage=1)
        seats = {name: dict(family=family, provider=provider, model=name + "-model", epoch=1,
                            thread="thread-" + name, proof=proof)
                 for name, provider, family in (("lead", "openai", "gpt"), ("dev", "anthropic", "claude"),
                                                ("check", "gemini", "gemini"))}
        permit = dict(request="A", run=live["snapshot"]["run"], step="build", question="q1",
                      deadline=now + 1_800_000, worker="dev", reviewer="check")
        self.config = dict(ledger="ledger.sqlite", control="control.json", ids=["tenant", "contract", "project"],
                           window=[0, now + 7_200_000], runs=5, lead="lead", seats=seats, permits={OP: permit})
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
        return self.ok(*self.reply("start", self.ack(), "m-start"))["run"]

    def commit(self, path="area/done"):
        (self.repo.root / path).write_bytes(b"built")
        return self.repo.commit()

    def done(self, run, head, **changed):
        return dict(dict(operation=OP, generation=1, run=run, verdict="done", output=head, summary="built",
                         checks=[dict(command="unit", exit=0)], children=[]), **changed)

    def phase(self):
        return wd.Dispatch(self.host).job(OP)["phase"]

    def test_one_operation_from_reservation_to_receipt_with_restarts(self):
        self.assertEqual(self.ok("status"), [dict(operation=OP, phase="unreserved", next="reserve")])
        self.assertEqual(self.ok("reserve")["scheduled"]["dev"]["state"], "reserved")
        self.assertEqual(self.ok("reserve")["assigned"].get("dev", {}).get("operation"), OP)
        letter = self.ok("letter", OP)
        self.assertEqual(letter, self.ok("letter", OP))
        for part in (OP, self.repo.base, "area/", "q1", "build", '"verdict": "done"'):
            self.assertIn(part, letter)
        self.assertEqual(self.ok("status")[0]["next"], "letter, then sending")
        self.assertEqual(self.ok("sending", OP)["send"], "thread-dev")
        self.assertIn("sending --undelivered", self.ok("status")[0]["next"])
        for _ in range(2):
            self.ok("sent", OP, "--message", "m-sent")
        start = self.reply("start", self.ack(), "m-start")
        first, again = self.ok(*start), self.ok(*start)
        self.assertEqual((first["start"], again["start"], again["run"]), (True, False, first["run"]))
        head = self.commit()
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
                             ["sending", "sent", "start", "result"])

    def test_no_resend_while_the_result_is_unknown(self):
        self.ok("reserve")
        self.refused("no open send", "sent", OP, "--message", "m-early")
        self.ok("sending", OP)
        self.refused("unknown send result", "sending", OP)
        self.ok("sending", OP, "--undelivered", "read the thread, no such message")
        self.ok("sent", OP, "--message", "m-sent")
        self.refused("already sent", "sending", OP, "--undelivered", "again")

    def test_start_requires_the_matching_reply(self):
        self.ok("reserve")
        self.refused("nothing was sent", *self.reply("start", self.ack(), "m-unsent"))
        self.ok("sending", OP)
        self.ok("sent", OP, "--message", "m-sent")
        for reason, value, message, sender in (
                ("another operation", self.ack(operation="A-test"), "m-1", "thread-dev"),
                ("another generation", self.ack(generation=2), "m-2", "thread-dev"),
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
        before = self.control.read_bytes()

        def refuse(reason, message, value, **kw):
            with self.subTest(reason):
                self.refused(reason, *self.reply("result", value, message, **kw))

        refuse("no new commit", "r-0", self.done(run, self.repo.base))
        head = self.commit()
        refuse("another run", "r-1", self.done("other", head))
        refuse("checks did not pass", "r-2", self.done(run, head, checks=[dict(command="unit", exit=1)]))
        refuse("checks did not pass", "r-3", self.done(run, head, checks=[]))
        refuse("observed model", "r-4", self.done(run, head), model="other-model")
        refuse("message ID already used", "m-start", self.done(run, head))
        (self.repo.root / "area" / "loose").write_bytes(b"x")
        refuse("uncommitted changes", "r-5", self.done(run, head))
        (self.repo.root / "area" / "loose").unlink()
        outside = self.commit("outside")
        refuse("outside the permitted paths", "r-6", self.done(run, outside))
        self.repo.git("checkout", "-q", "--detach", self.parent)
        refuse("descend", "r-7", self.done(run, self.commit("area/sibling")))
        self.assertEqual((self.phase(), self.control.read_bytes()), ("started", before))

    def test_a_submitted_result_cannot_change(self):
        run = self.begin()
        head = self.commit()
        with patch.object(wd.Supervisor, "confirm", side_effect=OSError("stopped here")):
            self.refused("stopped here", *self.reply("result", self.done(run, head), "m-result"))
        self.refused("cannot change", *self.reply("result", self.done(run, head, summary="other"), "m-second"))

    def test_withdrawn_permit_stops_the_send_and_the_start(self):
        self.ok("reserve")
        self.write("host.json", dict(self.config, permits={}))
        self.assertIn("permit withdrawn", self.ok("status")[0]["next"])
        self.refused("withdrawn or expired", "sending", OP)
        self.write("host.json", self.config)
        later = wd.now_ms() + 7_200_000
        with patch.object(wd, "now_ms", return_value=later):
            self.assertIn("expired", self.ok("status")[0]["next"])
            self.refused("withdrawn or expired", "sending", OP)
        self.ok("sending", OP)
        self.ok("sent", OP, "--message", "m-sent")
        self.write("host.json", dict(self.config, permits={}))
        self.refused("changed evidence or authority", *self.reply("start", self.ack(), "m-start"))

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


if __name__ == "__main__":
    unittest.main()
