"""Hand one permitted build to a worker in another thread and return the start and result to the ledger.

Host only. Messages are sent by the supervisor with existing tools, never by this command.
The hand-written configuration and the records stay outside every worktree.
"""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from threading import Event

import development as dev
import development_supervisor as ds

sys.path.insert(0, str(dev.ROOT / "unharness"))
from allowance import Ledger, Policy, Window
from benchmarks import Evidence, Suite, Trial
from continuation import Route
from gui_relay import Peer, Session, Supervisor, _current, _load
from placement import Candidate, Need, ReviewPlan, Task, _identity
from runtime import now_ms, transaction

# Every phase of gui_relay.py: what still limits it here, and the next step to show.
PHASES = dict(prepared=("offer", "not handled by this command"), offered=("offer", "start"),
              acknowledged=("offer", "start"), started=("work", "result"),
              submitted=("handed in", "result again"), confirmed=("handed in", "result again"),
              received=("closed", None), stopped=("closed", None), expired=("closed", None),
              transferred=("closed", None))


class Dispatch:
    def __init__(self, path):
        path = Path(path).resolve(strict=True)
        self.config = dev.read(path)
        control = dev.check_location(path.parent / self.config["control"])
        ledger = (path.parent / self.config["ledger"]).resolve()
        for private in (path, ledger):
            dev.require(dev.ROOT not in private.parents, "configuration and records must be outside the checkout")
            dev.check_roots(dev.read(control), private)
        self.configured, self.seats = control, self.config["seats"]
        self.host = Supervisor(Ledger(ledger), *self.config["ids"], verify=self.verify, clock=lambda: now_ms())
        with transaction(ledger) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS dispatch_log(
                scope TEXT, operation TEXT, generation INTEGER, kind TEXT, message TEXT, body TEXT,
                UNIQUE(scope,message))""")
            used = db.execute("SELECT 1 FROM gui_jobs WHERE scope=?", (self.host.scope,)).fetchone()
        if used or self.host._control is not None:
            self.control  # Refuse every command on another control file, also those which only read.

    @property
    def control(self):
        """The one control file for every reading and writing here: the file the ledger was opened with."""
        dev.require(self.host.development_path() == self.configured, "changed control path")
        return self.configured

    def terms(self, operation, permit):
        """Fingerprint of everything the booking relied on. A handoff keeps the one of the former operation."""
        seats = [{k: v for k, v in self.seats[permit[role]].items() if k != "epoch"} for role in ("worker", "reviewer")]
        fixed = json.dumps([operation, permit, seats, *(self.config[k] for k in ("suites", "window", "lead"))],
                           sort_keys=True)
        return "permit:" + sha256(fixed.encode()).hexdigest()

    def problem(self, job):
        """What the configuration alone decides. The supervisor asks again inside its own transactions."""
        limit = PHASES.get(job["phase"], ("unknown phase",))[0]
        try:
            self.control
        except ValueError as exc:
            return f"{exc}: restore it"
        if limit == "closed":  # The supervisor checks how it ends. Closing work needs no live permit.
            return None
        permit = self.config["permits"].get(job["operation"])
        try:
            seat = self.seats[job["actor"]]
            # A handoff or transfer appends its permit, so only the last one is in force.
            booked = [e for e in job["brief"]["evidence"] if e.startswith("permit:")][-1:]
            same = (job["actor"] == permit["worker"] and booked == [self.terms(job["operation"], permit)]
                    and (job["actor"], job["family"]) == _identity((job["actor"], seat["family"]))
                    and job["route"] == self.route(job["actor"]).key())
        except dev.INVALID:
            same = False
        if not same:
            return "permit withdrawn or changed: restore it, or stop the work with the supervisor"
        # A result handed in on time may still be confirmed after an interruption.
        if limit == "handed in":
            return None
        if limit not in ("offer", "work"):
            return limit
        if now_ms() >= (job["expires"] if limit == "offer" else job["brief"]["deadline"]):
            return "expired: not handled by this command, close the work with the supervisor"
        return None

    def observe(self, job, *, unsent=False):
        """The supervisor's own judgement of the request, for blocked(). It reads Git, so never under the lock."""
        operation, why = job["operation"], None
        offer = PHASES[job["phase"]][0] == "offer"
        try:
            if offer or unsent:  # Nothing was handed over yet, so check as if starting.
                return self.host._process(operation, starting=offer)
            state, reason = dev.judge(self.host)[1].get(operation, ("usable", None))
            why = None if state == "usable" else reason
        except (*dev.INVALID, subprocess.SubprocessError) as exc:
            why = str(exc)

        def check(db, job):
            dev.require(why is None, why)

        return check

    def blocked(self, db, job, check):
        """Permit, connection of both ends and request, in one transaction with the record that follows."""
        why = self.problem(job)
        if why:
            return why
        if PHASES[job["phase"]][0] == "closed":
            return "already closed: " + job["phase"]
        if self.seats[job["actor"]].get("epoch") != job["epoch"]:
            return (f"connection changed: put epoch {job['epoch']} back, or reconnect the started work "
                    "with the supervisor first")
        try:
            for actor in (job["actor"], self.config["lead"]):
                _current(db, self.host.scope, self.peer(actor), now_ms())
        except dev.INVALID as exc:  # A missing seat must not hide the state of the other work.
            return f"{'missing seat' if isinstance(exc, KeyError) else exc}: {actor}"
        try:
            check(db, deepcopy(job))
        except ValueError as exc:
            return f"request changed or stopped: restore it, or stop the work with the supervisor ({exc})"
        return None

    def ready(self, job):
        check = self.observe(job)
        with transaction(self.host.path) as db:
            why = self.blocked(db, job, check)
        dev.require(why is None, why)

    def verify(self, job):
        return self.problem(job) is None

    def peer(self, actor):
        return Peer(actor, self.seats[actor]["epoch"])

    def session(self, actor):
        return Session(self.host, self.peer(actor))

    def window(self, actor):
        return Window(*self.config["ids"][:2], actor, "dispatch-runs", "local-cap", *self.config["window"], "runs")

    def route(self, actor):
        seat = self.seats[actor]
        return Route(seat["provider"], seat["model"], "t3-thread", "t3-reply/" + actor, "v1")

    def suite(self, stage):
        rule = self.config["suites"][stage]
        return Suite(stage, *(rule[k] for k in ("revision", "conditions", "version")),
                     tuple(rule["cases"]), tuple(rule["required"]), rule["unit"])

    def evidence(self, actor, stage):
        """The grading record exactly as judged. placement.py decides whether it fits this seat and stage."""
        proof = self.seats[actor].get("proofs", {}).get(stage)
        if proof is None:
            return None
        graded = proof["suite"]
        return Evidence(
            Suite(*(graded[k] for k in ("stage", "revision", "conditions", "version")),
                  tuple(graded["cases"]), tuple(graded["required"]), graded["unit"]),
            Route(*proof["route"]).key(), proof["actual_model"], proof["judged_at"], proof["expires_at"],
            proof["independent"], tuple(Trial(**row) for row in proof["trials"]))

    def candidate(self, actor, task, until, independent=None):
        return Candidate(task, self.route(actor), self.evidence(actor, task.suite.stage),
                         (Need(self.window(actor), 1),), until, independent=independent)

    def authors(self, data, permit, target):
        """Everyone the ledger knows, plus those the supervisor confirmed by hand. None if unknown."""
        try:
            found = dev.contributors(data, permit["request"], target)
        except (*dev.INVALID, subprocess.SubprocessError):
            return None
        return tuple(sorted(found | set(pairs(permit["contributors"]))))

    def setup(self):
        """Every step can be repeated after an interruption."""
        with transaction(self.host.path) as db:
            bound = {r["actor"]: dict(r) for r in db.execute("SELECT * FROM gui_peers WHERE scope=?",
                                                             (self.host.scope,))}
            jobs = [json.loads(r[0]) for r in db.execute("SELECT data FROM gui_jobs WHERE scope=?",
                                                         (self.host.scope,))]
        for job in jobs:  # A new connection would leave this booking with nobody who can use it.
            if PHASES[job["phase"]][0] != "closed" and job["actor"] in self.seats:
                dev.require(self.seats[job["actor"]]["epoch"] <= max(job["epoch"], bound[job["actor"]]["epoch"]),
                            f"{job['operation']} still uses epoch {job['epoch']} of {job['actor']}: keep it")
        fresh = [actor for actor, seat in self.seats.items() if actor not in bound
                 or bound[actor]["epoch"] < seat["epoch"]]
        for actor, seat in self.seats.items():  # An earlier attempt may have bound a seat that was wrong.
            identity = _identity((actor, seat["family"]))
            dev.require(identity, f"unknown family of {actor}")
            dev.require(actor in fresh or [bound[actor][k] for k in ("epoch", "family", "route", "channel")]
                        == [seat["epoch"], identity[1], self.route(actor).key(), "gui"],
                        f"the seat of {actor} changed: raise its epoch")
        for actor, seat in self.seats.items():
            if actor in fresh:
                self.host.ledger.configure(self.window(actor), Policy(cap=self.config["runs"]))
                self.host.bind(self.peer(actor), self.route(actor), seat["family"], self.config["window"][1])
        if self.host._control is None:
            self.host.use_development(self.configured)
        self.control

    def permits(self):
        data = dev.snapshot(self.host)
        result = {}
        for operation, permit in self.config["permits"].items():
            dev.require(permit["step"] == "build", "only the build step is supported")
            order, live = data["orders"][permit["request"]], data["live"][permit["request"]]

            def task(name, purpose, stage):
                return Task(*self.config["ids"], name, dev.target(order, live), purpose, self.suite(stage),
                            self.config["suites"][stage]["min_correct"])

            work, review = task(operation, "work", "implementation"), task(operation + "/review", "review", "review")
            worker, reviewer = permit["worker"], permit["reviewer"]
            proof = self.evidence(worker, "implementation")
            until = min(permit["deadline"], proof.expires_at) if proof else permit["deadline"]
            authors = self.authors(data, permit, work.target)
            seat = self.seats[worker]
            independent = authors is not None and dev.independent(
                reviewer, self.seats[reviewer]["family"], (*authors, (worker, seat["family"])))
            plan = ReviewPlan(review, (self.candidate(reviewer, review, until, independent),), {}, authors)
            result[operation] = ds.Permit(
                permit["request"], permit["run"], permit["step"], permit["question"], until,
                ((self.peer(worker), self.candidate(worker, work, until)),), evidence=(self.terms(operation, permit),),
                review_plan=plan)
        return result

    def reserve(self):
        self.setup()
        result = next(ds.serve(self.host, self.peer(self.config["lead"]), self.permits(), Event(), interval=1))
        return {k: result[k] for k in ("outcome", "assigned", "scheduled", "held", "reason") if k in result}

    def job(self, operation):
        self.control  # Every command on booked work starts here, sent() excepted.
        return self.host.status(operation)

    def order(self, job):
        """The order as booked, for the letter and the scope check. The run ID covers all of it."""
        data, key = dev.read(self.control), job["brief"]["request"]
        order = data["orders"][key]
        task = dev.validate(dev.isolate(data["board"])[0])[key]
        dev.require(dev.identity(task, order)["run"] == job["brief"]["scope"], "not the booked order")
        return order

    def letter(self, operation):
        job = self.job(operation)
        dev.require(self.part(job) == "letter", "the letter was already accepted")
        self.ready(job)
        brief, order, generation = job["brief"], self.order(job), job["generation"]

        def at(ms):
            return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        head = dict(operation=operation, generation=generation)
        result = dict(head, run="開始確認のrun", verdict="done", output="成果コミットの完全なSHA", summary="行ったこと",
                      checks=[dict(command="実行した検査", exit=0)], children=[], imported=[])
        return "\n".join((
            f"【依頼 {operation}（世代{generation}）】",
            f"- 対象版: {job['target']}",
            f"- 変更できる範囲: {', '.join(order['paths'])}（末尾が / のものは配下すべて）",
            f"- 問い: {brief['question']}",
            f"- 期限: 開始の返信は {at(job['expires'])} まで、作業全体は {at(brief['deadline'])} まで",
            f"- 残作業: {brief['remaining']}",
            f"- 元の指示: {brief['reference']}",
            f"- 作業場所: {order['root']}",
            "",
            "1. 始められるなら次のJSONだけを返信する。開始確認の run が届くまでファイルを変えない。",
            json.dumps(head),
            "2. 対象版の続きにコミットし、未コミットを残さず、次の形のJSONだけを返信する。",
            "   children には子作業の [担当, 系列] を全員書く（いなければ []）。",
            "   他の系譜の変更を持ち込んだら、受領時に元のコミットか担当を申告してください。",
            "   imported に [担当, 系列] を書く（なければ []）。担当が不明なら結果を返さず、元のコミットを進行役へ伝える。",
            json.dumps(result, ensure_ascii=False)))

    def log(self, db, operation, generation, kind, message=None, body=None):
        db.execute("INSERT INTO dispatch_log VALUES(?,?,?,?,?,?)",
                   (self.host.scope, operation, generation, kind, message, body))

    def sends(self, db, job, part):
        return [r[0] for r in db.execute("""SELECT kind FROM dispatch_log WHERE scope=? AND operation=?
            AND generation=? AND kind IN (?,?) ORDER BY rowid""", (
                self.host.scope, job["operation"], job["generation"], part + " sending", part + " sent"))]

    @staticmethod
    def part(job):
        """Two messages go to the worker: the letter, then the run that lets it change files."""
        dev.require(job["phase"] in ("offered", "started"), "nothing to send in phase " + job["phase"])
        return "letter" if job["phase"] == "offered" else "run"

    @staticmethod
    def confirmation(job):
        return f"【開始確認 {job['operation']}】run: {job['run']}"

    def sending(self, operation, undelivered=None, attempt=None):
        check = self.observe(self.job(operation), unsent=True)
        with transaction(self.host.path) as db:
            job = _load(db, self.host.scope, operation)
            part, why = self.part(job), self.blocked(db, job, check)
            dev.require(why is None, why)
            sends = self.sends(db, job, part)
            dev.require(part + " sent" not in sends, "already sent")
            # Naming the unknown attempt lets only one caller replace it.
            dev.require(not sends or (dev.text(undelivered) and attempt == len(sends)),
                        "unknown send result: record sent, or --undelivered with what was checked and "
                        f"--attempt {len(sends)}")
            self.log(db, operation, job["generation"], part + " sending", body=undelivered)
        text = {} if part == "letter" else dict(text=self.confirmation(job))
        return dict(text, send=self.seats[job["actor"]]["thread"], attempt=len(sends) + 1,
                    next=f"send the {part} once, then record sent")

    def sent(self, operation, message):
        dev.require(dev.text(message), "no message ID")
        self.control
        with transaction(self.host.path) as db:
            job = _load(db, self.host.scope, operation)
            part = self.part(job)
            old = db.execute("SELECT operation,generation,kind FROM dispatch_log WHERE scope=? AND message=?",
                             (self.host.scope, message)).fetchone()
            if old:
                dev.require(tuple(old) == (operation, job["generation"], part + " sent"), "message ID already used")
                return dict(recorded="existing")
            dev.require(self.sends(db, job, part)[-1:] == [part + " sending"], "no open send")
            self.log(db, operation, job["generation"], part + " sent", message)
        return dict(recorded=part + " sent")

    def reply(self, job, kind, path, sender, message):
        """Match sender, operation, generation and ID. Nothing is written before every other check."""
        value = dev.read(Path(path))
        dev.require(sender == self.seats[job["actor"]]["thread"], "not from the assigned worker")
        dev.require(value["operation"] == job["operation"], "reply for another operation")
        dev.require(type(value["generation"]) is int and value["generation"] == job["generation"],
                    "reply for another generation")
        dev.require(dev.text(message), "no message ID")
        body = json.dumps(value, ensure_ascii=False, sort_keys=True)
        part = "letter" if kind == "start" else "run"
        with transaction(self.host.path) as db:
            dev.require(self.sends(db, job, part)[-1:] == [part + " sent"], f"record the sent {part} first")
            self.seen(db, job, kind, message, body)
        return value, body

    def seen(self, db, job, kind, message, body):
        old = db.execute("SELECT operation,generation,kind,body FROM dispatch_log WHERE scope=? AND message=?",
                         (self.host.scope, message)).fetchone()
        if old:
            dev.require(tuple(old)[:3] == (job["operation"], job["generation"], kind), "message ID already used")
            dev.require(old["body"] == body, "same message ID with different content")
        return old is not None

    def keep(self, job, kind, message, body):
        with transaction(self.host.path) as db:
            if not self.seen(db, job, kind, message, body):
                self.log(db, job["operation"], job["generation"], kind, message, body)

    def start(self, operation, path, sender, message):
        job = self.job(operation)
        _, body = self.reply(job, "start", path, sender, message)
        self.ready(job)
        session = self.session(job["actor"])
        for notice in session.listen():
            if (notice["operation"], notice["kind"]) == (operation, "request"):
                session.ack(notice["seq"])
        out = session.start(operation, job["generation"], job["target"], job["brief"]["question"])
        self.keep(job, "start", message, body)  # Only an accepted reply uses up its message ID.
        return dict(out, next="sending, for the start confirmation")

    def result(self, operation, path, sender, message, model):
        job = self.job(operation)
        dev.require("run" in job, "not started")
        value, body = self.reply(job, "result", path, sender, message)
        evidence = "sha256:" + sha256(body.encode()).hexdigest()
        dev.require(job.get("submission", evidence) == evidence, "a submitted result cannot change")
        dev.require(value["run"] == job["run"], "result of another run")
        dev.require(value["verdict"] == "done" and dev.text(value["summary"]), "missing verdict or summary")
        checks, head = value["checks"], value["output"]
        dev.require(checks and all(dev.text(c["command"]) and type(c["exit"]) is int and c["exit"] == 0
                                   for c in checks), "checks did not pass")
        dev.require(model == self.seats[job["actor"]]["model"], "observed model differs from the seat")
        others = tuple(dict.fromkeys(pairs(value["children"]) + pairs(value["imported"])))
        if job["phase"] == "received":
            return dict(phase="received", decision=job["decision"])
        self.ready(job)
        order = self.order(job)
        dev.require(head != job["target"], "no new commit")
        outside, dirty = dev.inspect_worktree(order["root"], job["target"], head, order["paths"],
                                              require_ancestor=True)
        dev.require(not outside, "changes outside the permitted paths: " + repr(outside))
        dev.require(not dirty, "uncommitted changes remain")
        worker, lead = self.session(job["actor"]), self.session(self.config["lead"])
        generation, run = job["generation"], job["run"]
        request, output = job["brief"]["request"], dict(operation=operation, head=head)
        before = self.register(request, output)
        try:
            worker.report(operation, generation, run, "done", evidence)
        except BaseException:
            if self.job(operation)["phase"] == "started":
                self.register(request, before, expected=output)
            raise
        self.keep(job, "result", message, body)
        self.host.confirm(operation, generation, target=job["target"], run=run, evidence=evidence,
                          actuals={self.window(job["actor"]): 1}, decision="done",
                          observed=(job["actor"], job["family"]), contributors=others)
        return dict(phase="received", decision=lead.receive(operation, generation, run, evidence))

    def register(self, request, output, expected=None):
        """The only edit to the control file: the output which the ledger checks before the receipt."""
        with transaction(self.host.path):  # The ledger lock keeps two commands from losing an update.
            data = dev.read(self.control)
            live = data["live"][request]
            before = live.get("build_output")
            if before != output and expected in (None, before):
                live["build_output"] = output
                if output is None:
                    del live["build_output"]
                temp = self.control.with_name(self.control.name + ".tmp")
                temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
                os.replace(temp, self.control)
        return before

    def status(self):
        with transaction(self.host.path) as db:
            booked = [r[0] for r in db.execute("SELECT DISTINCT operation FROM gui_jobs WHERE scope=?",
                                               (self.host.scope,))]
        rows = [dict(operation=op, phase="unreserved", next="reserve")
                for op in self.config["permits"] if op not in booked]
        for operation in booked:
            job = self.job(operation)
            phase = job["phase"]
            if PHASES[phase][0] == "closed":
                continue
            with transaction(self.host.path) as db:
                sends = {part: self.sends(db, job, part) for part in ("letter", "run")}
            check = self.observe(job, unsent=phase == "started" and not sends["run"])
            with transaction(self.host.path) as db:
                why = self.blocked(db, job, check)
            row = dict(operation=operation, generation=job["generation"], phase=phase)

            def after(part, step):
                if part + " sent" in sends[part]:
                    return step
                if sends[part]:
                    return f"check the thread: sent, or sending --undelivered --attempt {len(sends[part])}"
                return "letter, then sending" if part == "letter" else "sending, for the start confirmation"

            if phase == "started":  # Repeating this text is harmless, a second run is not.
                row["text"] = self.confirmation(job)
            step = PHASES[phase][1]
            if phase in ("offered", "started"):
                step = after("letter" if phase == "offered" else "run", step)
            rows.append(dict(row, next=why or step))
        return rows


def pairs(rows):
    """[[actor, family], ...] as named people. Never guess a name out of another shape."""
    dev.require(isinstance(rows, list) and all(isinstance(r, list) and _identity(tuple(r)) for r in rows),
                "expected a list of [actor, family] pairs with known names")
    return tuple(map(tuple, rows))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", type=Path, help="hand-written configuration outside the worktree")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("reserve", "status", "letter", "sending", "sent", "start", "result"):
        sub = commands.add_parser(name)
        if name not in ("reserve", "status"):
            sub.add_argument("operation")
        if name == "sending":
            sub.add_argument("--undelivered", help="how non-delivery was confirmed")
            sub.add_argument("--attempt", type=int, help="the attempt that was not delivered")
        if name in ("start", "result"):
            sub.add_argument("--reply", dest="path", required=True, help="file holding the reply JSON")
            sub.add_argument("--sender", required=True)
        if name in ("sent", "start", "result"):
            sub.add_argument("--message", required=True)
        if name == "result":
            sub.add_argument("--model", required=True, help="model in the thread record")
    args = vars(parser.parse_args(argv))
    path, command = args.pop("host"), args.pop("command")
    try:
        out = getattr(Dispatch(path), command)(**args)
    except (*dev.INVALID, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(json.dumps(dict(refused=f"{type(exc).__name__}: {exc}"), ensure_ascii=False))
        return 1
    print(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
