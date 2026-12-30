"""Hand one permitted build to a worker in another thread and return the start and result to the ledger.

Host only. Messages are sent by the supervisor with existing tools, never by this command.
The hand-written configuration and the records stay outside every worktree.
"""
import argparse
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
from gui_relay import Peer, Session, Supervisor
from placement import Candidate, Need, ReviewPlan, Task
from runtime import now_ms, transaction


class Dispatch:
    def __init__(self, path):
        path = Path(path).resolve(strict=True)
        self.config = json.loads(path.read_bytes())
        control = dev.check_location(path.parent / self.config["control"])
        ledger = (path.parent / self.config["ledger"]).resolve()
        for private in (path, ledger):
            dev.require(dev.ROOT not in private.parents, "configuration and records must be outside the checkout")
            dev.check_roots(dev.read(control), private)
        self.control, self.seats = control, self.config["seats"]
        self.host = Supervisor(Ledger(ledger), *self.config["ids"], verify=self.verify)
        with transaction(ledger) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS dispatch_log(
                scope TEXT, operation TEXT, generation INTEGER, kind TEXT, message TEXT, body TEXT,
                UNIQUE(scope,message))""")

    def verify(self, job):
        """The permit written now must still name this assignment. Removing it revokes."""
        permit, brief = self.config["permits"].get(job["operation"]), job["brief"]
        return permit is not None and (job["actor"], brief["request"], brief["scope"], brief["question"]) == tuple(
            permit[k] for k in ("worker", "request", "run", "question"))

    def peer(self, actor):
        return Peer(actor, self.seats[actor]["epoch"])

    def session(self, actor):
        return Session(self.host, self.peer(actor))

    def window(self, actor):
        return Window(*self.config["ids"][:2], actor, "dispatch-runs", "local-cap", *self.config["window"], "runs")

    def route(self, actor):
        seat = self.seats[actor]
        return Route(seat["provider"], seat["model"], "t3-thread", "t3-reply/" + actor, "v1")

    def candidate(self, actor, task, until):
        proof = self.seats[actor]["proof"]
        return Candidate(task, self.route(actor), Evidence(
            task.suite, self.route(actor).key(), self.seats[actor]["model"], proof["judged_at"], proof["expires_at"],
            True, (Trial("handoff", True, proof["elapsed_ms"], proof["usage"]),)),
            (Need(self.window(actor), 1),), until, independent=True)

    def setup(self):
        """Every step can be repeated after an interruption."""
        with transaction(self.host.path) as db:
            bound = dict(db.execute("SELECT actor,epoch FROM gui_peers WHERE scope=?", (self.host.scope,)).fetchall())
        for actor, seat in self.seats.items():
            if bound.get(actor, 0) < seat["epoch"]:
                self.host.ledger.configure(self.window(actor), Policy(cap=self.config["runs"]))
                self.host.bind(self.peer(actor), self.route(actor), seat["family"], self.config["window"][1])
        try:
            dev.require(self.host.development_path() == self.control, "changed control path")
        except ValueError as exc:
            if str(exc) != "development scope not enabled":
                raise
            self.host.use_development(self.control)

    def permits(self):
        data = dev.snapshot(self.host)
        result = {}
        for operation, permit in self.config["permits"].items():
            dev.require(permit["step"] == "build", "only the build step is supported")
            order, live = data["orders"][permit["request"]], data["live"][permit["request"]]

            def task(name, purpose, stage):
                suite = Suite(stage, "dispatch-1", "own-thread", "host-attested", ("handoff",), ("handoff",), "runs")
                return Task(*self.config["ids"], name, dev.target(order, live), purpose, suite, 1)

            work, review = task(operation, "work", "implementation"), task(operation + "/review", "review", "review")
            worker, reviewer, until = permit["worker"], permit["reviewer"], permit["deadline"]
            plan = ReviewPlan(review, (self.candidate(reviewer, review, until),), {}, ())
            result[operation] = ds.Permit(
                permit["request"], permit["run"], permit["step"], permit["question"], until,
                ((self.peer(worker), self.candidate(worker, work, until)),), review_plan=plan)
        return result

    def reserve(self):
        self.setup()
        result = next(ds.serve(self.host, self.peer(self.config["lead"]), self.permits(), Event(), interval=1))
        return {k: result[k] for k in ("outcome", "assigned", "scheduled", "held", "reason") if k in result}

    def job(self, operation):
        return self.host.status(operation)

    def order(self, job):
        return dev.read(self.control)["orders"][job["brief"]["request"]]

    def letter(self, operation):
        job = self.job(operation)
        brief, order, generation = job["brief"], self.order(job), job["generation"]

        def at(ms):
            return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

        head = dict(operation=operation, generation=generation)
        result = dict(head, run="開始確認のrun", verdict="done", output="成果コミットの完全なSHA", summary="行ったこと",
                      checks=[dict(command="実行した検査", exit=0)], children=[])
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
            json.dumps(result, ensure_ascii=False)))

    def log(self, db, operation, generation, kind, message=None, body=None):
        db.execute("INSERT INTO dispatch_log VALUES(?,?,?,?,?,?)",
                   (self.host.scope, operation, generation, kind, message, body))

    def sends(self, db, operation, generation):
        return [r[0] for r in db.execute("""SELECT kind FROM dispatch_log WHERE scope=? AND operation=?
            AND generation=? AND kind IN ('sending','sent') ORDER BY rowid""",
                                         (self.host.scope, operation, generation))]

    def sending(self, operation, undelivered=None):
        job = self.job(operation)
        with transaction(self.host.path) as db:
            dev.require(job["phase"] == "offered", "nothing to send in phase " + job["phase"])
            dev.require(self.verify(job) and now_ms() < job["expires"], "permit withdrawn or expired")
            sends = self.sends(db, operation, job["generation"])
            dev.require("sent" not in sends, "already sent")
            dev.require(not sends or dev.text(undelivered),
                        "unknown send result: record sent, or --undelivered with what was checked")
            self.log(db, operation, job["generation"], "sending", body=undelivered)
        return dict(send=self.seats[job["actor"]]["thread"], next="send the letter once, then record sent")

    def sent(self, operation, message):
        job = self.job(operation)
        key = operation, job["generation"], "sent"
        with transaction(self.host.path) as db:
            old = db.execute("SELECT operation,generation,kind FROM dispatch_log WHERE scope=? AND message=?",
                             (self.host.scope, message)).fetchone()
            if old:
                dev.require(tuple(old) == key, "message ID already used")
                return dict(recorded="existing")
            dev.require(dev.text(message) and self.sends(db, *key[:2])[-1:] == ["sending"], "no open send")
            self.log(db, *key, message)
        return dict(recorded="sent")

    def reply(self, job, kind, path, sender, message):
        """Match sender, operation, generation and ID before anything changes. Keep the accepted body."""
        value = json.loads(Path(path).read_bytes())
        dev.require(sender == self.seats[job["actor"]]["thread"], "not from the assigned worker")
        dev.require(value["operation"] == job["operation"], "reply for another operation")
        dev.require(value["generation"] == job["generation"], "reply for another generation")
        body = json.dumps(value, ensure_ascii=False, sort_keys=True)
        key = job["operation"], job["generation"], kind
        with transaction(self.host.path) as db:
            dev.require(dev.text(message) and self.sends(db, *key[:2]), "no message ID or nothing was sent")
            old = db.execute("SELECT operation,generation,kind,body FROM dispatch_log WHERE scope=? AND message=?",
                             (self.host.scope, message)).fetchone()
            if old:
                dev.require(tuple(old)[:3] == key, "message ID already used")
                dev.require(old["body"] == body, "same message ID with different content")
            else:
                self.log(db, *key, message, body)
        return value, body

    def start(self, operation, path, sender, message):
        job = self.job(operation)
        self.reply(job, "start", path, sender, message)
        session = self.session(job["actor"])
        for notice in session.listen():
            if (notice["operation"], notice["kind"]) == (operation, "request"):
                session.ack(notice["seq"])
        out = session.start(operation, job["generation"], job["target"], job["brief"]["question"])
        return dict(out, send=f"【開始確認 {operation}】run: {out['run']}")

    def result(self, operation, path, sender, message, model):
        job = self.job(operation)
        dev.require("run" in job, "not started")
        value, body = self.reply(job, "result", path, sender, message)
        evidence = "sha256:" + sha256(body.encode()).hexdigest()
        dev.require(job.get("submission", evidence) == evidence, "a submitted result cannot change")
        dev.require(value["run"] == job["run"], "result of another run")
        dev.require(value["verdict"] == "done" and dev.text(value["summary"]), "missing verdict or summary")
        checks, head = value["checks"], value["output"]
        dev.require(checks and all(dev.text(c["command"]) and c["exit"] == 0 for c in checks), "checks did not pass")
        dev.require(model == self.seats[job["actor"]]["model"], "observed model differs from the seat")
        children = tuple(map(tuple, value["children"]))
        if job["phase"] == "received":
            return dict(phase="received", decision=job["decision"])
        order = self.order(job)
        dev.require(head != job["target"], "no new commit")
        outside, dirty = dev.inspect_worktree(order["root"], job["target"], head, order["paths"],
                                              require_ancestor=True)
        dev.require(not outside, "changes outside the permitted paths: " + repr(outside))
        dev.require(not dirty, "uncommitted changes remain")
        self.register(job["brief"]["request"], operation, head)
        worker, lead = self.session(job["actor"]), self.session(self.config["lead"])
        generation, run = job["generation"], job["run"]
        worker.report(operation, generation, run, "done", evidence)
        self.host.confirm(operation, generation, target=job["target"], run=run, evidence=evidence,
                          actuals={self.window(job["actor"]): 1}, decision="done",
                          observed=(job["actor"], job["family"]), contributors=children)
        return dict(phase="received", decision=lead.receive(operation, generation, run, evidence))

    def register(self, request, operation, head):
        """The only edit to the control file: the output which the ledger checks before the receipt."""
        data = dev.read(self.control)
        output = dict(operation=operation, head=head)
        if data["live"][request].get("build_output") != output:
            data["live"][request]["build_output"] = output
            temp = self.control.with_name(self.control.name + ".tmp")
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
            os.replace(temp, self.control)

    def status(self):
        with transaction(self.host.path) as db:
            booked = [r[0] for r in db.execute("SELECT DISTINCT operation FROM gui_jobs WHERE scope=?",
                                               (self.host.scope,))]
        rows = [dict(operation=op, phase="unreserved", next="reserve")
                for op in self.config["permits"] if op not in booked]
        for operation in booked:
            job = self.job(operation)
            phase = job["phase"]
            if phase == "received":
                continue
            with transaction(self.host.path) as db:
                sends = self.sends(db, operation, job["generation"])
            step = dict(acknowledged="start", started="result", submitted="result again", confirmed="result again",
                        offered="start" if "sent" in sends else "check the thread: sent, or sending --undelivered"
                        if sends else "letter, then sending").get(phase, "not handled by this command")
            if not self.verify(job):
                step = "permit withdrawn or changed: restore it, or stop the work with the supervisor"
            elif phase in ("offered", "acknowledged") and now_ms() >= job["expires"]:
                step = "expired: confirm that no work was done, not handled by this command"
            rows.append(dict(operation=operation, generation=job["generation"], phase=phase, next=step))
        return rows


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
