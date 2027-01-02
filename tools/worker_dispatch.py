"""Hand one permitted or mandated build to a worker in another thread and return its result to the ledger.

Host only. Messages are sent by the supervisor with existing tools, never by this command.
The hand-written configuration and the records stay outside every worktree.
"""
import argparse
from contextlib import closing, contextmanager
from copy import deepcopy
from dataclasses import replace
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
from allowance import Ledger, Policy, Window, configure_in, count
from benchmarks import Evidence, Suite, Trial
from continuation import Route
from gui_mail import ref
from gui_relay import Peer, Session, Supervisor, _Unavailable, _current, _encode, _load, _windows
from placement import Candidate, Need, ReviewPlan, Task, _identity
from runtime import now_ms, transaction

# Every phase of gui_relay.py: what still limits it here, and the next step to show.
PHASES = dict(prepared=("offer", "not handled by this command"), offered=("offer", "start"),
              acknowledged=("offer", "start"), started=("work", "result"),
              submitted=("handed in", "result again"), confirmed=("handed in", "result again"),
              received=("closed", None), stopped=("closed", None), expired=("closed", None),
              transferred=("closed", None))
MANDATED = "mandate:"  # Prefix of the operations that development_supervisor.py makes from a mandate.
MANDATE = {"step", "features", "targets", "question", "expires", "max_operations", "worker", "reviewer",
           "contributors", "revoked"}


def _has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


class _Stopped(ValueError):
    """The supervisor has established that this result cannot count."""


class Dispatch:
    def __init__(self, path):
        path = Path(path).resolve(strict=True)
        self.path, self.config = path, dev.read(path)
        control = dev.check_location(path.parent / self.config["control"])
        ledger = (path.parent / self.config["ledger"]).resolve()
        dev.require(not ledger.is_symlink(), "private ledger file required")
        for private in (path, ledger):
            dev.require(dev.ROOT not in private.parents, "configuration and records must be outside the checkout")
            dev.check_roots(dev.read(control), private)
        ids = self.config["ids"]
        dev.require(isinstance(ids, list) and len(ids) == 3, "expected 3 scope ids")
        self._ids = tuple(ref(v) for v in ids)
        self._scope = _encode(self._ids)
        self.configured, self._ledger_path, self.seats = control, ledger, self.config["seats"]

    def _connect_ro(self):
        return sqlite3.connect(self._ledger_path.as_uri() + "?mode=ro", uri=True)

    def _inspect_ro(self, db=None) -> tuple[Path | None, bool]:
        if db is None:
            if not self._ledger_path.exists():
                return None, False
            with closing(self._connect_ro()) as db:
                return self._inspect_ro(db)
        bound = None
        if _has_table(db, "gui_development"):
            row = db.execute("SELECT control FROM gui_development WHERE scope=?", (self._scope,)).fetchone()
            bound = Path(row[0]) if row else None
        has_jobs = False
        if _has_table(db, "gui_jobs"):
            has_jobs = db.execute("SELECT 1 FROM gui_jobs WHERE scope=? LIMIT 1",
                                  (self._scope,)).fetchone() is not None
        return bound, has_jobs

    def _check_registration(self, configured):
        """Refuse a wrong registration before anything is written. setup() asks again under the write lock."""
        peers, jobs = {}, []
        if self._ledger_path.exists():
            with closing(self._connect_ro()) as db:
                db.row_factory = sqlite3.Row
                db.execute("BEGIN")  # One state for all reads: another first reserve may commit meanwhile.
                bound, has_jobs = self._inspect_ro(db)
                dev.require(bound is None or bound == configured, "changed control path")
                dev.require(bound is not None or not has_jobs, "development scope not enabled")
                if _has_table(db, "gui_peers"):
                    peers = {r["actor"]: dict(r) for r in db.execute(
                        "SELECT * FROM gui_peers WHERE scope=?", (self._scope,))}
                if has_jobs:
                    jobs = [json.loads(r[0]) for r in db.execute(
                        "SELECT data FROM gui_jobs WHERE scope=?", (self._scope,))]
        self._check_seat_conflicts(peers, jobs)

    def _check_control(self):
        configured = dev.check_location(Path(self.configured))
        dev.require(not self._ledger_path.is_symlink(), "private ledger file required")
        dev.check_roots(dev.read(configured), self._ledger_path)
        return configured

    def _validate_config(self, configured):
        dev.require(len(self._ids) == 3, "expected 3 scope ids")
        dev.require(isinstance(self.seats, dict) and self.config["lead"] in self.seats, "lead seat missing")
        runs = self.config["runs"]
        dev.require(runs is None or count(runs), "invalid allocation")
        Policy(cap=runs)
        window = self.config["window"]
        dev.require(isinstance(window, list) and len(window) == 2, "invalid window")
        now = now_ms()
        dev.require(count(window[1]) and window[1] > now, "unknown identity or lease")
        self.window(self.config["lead"]).key()
        for stage in self.config["suites"]:
            self.suite(stage)
        seen_routes = set()
        for actor, seat in self.seats.items():
            identity = _identity((ref(actor), ref(seat["family"])))
            dev.require(identity and identity[0] == actor, f"unknown family of {actor}")
            dev.require(count(seat["epoch"]) and seat["epoch"] > 0, f"invalid epoch of {actor}")
            dev.require(dev.text(seat["thread"]), f"missing thread of {actor}")
            self.window(actor).key()
            route_key = self.route(actor).key()
            dev.require(route_key not in seen_routes, f"duplicate route for {actor}")
            seen_routes.add(route_key)
            for stage in seat.get("proofs", {}):
                self.evidence(actor, stage)
        raw_data = dev.read(configured)
        dev.require(isinstance(raw_data, dict), "invalid control data")
        dev.require(isinstance(raw_data.get("live"), dict) and isinstance(raw_data.get("orders"), dict),
                    "invalid live or orders")
        dev.require("board" in raw_data and "free" in raw_data, "missing board or free")
        clean_board, _ = dev.isolate(raw_data["board"])
        dev.select(clean_board, raw_data["free"])
        if "proposals" in raw_data:
            dev.require(isinstance(raw_data["proposals"], dict), "invalid proposals")
        mandates = self.config.get("mandates", {})
        for operation, permit in (*self.config["permits"].items(), *mandates.items()):
            dev.require(permit["step"] == "build", "only the build step is supported")
            pairs(permit["contributors"])
            dev.require(permit["worker"] in self.seats and permit["reviewer"] in self.seats, "missing seat in permit")
            self.terms(operation, permit)
        dev.require(not any(op.startswith(MANDATED) for op in self.config["permits"]),
                    f"a permit cannot use the name of a mandate: {MANDATED}")
        for name, rule in mandates.items():
            ref(rule["question"])
            valid = ds._mandate_active(replace(self.mandate(name), revoked=False, is_revoked=None), 0)
            dev.require(type(rule["revoked"]) is bool and valid, f"invalid mandate {name}")
        self._build_permits(dict(raw_data, _jobs=[]))

    def _check_seat_conflicts(self, bound, jobs):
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
        return fresh

    def _open(self, *, allow_register=False) -> tuple[Supervisor, Path]:
        configured = self._check_control()
        if not allow_register:
            bound, _ = self._inspect_ro()
            dev.require(bound is not None, "development scope not enabled")
            dev.require(bound == configured, "changed control path")
        else:
            self._validate_config(configured)
            self._check_registration(configured)
        ledger = Ledger(self._ledger_path)
        host = Supervisor(ledger, *self._ids, verify=self.verify, clock=lambda: now_ms())
        if allow_register and host._control is None:
            try:
                host.use_development(configured)
            except (sqlite3.IntegrityError, ValueError):
                host = Supervisor(ledger, *self._ids, verify=self.verify, clock=lambda: now_ms())
                dev.require(host._control is not None, "development scope not enabled")
        dev.require(host.development_path() == configured, "changed control path")
        return host, configured

    @contextmanager
    def _tx(self, host=None, configured=None):
        if host is None or configured is None:
            host, configured = self._open(allow_register=False)
        with transaction(host.path) as db:
            bound = host._bound_path(db)
            dev.require(bound is not None, "development scope not enabled")
            dev.require(bound == configured, "changed control path")
            yield db, host, configured

    def terms(self, operation, permit):
        """Fingerprint of everything the booking relied on. A handoff keeps the one of the former operation."""
        seats = [{k: v for k, v in self.seats[permit[role]].items() if k != "epoch"} for role in ("worker", "reviewer")]
        fixed = json.dumps([operation, permit, seats, *(self.config[k] for k in ("suites", "window", "lead"))],
                           sort_keys=True)
        return "permit:" + sha256(fixed.encode()).hexdigest()

    def mandate(self, name):
        """One standing permission from the configuration, for one worker. Seats and suites are shared."""
        rule = self.config["mandates"][name]
        original_rule = deepcopy(rule)
        dev.require(set(rule) == MANDATE, f"mandate {name}: expected fields {sorted(MANDATE)}")
        for field in ("features", "targets"):
            dev.require(isinstance(rule[field], list), f"mandate {name}: {field} is not a list")
        worker = rule["worker"]
        proof = self.evidence(worker, "implementation")
        route = ds.RouteGrant(
            self.peer(worker), self.route(worker), proof, (Need(self.window(worker), 1),),
            min(rule["expires"], proof.expires_at) if proof else rule["expires"], self.suite("implementation"),
            self.config["suites"]["implementation"]["min_correct"])
        return ds.Mandate(name, frozenset(rule["features"]), frozenset(rule["targets"]), frozenset({rule["step"]}),
                          frozenset({worker}), (route,), rule["question"], rule["expires"], rule["max_operations"],
                          revoked=rule["revoked"],
                          is_revoked=lambda: self._mandate_changed(name, original_rule))

    def _mandate_changed(self, name, original_rule):
        """Check the persisted dispatch configuration, not the cached startup copy."""
        try:
            current = dev.read(self.path)
            same = json.dumps(current, sort_keys=True) == json.dumps(self.config, sort_keys=True)
        except Exception:
            return True
        mandates = current.get("mandates") if isinstance(current, dict) else None
        return not same or not isinstance(mandates, dict) or mandates.get(name) != original_rule

    def _permission(self, operation):
        """The only source of this operation's permission. A mandate and a permit never replace each other."""
        if operation.startswith(MANDATED):
            return self.config["mandates"][operation.split(":")[1]]
        return self.config["permits"][operation]

    def _operations(self, db=None):
        """Every booked or granted operation, which a mandate's limit counts."""
        if db is None:
            db = self._connect_ro()
            try:
                return self._operations(db)
            finally:
                db.close()
        found = {row[0] for row in db.execute("SELECT operation FROM gui_jobs WHERE scope=?", (self._scope,))}
        if _has_table(db, "gui_mandate_grants"):
            found.update(json.loads(row[0])["operation"] for row in db.execute(
                "SELECT grant_json FROM gui_mandate_grants WHERE scope=?", (self._scope,)))
        return found

    def _covered(self, job, db):
        """Read the file again at every check: it may have changed since this command started."""
        same = [json.dumps(value, sort_keys=True) for value in (dev.read(self.path), self.config)]
        dev.require(same[0] == same[1], "the configuration changed")
        mandate, brief = self.mandate(job["operation"].split(":")[1]), job["brief"]
        return ds.mandate_covers(self.configured, (mandate,), mandate, brief["request"], brief["scope"],
                                 job["process_step"], self._operations(db) | {job["operation"]}, now_ms())

    def _bound_ro_or_db(self, db=None):
        configured = self._check_control()
        if db is not None:
            if not _has_table(db, "gui_development"):
                bound = None
            else:
                row = db.execute("SELECT control FROM gui_development WHERE scope=?", (self._scope,)).fetchone()
                bound = Path(row[0]) if row else None
        else:
            bound, _ = self._inspect_ro()
        dev.require(bound is not None, "development scope not enabled")
        dev.require(bound == configured, "changed control path")
        return configured

    def problem(self, job, *, _db=None):
        """What the configuration alone decides. The supervisor asks again inside its own transactions."""
        limit = PHASES.get(job["phase"], ("unknown phase",))[0]
        try:
            self._bound_ro_or_db(_db)
        except ValueError as exc:
            return f"{exc}: restore it"
        if limit == "closed":  # The supervisor checks how it ends. Closing work needs no live permit.
            return None
        mandated = job["operation"].startswith(MANDATED)
        try:
            permit, seat = self._permission(job["operation"]), self.seats[job["actor"]]
            # A handoff or transfer appends its permit, so only the last one is in force.
            booked = [e for e in job["brief"]["evidence"] if e.startswith("permit:")][-1:]
            same = (job["actor"] == permit["worker"] and booked == [self.terms(job["operation"], permit)]
                    and (job["actor"], job["family"]) == _identity((job["actor"], seat["family"]))
                    and job["route"] == self.route(job["actor"]).key()
                    and (not mandated or self._covered(job, _db)))
        except dev.INVALID:
            same = False
        if not same:
            return (("mandate expired, withdrawn or changed" if mandated else "permit withdrawn or changed")
                    + ": restore it, or stop the work with the supervisor")
        # A result handed in on time may still be confirmed after an interruption. A mandate has just been checked.
        if limit == "handed in":
            return None
        if limit not in ("offer", "work"):
            return limit
        deadline = job.get("expires") if limit == "offer" else job["brief"].get("deadline")
        if type(deadline) is not int:
            return "cannot verify deadline: invalid booking time"
        if now_ms() >= deadline:
            return "expired: not handled by this command, close the work with the supervisor"
        return None

    def observe(self, job, *, unsent=False):
        """The supervisor's own judgement of the request, for blocked(). It reads Git, so never under the lock."""
        host, _ = self._open()
        operation, why = job["operation"], None
        offer = PHASES[job["phase"]][0] == "offer"
        try:
            if offer:  # Nothing was handed over yet, so check as if starting.
                prepare = host._process(operation, starting=True)

                def offered(db, job):
                    try:
                        prepare(db, job)
                    except ValueError as failure:
                        # Preparation failures are ambiguous. Use the booked request's state.
                        try:
                            data = dev.current(host, db, project_done=False)
                            problem = dev.request_problem(data, job, host.clock())
                            if problem is None:
                                grants = data["live"][job["brief"]["request"]]["grants"]
                                step = job["process_step"]
                                if step not in grants or grants[step]["operation"] != operation:
                                    problem = "dead", "grant removed or replaced"
                        except dev.INVALID as error:
                            raise ValueError(str(error)) from error
                        if problem and problem[0] == "dead":
                            raise _Stopped(problem[1]) from failure
                        raise

                return offered
            state, reason = dev.judge(host)[1].get(operation, ("usable", None))
            if state == "dead":
                def stopped(db, job):
                    raise _Stopped(reason)
                return stopped
            if state != "usable":
                why = reason
            elif unsent:
                return host._process(operation, starting=False)
        except (*dev.INVALID, subprocess.SubprocessError) as exc:
            why = str(exc)

        def check(db, job):
            dev.require(why is None, why)
            if job["phase"] in dev.ACTIVE and "started" in job:
                dev.require(job.get("purpose") == "work", "only work purpose is supported")
                # Git stays outside the transaction. Re-check persisted request state under the lock.
                try:
                    data = dev.current(host, db, project_done=False)
                    brief = job["brief"]
                    key, step = brief["request"], job.get("process_step")
                    live = data["live"][key]
                    expires = live["expires"]
                    snap = live["snapshot"]
                    current = live["enabled"] is True and snap["run"] == brief["scope"]
                except dev.INVALID as exc:
                    if str(exc).startswith("assignment "):
                        raise
                    raise ValueError("invalid live request") from exc
                dev.require(current and type(expires) is int, "changed live request")
                now = host.clock()
                dev.require(now < expires, "request expired")
                holds = snap.get("holds")
                dev.require(not isinstance(holds, dict) or step not in holds, "request held")
                state, reason = dev.verdict(data, job, now)
                if state == "dead":
                    raise _Stopped(reason)
                dev.require(state == "usable", reason)

        return check

    def _precheck(self, db, job):
        why = self.problem(job, _db=db)
        if why:
            return why
        if PHASES[job["phase"]][0] == "closed":
            return "already closed: " + job["phase"]
        if self.seats[job["actor"]].get("epoch") != job["epoch"]:
            return (f"connection changed: put epoch {job['epoch']} back, or reconnect the started work "
                    "with the supervisor first")
        try:
            for actor in (job["actor"], self.config["lead"]):
                _current(db, self._scope, self.peer(actor), now_ms())
        except dev.INVALID as exc:  # A missing seat must not hide the state of the other work.
            return f"{'missing seat' if isinstance(exc, KeyError) else exc}: {actor}"
        return None

    def blocked(self, db, job, check, *, preview=True):
        """Permit, connection of both ends and request, in one transaction with the record that follows."""
        why = self._precheck(db, job)
        if why:
            return why
        if job["phase"] == "acknowledged" or (preview and job["phase"] == "offered"):
            try:
                latest = _load(db, self._scope, job["operation"], job["generation"])
            except ValueError:
                return "cannot verify assignment: ask the supervisor to restore it or reconcile the generation"
            if latest.get("phase") in ("submitted", "confirmed", "received"):
                return "already submitted: run status again"
            if latest.get("phase") == "started":
                return "already started: run status again"
        try:
            check(db, deepcopy(job))
        except ValueError as exc:
            reason = str(exc).removeprefix("reconcile development assignment: ")
            reason = reason.removeprefix("changed development assignment: ")
            # A request-local hold from verdict() can wrap the same ledger fault.
            reason = reason.removeprefix("restore the request: ")
            if reason.startswith("assignment ") and " generation " in reason:
                return f"held: ask the supervisor to reconcile the named assignment ({reason})"
            if isinstance(exc, _Stopped):
                return f"request changed or stopped: restore it, or stop the work with the supervisor ({exc})"
            return f"held: ask the supervisor to verify whether the request changed or stopped ({exc})"
        return None

    def ready(self, job):
        with self._tx() as (db, _, _):
            why = self._precheck(db, job)
        dev.require(why is None, why)
        check = self.observe(job)
        with self._tx() as (db, _, _):
            why = self.blocked(db, job, check, preview=False)
        dev.require(why is None, why)

    def verify(self, job):
        return self.problem(job) is None

    def peer(self, actor):
        return Peer(actor, self.seats[actor]["epoch"])

    def session(self, host, actor):
        return Session(host, self.peer(actor))

    def window(self, actor):
        return Window(*self._ids[:2], actor, "dispatch-runs", "local-cap", *self.config["window"], "runs")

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
        """Register control path, policies and seats in one atomic transaction."""
        configured = self._check_control()
        self._validate_config(configured)
        self._check_registration(configured)
        ledger = Ledger(self._ledger_path)
        host = Supervisor(ledger, *self._ids, verify=self.verify, clock=lambda: now_ms())
        with transaction(host.path) as db:
            bound_in_tx = host._bound_path(db)
            if bound_in_tx is None:
                has_jobs_in_tx = db.execute("SELECT 1 FROM gui_jobs WHERE scope=? LIMIT 1",
                                            (host.scope,)).fetchone() is not None
                dev.require(not has_jobs_in_tx, "development scope not enabled")
                host.use_development_in(db, configured)
            else:
                dev.require(bound_in_tx == configured, "changed control path")
            tx_peers = {r["actor"]: dict(r) for r in db.execute("SELECT * FROM gui_peers WHERE scope=?", (host.scope,))}
            tx_jobs = [json.loads(r[0]) for r in db.execute("SELECT data FROM gui_jobs WHERE scope=?", (host.scope,))]
            fresh = self._check_seat_conflicts(tx_peers, tx_jobs)
            policy = Policy(cap=self.config["runs"])
            for actor, seat in self.seats.items():
                if actor in fresh:
                    configure_in(db, self.window(actor), policy)
                    host.bind_in(db, self.peer(actor), self.route(actor), seat["family"], self.config["window"][1])
        host._control = configured
        dev.require(host.development_path() == configured, "changed control path")
        return host

    def _review(self, data, permit, name, target, until):
        """Who can review this build. A booking needs one reviewer who is independent of every author."""
        worker, reviewer, rule = permit["worker"], permit["reviewer"], self.config["suites"]["review"]
        review = Task(*self._ids, name + "/review", target, "review", self.suite("review"), rule["min_correct"])
        authors = self.authors(data, permit, target)
        independent = authors is not None and dev.independent(
            reviewer, self.seats[reviewer]["family"], (*authors, (worker, self.seats[worker]["family"])))
        return ReviewPlan(review, (self.candidate(reviewer, review, until, independent),), {}, authors)

    def _build_permits(self, data):
        result = {}
        for operation, permit in self.config["permits"].items():
            dev.require(permit["step"] == "build", "only the build step is supported")
            order, live = data["orders"][permit["request"]], data["live"][permit["request"]]
            work = Task(*self._ids, operation, dev.target(order, live), "work", self.suite("implementation"),
                        self.config["suites"]["implementation"]["min_correct"])
            worker = permit["worker"]
            proof = self.evidence(worker, "implementation")
            until = min(permit["deadline"], proof.expires_at) if proof else permit["deadline"]
            result[operation] = ds.Permit(
                permit["request"], permit["run"], permit["step"], permit["question"], until,
                ((self.peer(worker), self.candidate(worker, work, until)),), evidence=(self.terms(operation, permit),),
                review_plan=self._review(data, permit, operation, work.target, until))
        return result

    def _permits(self, host):
        return self._build_permits(dev.snapshot(host))

    def reserve(self):
        host = self.setup()

        def complete(permit):
            """Fix the terms and find a reviewer for a mandated build, as _build_permits does by hand."""
            candidate = permit.routes[0][1]
            operation, until = candidate.task.operation, min(permit.deadline, candidate.approved_until)
            rule = dict(self._permission(operation), request=permit.request)
            return replace(permit, deadline=until, evidence=(self.terms(operation, self._permission(operation)),),
                           review_plan=self._review(dev.snapshot(host), rule, operation, candidate.task.target, until))

        mandates = tuple(self.mandate(name) for name in self.config.get("mandates", {}))
        result = next(ds.serve(host, self.peer(self.config["lead"]), self._permits(host), Event(), interval=1,
                               mandates=mandates, complete=complete))
        return {k: result[k] for k in ("outcome", "assigned", "scheduled", "held", "reason") if k in result}

    def job(self, operation):
        host, _ = self._open()
        return host.status(operation)

    def order(self, job):
        """The order as booked, for the letter and the scope check. The run ID covers all of it."""
        _, configured = self._open()
        data, key = dev.read(configured), job["brief"]["request"]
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
        db.execute("""CREATE TABLE IF NOT EXISTS dispatch_log(
            scope TEXT, operation TEXT, generation INTEGER, kind TEXT, message TEXT, body TEXT,
            UNIQUE(scope,message))""")
        db.execute("INSERT INTO dispatch_log VALUES(?,?,?,?,?,?)",
                   (self._scope, operation, generation, kind, message, body))

    def sends(self, db, job, part):
        if not _has_table(db, "dispatch_log"):
            return []
        return [r[0] for r in db.execute("""SELECT kind FROM dispatch_log WHERE scope=? AND operation=?
            AND generation=? AND kind IN (?,?) ORDER BY rowid""", (
                self._scope, job["operation"], job["generation"], part + " sending", part + " sent"))]

    @staticmethod
    def part(job):
        """Two messages go to the worker: the letter, then the run that lets it change files."""
        dev.require(job["phase"] in ("offered", "started"), "nothing to send in phase " + job["phase"])
        return "letter" if job["phase"] == "offered" else "run"

    @staticmethod
    def confirmation(job):
        return f"【開始確認 {job['operation']}】run: {job['run']}"

    def ticket(self, job, part, attempt):
        """Correlate a transport callback with its original send across restarts."""
        key = self._scope, job["operation"], job["generation"], part, attempt
        return sha256(_encode(key).encode()).hexdigest()

    def sending(self, operation, undelivered=None, attempt=None, ticket=None):
        with self._tx() as (db, _, _):
            job = _load(db, self._scope, operation)
            part = self.part(job)
            why = self._precheck(db, job)
            dev.require(why is None, why)
        generation = job["generation"]
        check = self.observe(job, unsent=True)
        with self._tx() as (db, _, _):
            job = _load(db, self._scope, operation)
            dev.require(job["generation"] == generation and self.part(job) == part, "send target changed")
            why = self.blocked(db, job, check, preview=False)
            dev.require(why is None, why)
            sends = self.sends(db, job, part)
            dev.require(part + " sent" not in sends, "already sent")
            # Naming the unknown attempt lets only one caller replace it.
            dev.require(not sends or (dev.text(undelivered) and attempt == len(sends)),
                        "unknown send result: record sent, or --undelivered with what was checked and "
                        f"--attempt {len(sends)}")
            if sends:
                dev.require(ticket == self.ticket(job, part, len(sends)), "stale send ticket")
            else:
                dev.require(undelivered is None and attempt is None and ticket is None, "no send to retry")
            self.log(db, operation, job["generation"], part + " sending", body=undelivered)
        text = {} if part == "letter" else dict(text=self.confirmation(job))
        return dict(text, send=self.seats[job["actor"]]["thread"], attempt=len(sends) + 1,
                    ticket=self.ticket(job, part, len(sends) + 1),
                    next=f"send the {part} once, then record sent with --ticket")

    def sent(self, operation, message, ticket=None):
        dev.require(dev.text(message), "no message ID")
        with self._tx() as (db, _, _):
            job = _load(db, self._scope, operation)
            part = self.part(job)
            old = (db.execute("SELECT operation,generation,kind FROM dispatch_log WHERE scope=? AND message=?",
                              (self._scope, message)).fetchone()
                   if _has_table(db, "dispatch_log") else None)
            sends = self.sends(db, job, part)
            if old:
                dev.require(tuple(old) == (operation, job["generation"], part + " sent"), "message ID already used")
            else:
                dev.require(sends[-1:] == [part + " sending"], "no open send")
            # A completed send adds a final sent row, not another attempt.
            attempt = sends.count(part + " sending")
            dev.require(ticket == self.ticket(job, part, attempt), "stale send ticket")
            if old:
                return dict(recorded="existing")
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
        with self._tx() as (db, _, _):
            dev.require(self.sends(db, job, part)[-1:] == [part + " sent"], f"record the sent {part} first")
            self.seen(db, job, kind, message, body)
        return value, body

    def seen(self, db, job, kind, message, body):
        if not _has_table(db, "dispatch_log"):
            return False
        old = db.execute("SELECT operation,generation,kind,body FROM dispatch_log WHERE scope=? AND message=?",
                         (self._scope, message)).fetchone()
        if old:
            dev.require(tuple(old)[:3] == (job["operation"], job["generation"], kind), "message ID already used")
            dev.require(old["body"] == body, "same message ID with different content")
        return old is not None

    def keep(self, job, kind, message, body):
        with self._tx() as (db, _, _):
            if not self.seen(db, job, kind, message, body):
                self.log(db, job["operation"], job["generation"], kind, message, body)

    def start(self, operation, path, sender, message):
        host, _ = self._open()
        job = host.status(operation)
        _, body = self.reply(job, "start", path, sender, message)
        session = self.session(host, job["actor"])
        args = operation, job["generation"], job["target"], job["brief"]["question"]
        with session.start_attempt(*args):
            self.ready(job)
            if not session.start_ready(*args):
                with self._tx() as (db, _, _):
                    rooms = _windows(db, job["booking"], now_ms())
                dev.require(not any(room["blocked"] for room in rooms), "not ready")
                raise ValueError("expired or not ready")
            for notice in session.listen():
                if (notice["operation"], notice["kind"]) == (operation, "request"):
                    session.ack(notice["seq"])
        out = session.start(*args)
        self.keep(job, "start", message, body)  # Only an accepted reply uses up its message ID.
        return dict(out, next="sending, for the start confirmation")

    def result(self, operation, path, sender, message, model):
        host, _ = self._open()
        job = host.status(operation)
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
        worker, lead = self.session(host, job["actor"]), self.session(host, self.config["lead"])
        generation, run = job["generation"], job["run"]
        request, output = job["brief"]["request"], dict(operation=operation, head=head)
        _, raw_before, written = self.register(request, output)
        try:
            worker.report(operation, generation, run, "done", evidence)
        except BaseException:
            if self.job(operation)["phase"] == "started":
                self.register(request, None, expected=written, restore_bytes=raw_before)
            raise
        self.keep(job, "result", message, body)
        host.confirm(operation, generation, target=job["target"], run=run, evidence=evidence,
                     actuals={self.window(job["actor"]): 1}, decision="done",
                     observed=(job["actor"], job["family"]), contributors=others)
        return dict(phase="received", decision=lead.receive(operation, generation, run, evidence))

    def register(self, request, output, expected=None, *, restore_bytes=None):
        """The only edit to the control file: the output which the ledger checks before the receipt."""
        with self._tx() as (_, _, configured):
            raw_before = configured.read_bytes()
            if restore_bytes is not None:
                if expected is None or raw_before == expected:
                    temp = configured.with_name(configured.name + ".tmp")
                    temp.write_bytes(restore_bytes)
                    os.replace(temp, configured)
                return None, raw_before, restore_bytes
            data = json.loads(raw_before.decode("utf-8"))
            live = data["live"][request]
            before = live.get("build_output")
            written = raw_before
            if before != output and expected in (None, before):
                live["build_output"] = output
                if output is None:
                    del live["build_output"]
                written = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
                temp = configured.with_name(configured.name + ".tmp")
                temp.write_bytes(written)
                os.replace(temp, configured)
        return before, raw_before, written

    def _received(self, operation):
        """The ledger's state while this build is the current one of its request. Needs no live permission."""
        host, configured = self._open()
        with self._tx(host, configured) as (db, _, _):
            job, data = _load(db, self._scope, operation), dev.current(host, db)
            data["board"] = dev.read(configured)["board"]  # As written, so that wrong rows keep their reason.
        dev.require(job["phase"] == "received" and job.get("process_step") == "build",
                    f"no received build: {job['phase']}")
        key = job["brief"]["request"]
        live = data["live"][key]
        dev.require(not live.get("invalid_reason"), f"restore the request: {live.get('invalid_reason')}")
        dev.require(live["snapshot"]["run"] == job["brief"]["scope"], "the build of a former run")
        dev.require(data["_accepted_builds"].get(key) == (operation, job["generation"])
                    and live.get("accepted_head") == job["output_head"], "this build was returned or replaced")
        return job, data

    def state(self, operation):
        """Input for pr_flow.py receive. The accepted build exists only in the ledger, not in the control file."""
        _, data = self._received(operation)
        return {key: data[key] for key in ("board", "orders", "live", "free")}

    def link(self, operation, repository, number, recipient, links=None):
        """Bind the received build to its PR, keeping the other links."""
        job, _ = self._received(operation)
        dev.require(number > 0 and dev.text(repository) and dev.text(recipient), "missing PR or recipient")
        known, key = dev.read(Path(links)) if links else {}, job["brief"]["request"]
        dev.require(isinstance(known, dict), "invalid links")
        entry = dict(repo=repository, number=number, head=job["output_head"], run=job["brief"]["scope"],
                     recipient=recipient)
        dev.require(known.setdefault(key, entry) == entry, f"{key} already has another link or a decision")
        return known

    def _status_check(self, host, configured, job, check, preview_start):
        class NotReady(Exception):
            """Roll back the whole preview, including any boundary observation."""

        try:
            with self._tx(host, configured) as (db, _, _):
                why = self.blocked(db, job, check)
                if not why and preview_start:
                    previous = db.execute("SELECT observed FROM gui_start_checks WHERE scope=? AND booking=?",
                                          (host.scope, job["booking"])).fetchone()
                    if type(job.get("issued")) is not int or (previous and type(previous[0]) is not int):
                        return "cannot verify start: invalid booking time"
                    session = self.session(host, job["actor"])
                    if not session._start_ready(db, job, host.clock()):
                        raise NotReady
                return why
        except NotReady:
            return "not ready: check allowance and booking deadlines with the supervisor"

    def status(self):
        self._check_control()
        bound, has_jobs = self._inspect_ro()
        if bound is None and not has_jobs:
            return [dict(operation=op, phase="unreserved", next="reserve") for op in self.config["permits"]]
        host, configured = self._open(allow_register=False)
        with self._tx(host, configured) as (db, host, _):
            booked = [r[0] for r in db.execute("SELECT DISTINCT operation FROM gui_jobs WHERE scope=?", (host.scope,))]
        rows = [dict(operation=op, phase="unreserved", next="reserve")
                for op in self.config["permits"] if op not in booked]
        for operation in booked:
            try:
                job = host.status(operation)
            except _Unavailable:
                rows.append(dict(operation=operation, phase="unreadable",
                                 next="cannot verify assignment: ask the supervisor to reconcile the saved assignment"))
                continue
            phase = job["phase"]
            if PHASES[phase][0] == "closed":
                continue
            with self._tx(host, configured) as (db, _, _):
                sends = {part: self.sends(db, job, part) for part in ("letter", "run")}
                pre_why = self._precheck(db, job)
            if pre_why:
                why = pre_why
            else:
                try:
                    check = self.observe(job, unsent=phase == "started" and not sends["run"])
                    preview = phase == "acknowledged" or (phase == "offered" and "letter sent" in sends["letter"])
                    why = self._status_check(host, configured, job, check, preview)
                except sqlite3.OperationalError as exc:
                    if not str(exc).startswith("Could not decode to UTF-8"):
                        raise
                    why = "cannot verify development state: ask the supervisor to reconcile the ledger"
            row = dict(operation=operation, generation=job["generation"], phase=phase)

            def after(part, step):
                if part + " sent" in sends[part]:
                    return step
                if sends[part]:
                    row["ticket"] = self.ticket(job, part, len(sends[part]))
                    return f"check the thread: sent, or sending --undelivered --attempt {len(sends[part])}, both with --ticket"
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
    for name in ("reserve", "status", "letter", "sending", "sent", "start", "result", "state", "link"):
        sub = commands.add_parser(name)
        if name not in ("reserve", "status"):
            sub.add_argument("operation")
        if name in ("sending", "sent"):
            sub.add_argument("--ticket", help="ticket returned by sending, required for sent and retries")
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
        if name == "link":
            sub.add_argument("--repository", required=True)
            sub.add_argument("--number", type=int, required=True)
            sub.add_argument("--recipient", required=True)
            sub.add_argument("--links", help="existing links to add this one to")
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
