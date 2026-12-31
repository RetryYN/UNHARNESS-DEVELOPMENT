"""One mandated build from its reservation to the receipt of its PR. Real Git and SQLite, synthetic GitHub."""
from contextlib import closing
from copy import deepcopy
from dataclasses import replace
from io import BytesIO, StringIO
import json
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import development_supervisor as ds
import pr_flow as flow
import test_progress_sync as progress
import test_worker_dispatch as handwritten
from test_merge_evidence import REPO
import worker_dispatch as wd

HOUR = 3_600_000


class Case(unittest.TestCase):
    def setUp(self):
        self.d = handwritten.WorkerDispatch()
        self.addCleanup(self.d.doCleanups)
        self.d.setUp()
        self.config, self.now, self.base = self.d.config, self.d.now, self.d.repo.base
        data = json.loads(self.d.control.read_bytes())
        task, live = data["board"]["tasks"][0], data["live"]["A"]
        task["feature"] = "F-009"
        self.written = live["grants"]
        live["grants"] = {}  # Nothing is granted by hand.
        live["snapshot"]["run"] = wd.dev.identity(task, data["orders"]["A"])["run"]
        for row in live["snapshot"]["attempts"]:
            row["run"] = live["snapshot"]["run"]
        live["expires"] = self.now + 2 * HOUR
        self.data = data
        self.d.write("control.json", data)
        for seat in self.config["seats"].values():
            for proof in seat["proofs"].values():
                proof["expires_at"] = self.now + 2 * HOUR
        self.by_hand, self.config["permits"] = self.config["permits"], {}
        self.until = self.now + HOUR
        self.rule = dict(step="build", features=["F-009"], targets=[self.base], question="q1", expires=self.until,
                         max_operations=1, worker="dev", reviewer="check", contributors=[], revoked=False)
        self.config["mandates"] = {"m1": self.rule}
        self.d.write("host.json", self.config)

    def at(self, ms):
        return patch.object(wd, "now_ms", return_value=ms)

    def reserve(self):
        self.assertEqual(self.d.ok("reserve")["scheduled"]["dev"]["state"], "reserved")
        row, = self.d.ok("status")
        self.op = row["operation"]
        return row

    def ack(self, message="m-start"):
        return self.d.reply("start", self.d.ack(operation=self.op), message, operation=self.op)

    def result(self, run, head, message="m-result"):
        return self.d.reply("result", self.d.done(run, head, operation=self.op), message, operation=self.op)

    def sent(self, message):
        self.d.ok("sending", self.op)
        self.d.ok("sent", self.op, "--message", message)

    def begin(self):
        self.reserve()
        self.sent("m-sent")
        run = self.d.ok(*self.ack())["run"]
        self.sent("m-run")
        return run

    def interrupted(self, where, run, head):
        with patch.object(*where, side_effect=OSError("stopped here")):
            self.d.refused("stopped here", *self.result(run, head))

    def unchanged(self, reason, *args):
        """A refusal leaves every table and the control file as they were."""
        before = self.d.snapshot_all()
        self.d.refused(reason, *args)
        self.assertEqual(self.d.snapshot_all(), before)

    def stop(self, run, head):
        return self.d.supervisor().record_stop(
            self.op, 1, target=self.base, run=run, observed=("dev", "claude"), reason="revoked", evidence="stop-1",
            checkpoint=head, remaining="rest", contributors=(), actuals={wd.Dispatch(self.d.host).window("dev"): 1},
            terminated=True, children_terminated=True, edits_saved=True)


class MandateDispatch(Case):
    def test_from_the_mandate_to_the_receipt_of_the_build_with_restarts(self):
        before = json.loads(self.d.control.read_bytes())
        self.assertEqual(self.reserve()["next"], "letter, then sending")
        self.assertTrue(self.op.startswith("mandate:m1:A:build:"))
        self.assertEqual(self.d.ok("reserve")["assigned"]["dev"]["operation"], self.op)
        self.assertIn(self.op, self.d.ok("letter", self.op))
        self.sent("m-sent")
        first, again = (self.d.ok(*self.ack()) for _ in range(2))
        self.assertEqual((first["start"], again["start"], again["run"]), (True, False, first["run"]))
        self.sent("m-run")
        head = self.d.commit()
        self.assertEqual(self.d.ok("status")[0]["next"], "result")
        self.interrupted((wd.Supervisor, "confirm"), first["run"], head)
        self.interrupted((wd.Session, "receive"), first["run"], head)
        for _ in range(2):
            self.assertEqual(self.d.ok(*self.result(first["run"], head)), dict(phase="received", decision="done"))
        self.assertEqual((self.d.ok("status"), self.d.ok("reserve")["assigned"]), ([], {}))
        after = json.loads(self.d.control.read_bytes())
        self.assertEqual(after["live"]["A"].pop("build_output"), dict(operation=self.op, head=head))
        self.assertEqual(after, before)  # No grant was copied by hand or by the command.
        with wd.transaction(self.d.dir / "ledger.sqlite") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM gui_jobs").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT count(*),sum(actual) FROM portions WHERE actual IS NOT NULL")
                             .fetchone()[:], (1, 1))

    def changes(self):
        """Each stops a booked operation: the mandate, a seat, or a competing permission."""
        def rule(**changed):
            return lambda config, data: config["mandates"]["m1"].update(changed)

        def grant(step, operation):
            return lambda config, data: data["live"]["A"]["grants"].update(
                {step: dict(self.written[step], operation=operation)})

        return dict(
            removed=lambda config, data: config.update(mandates={}),
            absent=lambda config, data: config.pop("mandates"),
            revoked=rule(revoked=True), unclear=rule(revoked="no"), expired=rule(expires=self.now),
            extended=rule(expires=self.until + 1), worker=rule(worker="check"), reviewer=rule(reviewer="lead"),
            question=rule(question="q2"), target=rule(targets=["f" * 40]), feature=rule(features=["F-010"]),
            limit=rule(max_operations=2), extra=rule(note="x"), authors=rule(contributors=[["x", "gpt"]]),
            route=lambda config, data: config["seats"]["dev"].update(provider="other"),
            suite=lambda config, data: config["suites"]["review"].update(min_correct=0),
            permit=lambda config, data: config.update(permits={self.op: self.by_hand["A-build"]}, mandates={}),
            written=grant("build", "A-build"), exceeded=grant("test", "mandate:m1:A:test:other"),
            run=lambda config, data: data["live"]["A"]["snapshot"].update(run="other"))

    def refuses_every_change(self, *steps):
        config, control = deepcopy(self.config), self.d.control.read_bytes()
        for name, change in self.changes().items():
            changed, data = deepcopy(config), json.loads(control)
            change(changed, data)
            self.d.write("host.json", changed)
            self.d.write("control.json", data)
            for step in steps:
                with self.subTest(name, step=step[0]):
                    self.unchanged("mandate expired, withdrawn or changed", *step)
                    if step[0] in ("start", "sending"):
                        with self.at(self.until):
                            self.unchanged("mandate expired, withdrawn or changed", *step)
            self.d.write("host.json", config)
            self.d.control.write_bytes(control)
        with self.at(self.until):
            for step in steps:
                if step[0] in ("start", "sending"):  # Tested on separate bookings below.
                    continue
                with self.subTest("too late", step=step[0]):
                    self.unchanged("mandate expired, withdrawn or changed", *step)

    def test_an_unreadable_control_file_is_not_covered(self):
        dispatch, control = wd.Dispatch(self.d.host), self.d.control
        mandate = dispatch.mandate("m1")

        def covers():
            return ds.mandate_covers(control, (mandate,), mandate, "A", self.data["live"]["A"]["snapshot"]["run"],
                                     "build", {"mandate:m1:A:build:x"}, self.now)

        self.assertTrue(covers())
        for text in ("{", "[]", "{}", '{"live": []}', '{"live": {"A": null}}', '{"live": {"A": {"grants": {}}}}'):
            control.write_text(text, encoding="utf-8")
            with self.subTest(text):
                self.assertFalse(covers())
        control.unlink()
        self.assertFalse(covers())

    def test_the_limit_counts_every_operation_of_the_mandate_in_the_ledger(self):
        self.rule["max_operations"] = 2
        self.d.write("host.json", self.config)
        self.reserve()
        self.data["live"]["A"]["grants"] = {"test": dict(self.written["test"], operation="mandate:m1:A:test:other")}
        self.d.write("control.json", self.data)
        self.d.ok("letter", self.op)
        dispatch, third = wd.Dispatch(self.d.host), "mandate:m1:B:build:third"
        self.assertEqual(dispatch._operations(), {self.op})
        with wd.transaction(self.d.dir / "ledger.sqlite") as db:
            db.execute("INSERT INTO gui_mandate_grants VALUES(?,?,?,?,?)",
                       (dispatch._scope, "B", "build", "run", json.dumps(dict(operation=third))))
        self.assertEqual(dispatch._operations(), {self.op, third})
        self.unchanged("mandate expired, withdrawn or changed", "letter", self.op)
        with wd.transaction(self.d.dir / "ledger.sqlite") as db:
            db.execute("DELETE FROM gui_mandate_grants")
            self.assertEqual(dispatch._operations(db), {self.op})  # A booking counts without its grant.

    def test_expired_mandate_cannot_send_after_rollback(self):
        self.reserve()
        with self.at(self.until):
            self.d.refused("mandate expired", "sending", self.op)
        with self.at(self.until - 1):
            self.unchanged("not ready", "sending", self.op)

    def test_a_changed_mandate_stops_the_letter(self):
        self.reserve()
        self.refuses_every_change(("letter", self.op), ("sending", self.op))
        with self.at(self.now + 1000):
            self.d.ok("letter", self.op)

    def withdrawn_at_every_check(self, call):
        """Withdraw the mandate in the file just before each check of one running command, then restore it."""
        checked, number = wd.Dispatch.problem, 0

        def rows():
            with closing(sqlite3.connect(self.d.dir / "ledger.sqlite")) as db:
                return db.execute("SELECT * FROM gui_jobs").fetchall()

        while True:
            number, seen = number + 1, []

            def problem(dispatch, job, **kw):
                seen.append(None)
                if len(seen) == number:
                    self.d.write("host.json", dict(self.config, mandates={"m1": dict(self.rule, revoked=True)}))
                    seen[-1] = rows()
                return checked(dispatch, job, **kw)

            with patch.object(wd.Dispatch, "problem", problem):
                code, out = call()
            self.d.write("host.json", self.config)
            if len(seen) < number:
                self.assertEqual(code, 0, out)
                return number - 1
            with self.subTest(check=number):
                self.assertEqual(code, 1, out)
                self.assertEqual(rows(), seen[number - 1])  # Nothing advanced after the withdrawal.

    def test_a_withdrawal_during_a_command_stops_it(self):
        self.reserve()

        def every_check(*args):
            self.assertGreater(self.withdrawn_at_every_check(lambda: self.d.run_cli(*args)), 1)

        every_check("letter", self.op)
        self.d.ok("letter", self.op)
        self.sent("m-sent")
        every_check(*self.ack())
        self.d.ok("sending", self.op)
        every_check("sending", self.op, "--undelivered", "checked", "--attempt", "1")
        self.d.ok("sent", self.op, "--message", "m-run")
        every_check(*self.result(wd.Dispatch(self.d.host).job(self.op)["run"], self.d.commit()))

    def test_an_open_handle_sees_every_later_change(self):
        self.reserve()
        dispatch = wd.Dispatch(self.d.host)
        for text in (json.dumps(dict(self.config, mandates={"m1": dict(self.rule, revoked=True)})),
                     json.dumps(dict(self.config, mandates={"m1": dict(self.rule, revoked=0)})), "{", ""):
            self.d.host.write_text(text, encoding="utf-8")
            before = self.d.snapshot_all()
            for call in (dispatch.letter, dispatch.sending):
                with self.subTest(text[:9], call=call.__name__), self.assertRaisesRegex(ValueError, "mandate expired"):
                    call(self.op)
            self.assertEqual(self.d.snapshot_all(), before)
        self.d.write("host.json", self.config)
        self.assertEqual(dispatch.sending(self.op)["attempt"], 1)

    def test_a_withdrawal_during_the_booking_books_nothing(self):
        found = wd.Dispatch._review

        def review(dispatch, *args):
            self.d.write("host.json", dict(self.config, mandates={"m1": dict(self.rule, revoked=True)}))
            return found(dispatch, *args)

        with patch.object(wd.Dispatch, "_review", review):
            self.assertEqual(self.d.ok("reserve")["scheduled"], {})
        self.assertEqual(self.d.ok("status"), [])

    def test_scope_match_rejects_invalid_rules_even_when_ignoring_expiry(self):
        dispatch = wd.Dispatch(self.d.host)
        rule = dispatch.mandate("m1")
        run = self.data["live"]["A"]["snapshot"]["run"]
        self.assertTrue(ds.mandate_scope_matches(self.d.control, replace(rule, expires=0),
                                                  "A", run, "build", set()))
        for changes in (dict(revoked=True), dict(is_revoked=lambda: True), dict(max_operations=True),
                        dict(steps=frozenset({"scope"})), dict(steps=frozenset({"merge"})),
                        dict(features=frozenset({"F-010"})), dict(targets=frozenset({"other"}))):
            candidate = replace(rule, **changes)
            step = "merge" if "merge" in candidate.steps else "build"
            self.assertFalse(ds.mandate_scope_matches(self.d.control, candidate, "A", run, step, set()))

    def test_changed_request_never_records_a_clock_refusal(self):
        self.reserve()
        self.sent("m-sent")
        args = self.ack()
        for change in (lambda d: d["live"]["A"].update(enabled=False),
                       lambda d: d["board"]["tasks"][0].update(state="done"),
                       lambda d: d.update(free=[]),
                       lambda d: d["live"]["A"]["snapshot"].update(attempts=[]),
                       lambda d: d["live"]["A"].update(returns=123),
                       lambda d: d["orders"]["A"].update(paths=["outside/"]),
                       lambda d: d["board"]["tasks"][0].update(feature="F-010"),
                       lambda d: d["live"]["A"]["snapshot"].update(holds={"build": "security"})):
            data = deepcopy(self.data)
            change(data)
            self.d.write("control.json", data)
            for at in (self.now + 10000, self.until):
                with self.at(at):
                    self.unchanged("", *args)
        self.d.write("control.json", self.data)
        with self.at(self.now + 9999):
            self.d.ok(*args)

    def test_ack_reaches_mandate_expiry_during_verification(self):
        self.reserve()
        self.sent("m-sent")
        dispatch = wd.Dispatch(self.d.host)
        host, _ = dispatch._open()
        session = dispatch.session(host, "dev")
        seq = session.listen()[0]["seq"]
        with patch.object(wd, "now_ms", side_effect=[self.until - 1, self.until]):
            with self.assertRaises(ValueError):
                session.ack(seq)
        with self.at(self.until - 1):
            self.unchanged("not ready", *self.ack())

    def test_shorter_proof_cannot_reopen_under_a_still_valid_mandate(self):
        end = self.now + 60_000
        self.config["seats"]["dev"]["proofs"]["implementation"]["expires_at"] = end
        self.d.write("host.json", self.config)
        self.reserve()
        self.sent("m-sent")
        args = self.ack()
        self.assertEqual(wd.Dispatch(self.d.host).job(self.op)["expires"], end)
        self.assertLess(end, self.until)
        with self.at(end):
            self.d.refused("mandate expired", *args)
        with self.at(end - 1):
            self.unchanged("not ready", *args)

    def test_start_after_expiry_only_records_the_clock_floor(self):
        self.reserve()
        self.sent("m-sent")
        args = self.ack()
        before = self.d.snapshot_all()
        with self.at(self.until):
            self.d.refused("mandate expired", *args)
        after = self.d.snapshot_all()
        for snapshot in (before, after):
            snapshot.pop("raw_ledger")
        rows = after["tables"]["gui_jobs"]
        self.assertEqual(len(rows), 1)
        job = json.loads(rows[0][-1])
        self.assertEqual(job.pop("start_floor"), self.until)
        self.assertEqual(job, json.loads(before["tables"]["gui_jobs"][0][-1]))
        rows[0] = (*rows[0][:-1], before["tables"]["gui_jobs"][0][-1])
        self.assertEqual(before, after)
        with self.at(self.until - 1):
            self.unchanged("not ready", *args)

    def test_a_changed_mandate_stops_the_start(self):
        self.reserve()
        self.sent("m-sent")
        self.refuses_every_change(self.ack())
        self.d.ok(*self.ack())

    def test_a_changed_mandate_stops_the_start_confirmation_and_the_result(self):
        self.reserve()
        self.sent("m-sent")
        run = self.d.ok(*self.ack())["run"]
        self.refuses_every_change(("sending", self.op))
        self.sent("m-run")
        head = self.d.commit()
        self.refuses_every_change(self.result(run, head))
        with self.at(self.until - 1):
            self.assertEqual(self.d.ok(*self.result(run, head))["phase"], "received")

    def test_a_handed_in_result_still_needs_the_mandate(self):
        run = self.begin()
        head = self.d.commit()
        self.interrupted((wd.Supervisor, "confirm"), run, head)
        self.assertEqual(self.d.ok("status")[0]["phase"], "submitted")
        self.refuses_every_change(self.result(run, head))
        self.interrupted((wd.Session, "receive"), run, head)
        self.assertEqual(self.d.ok("status")[0]["phase"], "confirmed")
        self.refuses_every_change(self.result(run, head))
        # The supervisor can still close it: disable the request, then record the stop.
        self.config["mandates"]["m1"]["revoked"] = True
        self.d.write("host.json", self.config)
        with self.assertRaisesRegex(ValueError, "unrelated stop"):
            self.stop(run, head)
        data = json.loads(self.d.control.read_bytes())
        data["live"]["A"]["enabled"] = False
        self.d.write("control.json", data)
        self.assertEqual((self.stop(run, self.base), self.d.ok("status")), ("stopped", []))

    def test_started_work_can_be_stopped_after_the_mandate(self):
        run = self.begin()
        head = self.d.commit()
        with self.at(self.until):
            self.assertIn("mandate expired", self.d.ok("status")[0]["next"])
            self.assertEqual((self.stop(run, head), self.d.ok("status")), ("stopped", []))

    def test_a_result_under_a_handwritten_permit_outlives_its_deadline(self):
        """The same times as above. Only the source of the permission differs."""
        self.data["live"]["A"]["grants"] = {"build": self.written["build"]}
        self.d.write("control.json", self.data)
        self.config["permits"] = self.by_hand
        permit = self.by_hand["A-build"]
        permit.update(run=self.data["live"]["A"]["snapshot"]["run"], deadline=self.until)
        self.d.write("host.json", self.config)  # The mandate stays, but does not take over.
        run = self.begin()
        self.assertEqual(self.op, "A-build")
        head = self.d.commit()
        self.interrupted((wd.Supervisor, "confirm"), run, head)
        with self.at(self.until):
            self.assertEqual(self.d.ok(*self.result(run, head))["phase"], "received")

    def test_only_a_valid_mandate_is_accepted(self):
        def rule(**changed):
            return lambda config: config["mandates"]["m1"].update(changed)

        def renamed(name):
            return lambda config: config.update(mandates={name: self.rule})

        for change in (rule(step="test"), rule(features="F-009"), rule(targets=self.base), rule(features=[]),
                       rule(revoked="no"), rule(revoked=None), rule(max_operations=0), rule(max_operations=True),
                       rule(expires=None), rule(question=" "), rule(question="two words"), rule(worker="nobody"), rule(reviewer="nobody"),
                       rule(contributors=None), rule(note="x"), lambda c: c["mandates"]["m1"].pop("revoked"),
                       renamed("m:1"), renamed(""), lambda c: c.update(mandates=[]),
                       lambda c: c.update(permits={"mandate:m1:A:build:x": self.by_hand["A-build"]})):
            config = deepcopy(self.config)
            change(config)
            self.d.write("host.json", config)
            with self.subTest(config["mandates"], permits=list(config["permits"])):
                self.unchanged("", "reserve")

    def test_an_inactive_or_unrelated_mandate_books_nothing(self):
        for changed in (dict(revoked=True), dict(expires=self.now - 1), dict(features=["F-010"]),
                        dict(targets=["f" * 40]), dict(worker="check", reviewer="dev")):
            self.d.write("host.json", dict(self.config, mandates={"m1": dict(self.rule, **changed)}))
            with self.subTest(changed):
                self.assertEqual(self.d.ok("reserve")["scheduled"], {})
        self.d.write("host.json", dict(self.config, mandates=dict(m1=self.rule, m2=self.rule)))
        self.assertEqual(self.d.ok("reserve")["scheduled"], {})  # Two mandates are ambiguous.
        self.assertEqual(self.d.ok("status"), [])

    def test_a_build_without_an_independent_reviewer_is_not_booked(self):
        for changed in (dict(reviewer="dev"), dict(contributors=[["other", "gemini"]])):
            self.d.write("host.json", dict(self.config, mandates={"m1": dict(self.rule, **changed)}))
            with self.subTest(changed):
                self.assertEqual(self.d.ok("reserve")["scheduled"], {})
        self.d.write("host.json", self.config)
        self.reserve()

    def test_the_booking_ends_with_the_mandate_or_the_grading_record(self):
        for until in (self.now + 60_000, self.now + 2 * HOUR):
            with self.subTest(until=until):
                case = Case()
                self.addCleanup(case.doCleanups)
                case.setUp()
                proofs = case.config["seats"]["dev"]["proofs"]
                proofs["implementation"]["expires_at"] = until
                case.d.write("host.json", case.config)
                case.reserve()
                job = wd.Dispatch(case.d.host).job(case.op)
                self.assertEqual(job["brief"]["deadline"], min(until, case.until))

    def test_the_host_adds_only_evidence_and_a_plan_to_a_mandated_permit(self):
        permit = ds.Permit("A", "run", "build", "q1", 100, ("route",))
        more = replace(permit, deadline=99, evidence=("e",), review_plan="plan")
        self.assertEqual(ds._completed(permit, lambda p: more), more)
        for wrong in (None, replace(permit, deadline=101), replace(permit, deadline=None),
                      replace(permit, routes=()), replace(permit, run="other"), replace(permit, question="q2"),
                      replace(permit, contributors=())):
            with self.subTest(wrong), self.assertRaisesRegex(ValueError, "changed mandated permit"):
                ds._completed(permit, lambda p: wrong)


class Receipt(Case):
    def github(self, built, **changed):
        """The PR of this build after its merge, with the responses of the existing fixture."""
        pull = progress.Progress()
        self.addCleanup(pull.doCleanups)
        pull.setUp()
        pull.renumber_pr()
        pull.merge()
        pull.pr["head"]["sha"], pull.pr["base"]["sha"] = built, self.base
        for key, value in changed.items():
            pull.pr[key]["sha"] = value
        return pull.reader()

    def receive(self, state, links, get):
        paths = [str(self.d.write(name, value)) for name, value in (("state.json", state), ("links.json", links))]
        given, out = dict(ref="example/receipt/1", recipient="lead", verified=True), StringIO()
        with patch("sys.argv", ["pr_flow.py", "receive", *paths, "A"]), patch("sys.stdout", out), \
                patch("sys.stderr", out), patch.object(flow, "pages", get), \
                patch("sys.stdin", SimpleNamespace(buffer=BytesIO(json.dumps(given).encode()))):
            return flow.main(), out.getvalue()

    def built(self):
        run = self.begin()
        head = self.d.commit()
        self.d.ok(*self.result(run, head))
        return head

    def link(self, *extra):
        return ("link", self.op, "--repository", REPO, "--number", "11", "--recipient", "lead", *extra)

    def test_the_received_build_reaches_the_receipt_of_its_pr(self):
        head = self.built()
        control = json.loads(self.d.control.read_bytes())
        state, links = self.d.ok("state", self.op), self.d.ok(*self.link())
        self.assertEqual(state.keys(), {"board", "orders", "live", "free"})
        self.assertEqual(state["live"]["A"]["accepted_head"], head)
        self.assertEqual(links["A"]["head"], head)
        get = self.github(head)
        code, out = self.receive(state, links, get)
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["refresh"]["states"], {"A": "received"})

        def refused(why, state, links, get):
            code, out = self.receive(state, links, get)
            self.assertEqual(code, 1, out)
            self.assertIn("task state is refresh, not receive: " + why, out)

        refused("the control file does not hold the received build", control, links, get)
        refused("the PR moved to " + "e" * 40, state, links, self.github(head, head="e" * 40))
        refused("the PR base is " + "e" * 40, state, links, self.github(head, base="e" * 40))
        for wrong, why in ((dict(head="e" * 40), "the link names"), (dict(run="other"), "the link belongs to another")):
            refused(why, state, dict(A=dict(links["A"], **wrong)), get)
        other = deepcopy(control)
        other["live"]["A"]["build_output"]["head"] = "e" * 40
        refused("the link names", other, links, get)
        later = deepcopy(state)  # A build after the received one was written, but not received.
        later["live"]["A"]["build_output"]["head"] = "e" * 40
        refused("the link names", later, dict(A=dict(links["A"], head="e" * 40)), get)
        with patch.object(flow, "moved", side_effect=KeyError("missing")):
            self.assertIn("task state is refresh, not receive\n", self.receive(control, links, get)[1])
        # What happened after the merge is recorded even if the mandate has ended since.
        for ended in (dict(self.rule, revoked=True), dict(self.rule, expires=self.now)):
            self.d.write("host.json", dict(self.config, mandates={"m1": ended}))
            code, out = self.receive(self.d.ok("state", self.op), self.d.ok(*self.link()), get)
            self.assertEqual(code, 0, out)

    def test_only_the_current_received_build_is_handed_on(self):
        run = self.begin()
        self.unchanged("no received build: started", "state", self.op)
        head = self.d.commit()
        self.interrupted((wd.Session, "receive"), run, head)
        self.unchanged("no received build: confirmed", *self.link())
        self.d.ok(*self.result(run, head))
        control = json.loads(self.d.control.read_bytes())

        def changed(**live):
            data = deepcopy(control)
            data["live"]["A"].update(live)
            self.d.write("control.json", data)

        changed(returns={self.op: "implementation"})
        self.unchanged("returned or replaced", "state", self.op)
        changed(snapshot=dict(control["live"]["A"]["snapshot"], origin_ms=self.now - 1))
        self.unchanged("restore the request", "state", self.op)
        changed(snapshot=dict(control["live"]["A"]["snapshot"], run="other"))
        self.unchanged("former run", *self.link())
        changed()
        self.assertEqual(self.d.ok("state", self.op)["live"]["A"]["accepted_head"], head)

    def test_other_links_and_decisions_are_kept(self):
        self.built()
        known = dict(B=None, C=dict(number=3))
        path = str(self.d.write("known.json", known))
        both = self.d.ok(*self.link("--links", path))
        self.assertEqual({k: both[k] for k in "BC"}, known)
        self.d.write("known.json", both)
        self.assertEqual(self.d.ok(*self.link("--links", path)), both)
        for entry in (None, dict(both["A"], number=12), dict(both["A"], decision=dict(kind="rejected"))):
            self.d.write("known.json", dict(known, A=entry))
            self.unchanged("already has another link or a decision", *self.link("--links", path))
        self.d.write("known.json", [])
        self.unchanged("invalid links", *self.link("--links", path))
        for wrong in ("0", "-1"):
            self.unchanged("missing PR", *("--number=" + wrong if a == "11" else a for a in self.link()
                                           if a != "--number"))

    def test_a_wrong_board_row_keeps_its_reason(self):
        self.built()
        data = json.loads(self.d.control.read_bytes())
        data["board"]["tasks"].append(dict(id="B", title="broken"))
        self.d.write("control.json", data)
        self.assertEqual(self.d.ok("state", self.op)["board"], data["board"])


if __name__ == "__main__":
    unittest.main()
