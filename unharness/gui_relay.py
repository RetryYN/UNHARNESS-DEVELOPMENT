"""Trusted local supervisor for GUI work. A peer can read, acknowledge and submit only its own work."""
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from functools import partial
import json
import re
from pathlib import Path
import sqlite3
import threading
import uuid

from allowance import Window, _row, count, inspect, settle_in
from gui_mail import acknowledge, install, pending, post, ref, retire_resume, wait
from placement import Task, _identity, place_in
from runtime import now_ms, transaction


@dataclass(frozen=True)
class Peer:
    actor: str
    epoch: int  # persisted connection generation, not a provider conversation ID


@dataclass(frozen=True)
class Brief:
    request: str
    reference: str  # trusted location of task and acceptance criteria
    remaining: str  # unfinished subset only
    scope: str      # authority / allowed edits snapshot
    question: str
    deadline: int
    evidence: tuple[str, ...] = ()
    previous: str | None = None  # previous logical operation, e.g. returned for revision


@dataclass(frozen=True)
class Renewal:
    """Host checks a fresh grant against the exact saved work and the new request."""
    source: str
    task: Task
    brief: Brief
    generation: int
    stop_proof: str
    last_expiry: tuple[str, int, str] | None


@dataclass(frozen=True)
class Transfer:
    generation: int
    reason: str
    unused_proof: str  # confirmed by supervisor, not an assertion from the stopped agent
    remaining: str
    evidence: tuple[str, ...] = ()


@dataclass(frozen=True)
class Auxiliary:
    """Explicit host permission for one previously bound auxiliary route. No CLI launcher."""
    actor: str
    operation: str
    target: str
    authority: str
    reason: str
    approval: str
    expires: int


@dataclass(frozen=True)
class ReceiptDelegation:
    """Host-attested designation of a recipient for one confirmed result."""
    scope: tuple[str, str, str]
    request: str
    source: str
    operation: str
    generation: int
    target: str
    run: str
    evidence: str
    recipient: Peer
    authority: str
    approval: str
    expires: int

    @classmethod
    def from_record(cls, record):
        return cls(**dict(record, scope=tuple(record["scope"]), recipient=Peer(**record["recipient"])))


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _expect(ok, message):
    if not ok:
        raise ValueError(message)


class _Unavailable(ValueError):
    """An individual old or unverified assignment, never a dead session or a decoder error."""


_UNSTARTED = ("prepared", "offered", "acknowledged")
_RUNNING = ("started", "submitted", "confirmed")


def _expiry_verdict(data, job, verdict, clock):
    # Git checks run before the transaction. The request can expire while waiting.
    if data and verdict[0] == "usable":
        live = data["live"][job["brief"]["request"]]
        if clock() >= live["expires"]:
            return "dead", "request expired"
    return verdict


def _open(job, now):
    return job["issued"] <= now < job["expires"]


def _current(db, scope, peer, at):
    row = db.execute("SELECT * FROM gui_peers WHERE scope=? AND actor=?", (scope, peer.actor)).fetchone()
    _expect(row and type(peer.epoch) is int and peer.epoch == row["epoch"] and at < row["expires"],
            "inactive connection")
    return row


def _portions(db, booking):
    return db.execute("SELECT * FROM portions WHERE op=?", (booking,)).fetchall()


def _live_expires_value(host, req, expected_run):
    """Read only live[req]['expires'] and snapshot['run'] without validating board/orders."""
    if not host._control:
        return None
    try:
        raw = json.loads(Path(host._control).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        live = raw.get("live")
        if not isinstance(live, dict):
            return None
        entry = live.get(req)
        if not isinstance(entry, dict):
            return None
        snapshot = entry.get("snapshot")
        if not isinstance(snapshot, dict) or snapshot.get("run") != expected_run:
            return None
        exp = entry.get("expires")
        return exp if count(exp) else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _live_expired(host, job, at):
    """Return (request, expires) if live[req]['expires'] <= at for the job's run, else None."""
    req = job["brief"]["request"]
    exp = _live_expires_value(host, req, job["brief"]["scope"])
    return (req, exp) if exp is not None and at >= exp else None


def _is_expired_sealed(db, scope, job):
    return db.execute(
        "SELECT 1 FROM gui_job_seals WHERE scope=? AND operation=? AND generation=? "
        "AND kind='start' AND subject='expires'",
        (scope, job["operation"], job["generation"])).fetchone() is not None


def _upsert_seal(db, scope, job, kind, subject, val):
    db.execute("""INSERT INTO gui_job_seals VALUES(?,?,?,?,?,?)
        ON CONFLICT(scope,operation,generation,kind,subject)
        DO UPDATE SET min_next=max(min_next, excluded.min_next)""",
               (scope, job["operation"], job["generation"], kind, subject, val))


def seal_job_in(db, host, job, at, *, check_budget=False, check_live=False, check_peers=()):
    """Persist expiry seals for an unstarted assignment. Never raises on broken control data."""
    if not job or job.get("phase") not in _UNSTARTED or "run" in job:
        return
    scope = host.scope
    if at >= job["expires"] or at >= job["brief"]["deadline"]:
        _upsert_seal(db, scope, job, "start", "expires", 0)
    worker = db.execute("SELECT epoch, expires FROM gui_peers WHERE scope=? AND actor=?",
                        (scope, job["actor"])).fetchone()
    if worker and worker["epoch"] == job["epoch"] and at >= worker["expires"]:
        _upsert_seal(db, scope, job, "start", "worker", 0)
    if check_live:
        live_hit = _live_expired(host, job, at)
        if live_hit is not None:
            _upsert_seal(db, scope, job, "live", live_hit[0], live_hit[1])
    if check_budget:
        for p in _portions(db, job["booking"]):
            w = Window(*json.loads(p["k"]))
            if at >= w.end:
                _upsert_seal(db, scope, job, "start", "window", 0)
            try:
                policy, reading = _row(db, p["k"])
            except ValueError:
                continue
            if policy.protect and reading is not None and at >= reading.fresh_until:
                _upsert_seal(db, scope, job, "reading", p["k"], reading.fresh_until)
    for actor in check_peers:
        row = db.execute("SELECT epoch, expires FROM gui_peers WHERE scope=? AND actor=?",
                         (scope, actor)).fetchone()
        if row and at >= row["expires"]:
            _upsert_seal(db, scope, job, "peer", actor, row["expires"])


def job_seal_error(db, host, job, at, *, check_budget=False, check_live=False, check_peers=(), op=None):
    """Return a refusal reason if an unstarted assignment is blocked by gui_job_seals, else None."""
    if not job or job.get("phase") not in _UNSTARTED or "run" in job:
        return None
    rows = db.execute(
        "SELECT kind, subject, min_next FROM gui_job_seals WHERE scope=? AND operation=? AND generation=?",
        (host.scope, job["operation"], job["generation"])).fetchall()
    start_subjects = {s for k, s, _ in rows if k == "start"}
    if "expires" in start_subjects:
        if op == "ack":
            return "expired request"
        if op == "start":
            return "not ready"
        return "expired"
    if "worker" in start_subjects:
        return "inactive connection"
    if check_budget and "window" in start_subjects:
        return "not ready" if op == "start" else "expired"
    for kind, subject, val in rows:
        if kind == "reading" and check_budget:
            try:
                policy, cur_r = _row(db, subject)
            except ValueError:
                return "not ready: stale balance reading (update allowance observation)"
            if not policy.protect:
                continue
            if cur_r is None or cur_r.fresh_until <= val:
                return "not ready: stale balance reading (update allowance observation)"
        elif kind == "live" and check_live:
            cur_exp = _live_expires_value(host, subject, job["brief"]["scope"])
            if cur_exp is None or cur_exp <= val:
                return "request expired: update live expires"
        elif kind == "peer" and subject in check_peers:
            row = db.execute("SELECT epoch, expires FROM gui_peers WHERE scope=? AND actor=?",
                             (host.scope, subject)).fetchone()
            if not row or row["expires"] <= val or at >= row["expires"]:
                return f"inactive connection: {subject}"
    return None


@contextmanager
def _sealed_tx(host, *, seal_fn):
    """Commit seals even when the body raises a non-SQLite exception inside SAVEPOINT gui_op."""
    deferred = None
    with transaction(host.path) as db, host._freeze_clock() as at:
        seal_fn(db, at)
        db.execute("SAVEPOINT gui_op")
        try:
            yield db, at
        except BaseException as exc:
            if isinstance(exc, sqlite3.Error) or not db.in_transaction:
                raise
            db.execute("ROLLBACK TO SAVEPOINT gui_op")
            db.execute("RELEASE SAVEPOINT gui_op")
            deferred = exc
        else:
            db.execute("RELEASE SAVEPOINT gui_op")
    if deferred is not None:
        raise deferred


def _windows(db, booking, at):
    rooms = []
    for r in _portions(db, booking):
        w = Window(*json.loads(r["k"]))
        balance = inspect(db, w, at, r["purpose"])
        rooms.append(dict(unit=w.unit, pool=w.pool, kind=w.kind, until=w.end,
                          reserved=r["estimate"], actual=r["actual"], available=balance.available,
                          blocked=balance.blocked or r["settled"] is not None or
                          (balance.binding_limit is not None and balance.binding_limit < 0)))
    return rooms


def _load(db, scope, operation, generation=None, *, optional=False):
    row = db.execute("""SELECT data,generation FROM gui_jobs WHERE scope=? AND operation=?
        ORDER BY generation DESC LIMIT 1""", (scope, ref(operation))).fetchone()
    if optional and not row:
        return None
    _expect(row, "unknown operation")
    job = json.loads(row[0])
    if not (isinstance(job, dict) and job.get("operation") == operation and type(job.get("generation")) is int
            and job["generation"] == row[1] > 0):
        raise _Unavailable("inconsistent assignment")
    if generation is not None and (type(generation) is not int or job["generation"] != generation):
        raise _Unavailable("superseded assignment")
    return job


def _save(db, scope, job):
    db.execute("""INSERT INTO gui_jobs VALUES (?,?,?,?,?)
        ON CONFLICT(scope,operation,generation) DO UPDATE SET data=excluded.data""",
               (scope, job["operation"], job["generation"], job["booking"], _encode(job)))


def _subject(target, purpose, stage, authority, remaining):
    return _encode([target, purpose, stage, authority, ref(remaining)])


def _released(job):
    """Stopped because its result could not count. Only partial work leaves a remainder, a check does not."""
    return job["phase"] == "stopped" and (job["purpose"] == "review" or "withdrawn" in job)


def _handoff_reference(db, scope, parent, remainder):
    """Follow only stopped work. Older supervisors allowed a different reference on each handoff."""
    seen = set()
    while True:
        _expect(not _released(parent), "released operation has no remainder")
        brief, stop = parent["brief"], parent["stop"]
        _expect(remainder == (stop["checkpoint"], parent["purpose"], parent["stage"],
                              brief["scope"], stop["remaining"]), "expected only the preserved remainder")
        previous = brief.get("previous")
        fixed = json.loads(parent["fixed"])[1]
        _expect(all(brief.get(k) == fixed.get(k) for k in ("previous", "request", "reference")),
                "changed handoff request")
        if previous is None:
            return brief["reference"]
        seen.add(parent["operation"])
        _expect(previous not in seen, "cyclic handoff")
        older = _load(db, scope, previous)
        _expect(older["brief"]["request"] == brief["request"], "changed handoff request")
        if older["phase"] == "received":
            _expect(not older.get("successor") and "stop" not in older, "stale successor")
            return brief["reference"]
        _expect(older["phase"] == "stopped" and older.get("successor") == parent["operation"],
                "stale successor")
        remainder = (parent["target"], parent["purpose"], parent["stage"], brief["scope"], brief["remaining"])
        parent = older


def _resume(job, now):
    if job["phase"] != "stopped" or job.get("successor") or _released(job):
        return None
    return "handoff" if now < job["brief"]["deadline"] else "renewal-required"


def _announce(db, scope, job, now):
    """A new opportunity gets its own sequence, independent of the earlier ACK or signal."""
    retire_resume(db, scope, job["operation"], job["generation"])
    post(db, scope, job["operation"], job["generation"], job["actor"], job["source"],
         _resume(job, now), job["stop"]["evidence"])


def _contributors(pairs):
    _expect(isinstance(pairs, tuple) and pairs and all(_identity(p) for p in pairs), "invalid contributors")
    return sorted({_identity(p) for p in pairs})


def _recorded_authors(db, scope, request, target):
    """Find the least set of started work related to this review.

    Start with the review request and work on or producing the reviewed target.
    For each member include every job in its request and every producer of its
    input, until stable. An output identical to the input produces no new
    version. Sharing an input alone does not connect two jobs.
    The ledger cannot separate unrelated edits inside one request: use an
    independent reviewer for it, and separate requests for independent work.
    """
    requests, producers = {}, {}
    pending = []
    for raw, in db.execute("SELECT data FROM gui_jobs WHERE scope=?", (scope,)):
        job = json.loads(raw)
        if job["purpose"] != "work" or ("started" not in job and "run" not in job):
            continue  # An unused booking, including a transfer, did not produce work.
        stop = job.get("stop") or {}
        for output in (stop.get("checkpoint"), job.get("output_head")):
            if output and output != job["target"]:
                producers.setdefault(output, []).append(job)
        requests.setdefault(job["brief"]["request"], []).append(job)
        if job["target"] == target:
            pending.append(job)

    # Pop each group once, even when several paths merge or cycle.
    pending.extend(requests.pop(request, ()))
    pending.extend(producers.pop(target, ()))
    authors = set()
    while pending:
        job = pending.pop()
        pending.extend(requests.pop(job["brief"]["request"], ()))
        pending.extend(producers.pop(job["target"], ()))
        # Before confirmation, and in legacy receipts without a child declaration,
        # the absence of a name does not mean that there were no other contributors.
        if job["phase"] == "stopped":
            # Withdrawing a decision does not undo work declared before the stop.
            stopped = (job.get("stop") or {}).get("contributors")
            if not isinstance(job.get("withdrawn", {}), dict): return None
            confirmed = "decision" in (job.get("withdrawn") or {})
            declared = job.get("declared", None if confirmed else [])
            if not isinstance(stopped, list) or not isinstance(declared, list):
                return None
            children = stopped + declared
        elif job["phase"] in ("confirmed", "received"):
            children = job.get("declared")
        else:
            return None
        if not isinstance(children, list) or not isinstance(job.get("writers"), list):
            return None
        for pair in ([job.get("actor"), job.get("family")], *job["writers"], *children):
            identity = isinstance(pair, list) and _identity(tuple(pair))
            if not identity:
                return None
            authors.add(identity)
    return authors


def _check_reviewer(db, host, job):
    if job["purpose"] == "review" and not host._control:
        authors = _recorded_authors(db, host.scope, job["brief"]["request"], job["target"])
        _expect(authors is not None, "unconfirmed-authors")
        _expect(all(a != job["actor"] and f != job["family"] for a, f in authors), "reviewer not independent")


class _Frozen:
    """A clock read while time is frozen. Assigning it back restores the real clock."""
    def __init__(self, at, source):
        self.at, self.source = at, source

    def __call__(self):
        return self.at


_FROZEN = threading.local()  # Values per supervisor, kept outside so that a supervisor can still be copied.


class Supervisor:
    """Local single authority. Only the bound Session methods belong in an agent adapter."""
    def __init__(self, ledger, tenant, contract, project, *, verify, clock=now_ms, verify_renewal=None,
                 verify_receipt_delegation=None):
        self.ledger, self.path, self.clock = ledger, ledger.path, clock
        self._verify = verify  # Host observes the target, write scope, authority and question again.
        self._verify_renewal = verify_renewal  # Trusted receipt lookup, never a peer assertion.
        self._verify_receipt_delegation = verify_receipt_delegation
        self.ids = tuple(map(ref, (tenant, contract, project)))
        self.scope = _encode(self.ids)
        with transaction(self.path) as db:
            install(db)
            db.execute("""CREATE TABLE IF NOT EXISTS gui_peers(
                scope TEXT, actor TEXT, epoch INTEGER, family TEXT, route TEXT, expires INTEGER, channel TEXT,
                PRIMARY KEY(scope,actor), UNIQUE(scope,route))""")
            db.execute("""CREATE TABLE IF NOT EXISTS gui_jobs(
                scope TEXT, operation TEXT, generation INTEGER, booking TEXT UNIQUE, data TEXT,
                PRIMARY KEY(scope,operation,generation))""")
            db.execute("""CREATE TABLE IF NOT EXISTS gui_job_seals(
                scope TEXT NOT NULL, operation TEXT NOT NULL, generation INTEGER NOT NULL,
                kind TEXT NOT NULL, subject TEXT NOT NULL, min_next INTEGER NOT NULL,
                PRIMARY KEY(scope,operation,generation,kind,subject))""")
            # An older receiver can open this ledger but cannot record receipt under the old source.
            db.execute("""CREATE TRIGGER IF NOT EXISTS gui_delegation_receipt
                BEFORE UPDATE OF data ON gui_jobs
                WHEN json_type(OLD.data,'$.receipt_delegations') IS NOT NULL
                    AND json_extract(OLD.data,'$.phase') <> 'received'
                    AND json_extract(NEW.data,'$.phase') = 'received'
                    AND json_type(NEW.data,'$.receipt') IS NULL
                BEGIN SELECT RAISE(ABORT,'delegated receipt requires an updated supervisor'); END""")
            db.execute("""CREATE TABLE IF NOT EXISTS gui_failures(
                scope TEXT, subject TEXT, attempt TEXT, cause TEXT,
                PRIMARY KEY(scope,subject,attempt))""")
            db.execute("""CREATE TABLE IF NOT EXISTS gui_subjects(
                scope TEXT, subject TEXT, operation TEXT, PRIMARY KEY(scope,subject))""")
            db.execute("""CREATE TABLE IF NOT EXISTS gui_renewals(
                scope TEXT, approval TEXT, operation TEXT, PRIMARY KEY(scope,approval))""")

            db.execute("""CREATE TABLE IF NOT EXISTS gui_development(
                scope TEXT PRIMARY KEY, control TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS gui_origins(
                scope TEXT, sha TEXT, evidence TEXT, writers TEXT,
                PRIMARY KEY(scope,sha,evidence))""")
            self._control = self._bound_path(db)

    def __getattribute__(self, name):
        if name == "clock":
            frozen = getattr(_FROZEN, "values", {})
            if id(self) in frozen:
                return _Frozen(frozen[id(self)], object.__getattribute__(self, "clock"))
        return object.__getattribute__(self, name)

    def __setattr__(self, name, value):
        object.__setattr__(self, name, value.source if name == "clock" and isinstance(value, _Frozen) else value)

    @contextmanager
    def _freeze_clock(self, fixed=None):
        at = object.__getattribute__(self, "clock")() if fixed is None else fixed
        before = getattr(_FROZEN, "values", {})
        _FROZEN.values = before | {id(self): at}
        try:
            yield at
        finally:
            _FROZEN.values = before

    def declare_origin(self, sha, evidence, contributors):
        """Host only. Add evidence without replacing earlier declarations."""
        _expect(self._control and isinstance(sha, str) and re.fullmatch("[a-f0-9]{40}", sha),
                "expected full commit ID")
        writers = _encode(_contributors(contributors))
        with transaction(self.path) as db:
            key = (self.scope, sha, ref(evidence))
            db.execute("INSERT OR IGNORE INTO gui_origins VALUES(?,?,?,?)", (*key, writers))
            prior, = db.execute("SELECT writers FROM gui_origins WHERE scope=? AND sha=? AND evidence=?",
                                key).fetchone()
            _expect(prior == writers, "conflicting origin")

    def _bound_path(self, db):
        row = db.execute("SELECT control FROM gui_development WHERE scope=?", (self.scope,)).fetchone()
        return Path(row[0]) if row else None

    def use_development_in(self, db, path):
        """Activate a fresh development scope inside an existing transaction without touching self._control."""
        from development import check_location
        path = check_location(Path(path))
        _expect(not db.execute("SELECT 1 FROM gui_jobs WHERE scope=?", (self.scope,)).fetchone(),
                "use a fresh development scope")
        db.execute("INSERT INTO gui_development VALUES(?,?)", (self.scope, str(path)))
        return path

    def use_development(self, path):
        """Supervisor only. Activate on a fresh scope, never at the request of a GUI peer."""
        from development import check_location
        path = check_location(Path(path))
        with transaction(self.path) as db:
            path = self.use_development_in(db, path)
        self._control = path

    def development_path(self):
        _expect(self._control is not None, "development scope not enabled")
        return self._control

    def _process(self, operation, *, starting, offers=None, source=None):
        # No Git subprocesses under the shared SQLite write lock.
        with self._freeze_clock() as prep_now:
            check = None
            reason = "reconcile development assignment"
            if self._control:
                from development import INVALID, prepare
                try:
                    check = prepare(self, operation, prep_now, starting=starting, offers=offers, source=source)
                except INVALID as exc:
                    # Keep the reason for this operation. Receipt lookup and stops remain accessible.
                    reason = f"{reason}: {exc}"

        def verify(db, job):
            _expect(self._bound_path(db) == self._control, "reopen changed supervisor scope")
            if self._control:
                _expect(check is not None, reason)
                try:
                    check(db, job, self.clock)
                except INVALID as exc:
                    raise ValueError(f"changed development assignment: {exc}") from exc

        verify.prep_now = prep_now
        return verify

    def verify(self, job):
        try:
            return self._verify(job) is True
        except OSError:
            return False  # One unavailable evidence store cannot hide other projects or jobs.

    def _checked_bind(self, peer, route, family, expires, channel):
        identity = _identity((ref(peer.actor), ref(family)))
        _expect(channel in ("gui", "cli") and identity and identity[0] == peer.actor
                and count(peer.epoch) and peer.epoch and
                count(expires) and expires > self.clock(), "unknown identity or lease")
        return identity[1], route.key()

    def _bind_row(self, db, peer, checked_family, route_key, expires, channel):
        old = db.execute("SELECT epoch FROM gui_peers WHERE scope=? AND actor=?",
                         (self.scope, peer.actor)).fetchone()
        _expect(not old or old[0] < peer.epoch, "stale connection")
        db.execute("""INSERT INTO gui_peers VALUES(?,?,?,?,?,?,?) ON CONFLICT(scope,actor)
            DO UPDATE SET epoch=excluded.epoch, family=excluded.family,
            route=excluded.route, expires=excluded.expires, channel=excluded.channel""",
                   (self.scope, peer.actor, peer.epoch, checked_family, route_key, expires, channel))

    def bind_in(self, db, peer, route, family, expires, *, channel="gui"):
        """Bind a verified peer inside an existing transaction."""
        checked_family, route_key = self._checked_bind(peer, route, family, expires, channel)
        self._bind_row(db, peer, checked_family, route_key, expires, channel)
        return Session(self, peer)

    def bind(self, peer, route, family, expires, *, channel="gui"):
        """Trusted adapter already verified actual model family, actor, permissions and scope."""
        checked_family, route_key = self._checked_bind(peer, route, family, expires, channel)
        with transaction(self.path) as db:
            # A waiting successor must not displace a live peer after its own lease ends.
            _expect(expires > self.clock(), "unknown identity or lease")
            self._bind_row(db, peer, checked_family, route_key, expires, channel)
        return Session(self, peer)

    def revoke(self, peer):
        with transaction(self.path) as db:
            db.execute("UPDATE gui_peers SET expires=0 WHERE scope=? AND actor=? AND epoch=?",
                       (self.scope, peer.actor, peer.epoch))

    def reconnect(self, peer, operation, generation, run, *, evidence):
        """Host confirms the same live or finished run after a session ended. Never start it here."""
        _expect(type(generation) is int, "missing generation")
        with transaction(self.path) as db:
            connection = _current(db, self.scope, peer, self.clock())
            job = _load(db, self.scope, operation, generation)
            _expect(job["actor"] == peer.actor and job["family"] == connection["family"]
                    and job["channel"] == connection["channel"] and job["route"] == connection["route"]
                    and job.get("run") == ref(run)
                    and job["phase"] in ("started", "submitted", "confirmed")
                    and self.verify(job), "unverified execution")
            if job["epoch"] != peer.epoch:
                job.setdefault("resumed", []).append([job["epoch"], peer.epoch, ref(evidence)])
                job["epoch"] = peer.epoch
                _save(db, self.scope, job)
            return job["phase"]

    def status(self, operation):
        with transaction(self.path) as db:
            job = _load(db, self.scope, operation)
            return dict(job, windows=_windows(db, job["booking"], self.clock()))

    def holds(self):
        """Host diagnostics only. Leave unverified work out of mail without losing its reason."""
        data, states = None, {}
        if self._control:
            from development import INVALID, judge
            try:
                data, states = judge(self)
            except INVALID:
                pass  # The other reasons do not need the control file.
        with transaction(self.path) as db:
            result = []
            for (op,) in db.execute("SELECT DISTINCT operation FROM gui_jobs WHERE scope=? ORDER BY operation",
                                    (self.scope,)):
                job = _load(db, self.scope, op)
                if job["phase"] in ("received", "expired") or job.get("successor") or _released(job):
                    continue
                state, why = "usable", ""
                if op in states and job["phase"] in _RUNNING:
                    state, why = _expiry_verdict(data, job, states[op], self.clock)
                if not self.verify(job):
                    reason = "unverified"
                elif state != "usable":
                    reason = f"{state}: {why}"
                elif job["phase"] == "stopped":
                    reason = _resume(job, self.clock())
                elif job["phase"] in _UNSTARTED and (
                        self.clock() >= job["expires"] or _is_expired_sealed(db, self.scope, job)):
                    reason = "expired-unsettled"
                elif job["phase"] in (*_UNSTARTED, "started") and not db.execute(
                        "SELECT 1 FROM gui_peers WHERE scope=? AND actor=? AND epoch=? AND expires>?",
                        (self.scope, job["actor"], job["epoch"], self.clock())).fetchone():
                    reason = "disconnected"
                else:
                    continue
                result.append(dict(operation=op, generation=job["generation"], reason=reason))
            return result

    def expire(self, operation, generation, *, unused_proof):
        """Host only. A deadline hides a request but is not evidence of zero external use."""
        _expect(type(generation) is int, "missing generation")
        ref(unused_proof)
        with transaction(self.path) as db:
            job = _load(db, self.scope, operation, generation)
            at = self.clock()
            if job["phase"] == "expired":
                _expect(job["unused_proof"] == unused_proof, "conflicting expiry")
                return "expired"
            _expect(job["phase"] in _UNSTARTED and (at >= job["expires"] or _is_expired_sealed(db, self.scope, job))
                    and "run" not in job,
                    "not an expired unstarted assignment")
            parts = _portions(db, job["booking"])
            _expect(parts and all(p["settled"] is None for p in parts), "unknown usage")
            job.update(phase="expired", expired=at, unused_proof=unused_proof)
            _expect(self.verify(job), "unconfirmed expiry")
            settle_in(db, job["booking"], {Window(*json.loads(p["k"])): 0 for p in parts}, at)
            _save(db, self.scope, job)
            # Keep a stopped parent's saved remainder and authors on a lost, unstarted handoff.
            previous = job["brief"].get("previous")
            if previous:
                parent = _load(db, self.scope, previous)
                if parent.get("successor") == operation:
                    del parent["successor"]
                    parent.setdefault("expired_successors", []).append([operation, generation, unused_proof])
                    parent["handoff_evidence"] = list(dict.fromkeys(
                        (*parent.get("handoff_evidence", []), *job["brief"]["evidence"], unused_proof)))
                    _save(db, self.scope, parent)
                    stop = parent["stop"]
                    key = _subject(stop["checkpoint"], parent["purpose"], parent["stage"],
                                   parent["brief"]["scope"], stop["remaining"])
                    _expect(db.execute("""UPDATE gui_subjects SET operation=?
                        WHERE scope=? AND subject=? AND operation=?""",
                        (previous, self.scope, key, operation)).rowcount, "missing checkpoint")
                    _announce(db, self.scope, parent, at)
            db.execute("DELETE FROM gui_subjects WHERE scope=? AND operation=?", (self.scope, operation))
            return "expired"

    def record_stop(self, operation, generation, *, target, run, observed, reason, evidence,
                    checkpoint, remaining, contributors, actuals, terminated, children_terminated, edits_saved):
        """Seal a partial run. Only a trusted host can attest termination, child work and final usage."""
        _expect(type(generation) is int and terminated is True and children_terminated is True
                and edits_saved is True and reason in ("limit", "stopped", "revoked"),
                "unconfirmed stop")
        _expect(isinstance(contributors, tuple) and all(_identity(p) for p in contributors),
                "unknown contributors")
        stop = dict(reason=reason, evidence=ref(evidence), checkpoint=ref(checkpoint),
                    remaining=ref(remaining), contributors=sorted({_identity(p) for p in contributors}))
        data, edits, states = None, {}, {}
        if self._control:
            from development import INVALID, current, judge, revision, stopped_commits
            edits = stopped_commits(self, operation, generation)
            try:
                data, states = judge(self)
            except INVALID as exc:
                states = {operation: ("held", str(exc))}
        with transaction(self.path) as db:
            job = _load(db, self.scope, operation, generation)
            open_run = job["purpose"] == "work" and job["phase"] == "started"
            state, why = states.get(operation, ("held", "changed assignment, retry"))
            state, why = _expiry_verdict(data, job, (state, why), self.clock)
            if job.get("process_step") == "test" and state == "dead":
                open_run = False  # A check is repeated as a whole.
            closed = self._control and not open_run and job["phase"] in _RUNNING
            if closed:
                # A result that can no longer count must not keep its worker. Keep the reason.
                _expect(state == "dead", f"unrelated stop, {state}: {why}")
                _expect(revision(current(self, db)) == revision(data), "changed assignment, retry the stop")
                open_run = checkpoint == target
            _expect((open_run or job["phase"] == "stopped")
                    and job["target"] == target and job.get("run") == ref(run)
                    and observed == (job["actor"], job["family"])
                    and remaining != job["brief"]["remaining"], "unrelated stop or repeated work")
            if job["phase"] == "stopped":
                _expect(_encode(job["stop"]) == _encode(stop), "conflicting stop")
                settle_in(db, job["booking"], actuals, self.clock())
                return "stopped"
            if "submission" in job or closed and job["purpose"] == "work":
                # Keep what was reported, but never show it as a valid decision again.
                job["withdrawn"] = {k: job.pop(k) for k in ("report", "decision") if k in job}
            job.update(phase="stopped", stop=stop, stopped=self.clock(), **edits)
            _expect(self.verify(job), "unverified checkpoint")
            settle_in(db, job["booking"], actuals, job["stopped"])
            _save(db, self.scope, job)
            if _released(job):
                db.execute("DELETE FROM gui_subjects WHERE scope=? AND operation=?", (self.scope, operation))
                return "stopped"
            # Hold the unstarted remainder across a crash or a wait for a free reviewer.
            subject = _subject(checkpoint, job["purpose"], job["stage"], job["brief"]["scope"], remaining)
            _expect(db.execute("INSERT OR IGNORE INTO gui_subjects VALUES(?,?,?)",
                               (self.scope, subject, operation)).rowcount, "remainder already assigned")
            _announce(db, self.scope, job, job["stopped"])
            return "stopped"

    def reconcile(self, operation, generation, *, target, run, evidence, complete, merged):
        """Correlate a verified external receipt with this project's ledger, including after merge."""
        if complete is not True or type(merged) is not bool or type(generation) is not int:
            return "unknown"
        with transaction(self.path) as db:
            row = db.execute("""SELECT data FROM gui_jobs WHERE scope=? AND operation=?
                AND generation=?""", (self.scope, ref(operation), generation)).fetchone()
            if not row:
                return "orphan-receipt"
            job = json.loads(row[0])
            if (job["target"], job.get("run"), job.get("submission")) != (target, ref(run), ref(evidence)):
                return "mismatch"
            if job["purpose"] == "review" and merged and job.get("decision") != "pass":
                return "merged-without-pass"
            return job["phase"]

    def _receipt_authority(self, db, job, grant):
        _expect((grant.scope, grant.request, grant.source, grant.operation, grant.generation,
                 grant.target, grant.run, grant.evidence) ==
                (self.ids, job["brief"]["request"], job["source"], job["operation"], job["generation"],
                 job["target"], job["run"], job["submission"])
                and grant.recipient.actor not in (job["source"], job["actor"]), "unrelated receipt delegation")
        ref(grant.authority)
        ref(grant.approval)
        try:
            verified = self._verify_receipt_delegation and self._verify_receipt_delegation(grant)
        except OSError:
            verified = False
        _expect(verified is True, "unverified receipt delegation")
        at = self.clock()
        _expect(count(grant.expires) and at < grant.expires, "expired receipt delegation")
        peer = _current(db, self.scope, grant.recipient, at)
        _expect(peer["channel"] == "gui", "expected GUI recipient")
        return at

    def delegate_receipt(self, grant: ReceiptDelegation):
        """Host only. Verify an explicit final recipient for this single, still-unreceived result."""
        _expect(type(grant.generation) is int, "missing generation")
        with transaction(self.path) as db:
            job = _load(db, self.scope, grant.operation, grant.generation)
            _expect(job["phase"] == "confirmed" and self.verify(job), "unconfirmed result")
            at = self._receipt_authority(db, job, grant)
            history = job.setdefault("receipt_delegations", [])
            if history:
                last = history[-1]
                prior = ReceiptDelegation.from_record(last["grant"])
                if grant == prior and "revoked" not in last and last["granted"] <= at:
                    return "delegated"
                _expect(prior.recipient.actor == grant.recipient.actor and
                        (prior.recipient.epoch != grant.recipient.epoch or
                         "revoked" in last or prior.expires <= at)
                        and all(entry["grant"]["approval"] != grant.approval for entry in history),
                        "conflicting receipt delegation")
            history.append(dict(grant=asdict(grant), granted=at))
            _save(db, self.scope, job)
            return "delegated"

    def revoke_receipt(self, grant: ReceiptDelegation):
        """Host only. Withdraw the exact current grant without restoring the former receiver."""
        _expect(type(grant.generation) is int, "missing generation")
        with transaction(self.path) as db:
            job = _load(db, self.scope, grant.operation, grant.generation)
            history = job.get("receipt_delegations")
            _expect(history and grant == ReceiptDelegation.from_record(history[-1]["grant"]),
                    "unrelated receipt delegation")
            if "revoked" not in history[-1]:
                history[-1]["revoked"] = self.clock()
                _save(db, self.scope, job)
            return "revoked"

    def schedule(self, source, brief, task, candidates, *, review_plan=None, contributors=None,
                 switch=None, required_by_route=None, defer=False, auxiliary=None, renewal=None,
                 development_offers=None):
        """Offer only host-approved routes. A handoff retires an unstarted booking atomically."""
        _expect(self.ids == (task.tenant, task.contract, task.project), "wrong project")
        _expect(task.purpose in ("work", "review") and (task.purpose == "review") == (task.suite.stage == "review")
                and count(brief.deadline)
                and type(defer) is bool, "wrong task")
        for value in (task.target, task.operation, brief.request, brief.reference, brief.remaining,
                      brief.scope, brief.question, *brief.evidence):
            ref(value)
        if self._control and auxiliary and development_offers is None:
            candidates = tuple(candidates)
            development_offers = {task.operation: dict(candidates=candidates, auxiliary=auxiliary,
                                                        switch=switch, contributors=contributors)}
        process = self._process(task.operation, starting=True, offers=development_offers, source=source.actor)
        fixed = _encode([source.actor, asdict(brief), asdict(task)])
        with transaction(self.path) as db:
            at = self.clock()
            _expect(_current(db, self.scope, source, at)["channel"] == "gui", "expected GUI sender")
            job = _load(db, self.scope, task.operation, optional=True)
            if job:
                _expect(job["fixed"] == fixed, "changed request")
                _expect(renewal is None or renewal == job.get("renewal"), "changed renewal")
                if switch is None:
                    return {"state": "existing", "generation": job["generation"], "phase": job["phase"]}
            _expect(at < brief.deadline, "expired request")
            remaining = switch.remaining if switch is not None else brief.remaining
            subject = _subject(task.target, task.purpose, task.suite.stage, brief.scope, remaining)
            existing = db.execute("SELECT operation FROM gui_subjects WHERE scope=? AND subject=?",
                                  (self.scope, subject)).fetchone()
            prior_writers = {tuple(p) for p in job["writers"]} if job else set()
            continuation = None
            carry = asdict(brief)
            grant = None
            if brief.previous:
                parent = _load(db, self.scope, brief.previous)
                _expect(parent["brief"]["request"] == brief.request and parent["phase"] in ("received", "stopped"),
                        "previous result outstanding")
                prior_writers.update(tuple(p) for p in (*parent["writers"], *parent.get("declared", ())))
                if parent["purpose"] == "work":
                    prior_writers.add((parent["actor"], parent["family"]))
                if parent["phase"] == "stopped":
                    remainder = (task.target, task.purpose, task.suite.stage, brief.scope, brief.remaining)
                    reference = _handoff_reference(db, self.scope, parent, remainder)
                    _expect(brief.reference == reference, "changed handoff reference")
                    stop = parent["stop"]
                    _expect(remaining == stop["remaining"], "expected only the preserved remainder")
                    expired = parent.get("expired_successors", [])
                    prior_writers.update(tuple(p) for p in stop["contributors"])
                    carry["evidence"] = list(dict.fromkeys((*parent["brief"]["evidence"],
                                                            stop["evidence"], *parent.get("handoff_evidence", []),
                                                            *brief.evidence)))
                    if job is None:
                        _expect(existing and existing[0] == brief.previous and not parent.get("successor")
                                and self.verify(parent), "stale or assigned checkpoint")
                        if at >= parent["brief"]["deadline"]:
                            _expect(renewal is not None and self._verify_renewal is not None,
                                    "renewal-required")
                            grant = ref(renewal)
                            binding = Renewal(source.actor, task, brief, parent["generation"],
                                              stop["evidence"], tuple(expired[-1]) if expired else None)
                            _expect(self._verify_renewal(grant, binding) is True, "unconfirmed renewal")
                            if grant not in carry["evidence"]:
                                carry["evidence"].append(grant)
                        else:
                            _expect(brief.deadline <= parent["brief"]["deadline"],
                                    "expected only the preserved remainder")
                        continuation = parent
                    else:
                        _expect(parent.get("successor") == task.operation, "stale successor")
                        grant = job.get("renewal")
                elif parent["decision"] == "fail":
                    _expect(task.purpose == "work", "revision required")
            _expect(renewal is None or grant == renewal, "unexpected renewal")
            if existing and existing[0] != task.operation and not continuation:
                return dict(state="waiting", reason="same-subject")
            # Development control already checks Git ancestry in process(), including
            # the distinction between a shared input and the output under review.
            recorded = set()
            if task.purpose == "review" and not self._control:
                recorded = _recorded_authors(db, self.scope, brief.request, task.target)
                if recorded is None or (not contributors and not prior_writers):
                    return dict(state="waiting", reason="unconfirmed-authors")
            generation = 1
            if switch is not None:
                _expect(job and type(switch.generation) is int and switch.generation == job["generation"]
                        and job["phase"] in _UNSTARTED
                        and switch.reason in ("limit", "stopped", "revoked"), "reconcile first")
                _expect(self.verify(job), "unconfirmed former assignment")
                ref(switch.unused_proof)
                carry["remaining"] = ref(switch.remaining)
                carry["evidence"] = list(dict.fromkeys((*job["brief"]["evidence"], *map(ref, switch.evidence))))
                generation += job["generation"]
                old_parts = _portions(db, job["booking"])
                _expect(old_parts and all(r["settled"] is None for r in old_parts), "unknown usage")
                settle_in(db, job["booking"], {Window(*json.loads(r["k"])): 0 for r in old_parts}, at)
                job.update(phase="transferred", transfer=asdict(switch))

            if auxiliary is not None:
                _expect(switch and auxiliary.operation == task.operation and auxiliary.target == task.target
                        and auxiliary.authority == brief.scope and count(auxiliary.expires)
                        and at < auxiliary.expires <= brief.deadline, "wrong auxiliary permission")
                ref(auxiliary.reason)
                ref(auxiliary.approval)
            peers = {r["route"]: r for r in db.execute(
                "SELECT * FROM gui_peers WHERE scope=? AND expires>?", (self.scope, at))
                if r["channel"] == "gui" or (auxiliary and r["actor"] == auxiliary.actor)}
            eligible = {k: r for k, r in peers.items() if r["actor"] != source.actor and
                        (not auxiliary or r["channel"] == "cli") and
                        (not job or (r["actor"], r["epoch"]) != (job["actor"], job["epoch"]))}
            def writers(pairs):
                _expect(isinstance(pairs, tuple) and all(_identity(p) for p in pairs), "unknown lineage")
                return [_identity(p) for p in pairs]

            lineage = []
            if task.purpose == "review":
                lineage = writers(contributors)
                _expect(lineage, "missing authors")
                _expect(prior_writers.issubset(lineage), "incomplete handoff lineage")
                lineage = sorted(recorded.union(lineage))
                eligible = {k: r for k, r in eligible.items() if all(
                    a != r["actor"] and f != r["family"] for a, f in lineage)}
            elif task.suite.stage == "implementation":
                _expect(review_plan is not None, "missing review plan")
                lineage = writers(review_plan.contributors)
                review_plan = replace(review_plan,
                    identities={k: (v["actor"], v["family"]) for k, v in peers.items()},
                    candidates=tuple(c for c in review_plan.candidates if c.route.key() in peers
                                     and peers[c.route.key()]["channel"] == "gui"))
            else:
                lineage = list(sorted(prior_writers))
            _expect(prior_writers.issubset(lineage), "incomplete handoff lineage")
            # The first booking uses the logical operation. A switch needs its own immutable receipt.
            booked = task if not job else replace(task, operation=f"{task.operation}/transfer/{generation}")
            choices = [replace(c, task=booked) for c in candidates
                       if c.task == task and c.route.key() in eligible]
            # A reconnect makes the former actor eligible again. It takes the work only when nobody else can.
            others = [c for c in choices if job and eligible[c.route.key()]["actor"] != job["actor"]]
            place = partial(place_in, db, booked, now=at, review_plan=review_plan,
                            required_by_route=required_by_route)
            if others:
                place(candidates=choices)  # Splitting must not skip any check over the whole list. Writes nothing.
            for offered in ([others, choices] if others else [choices]):
                result = place(candidates=offered, reserve=True)
                if result["state"] == "reserved":
                    break
            if result["state"] != "reserved":
                if job:
                    raise ValueError("no replacement; keep original booking")
                return dict(result, state="waiting", reason=result.get("reason", result["state"]))
            route = result["route"]
            dest = eligible[route]
            approval = next(c.approved_until for c in choices if c.route.key() == route)
            if auxiliary:
                approval = min(approval, auxiliary.expires)
            data = dict(operation=task.operation, generation=generation, source=source.actor,
                        actor=dest["actor"], epoch=dest["epoch"], family=dest["family"],
                        channel=dest["channel"], auxiliary=asdict(auxiliary) if auxiliary else None,
                        route=route, booking=booked.key(), purpose=task.purpose, target=task.target,
                        stage=task.suite.stage,
                        fixed=fixed, brief=carry, expires=min(approval, brief.deadline),
                        phase="prepared" if defer else "offered", issued=at, writers=lineage)
            if grant:
                data["renewal"] = grant
                if continuation:
                    _expect(db.execute("INSERT OR IGNORE INTO gui_renewals VALUES(?,?,?)",
                                       (self.scope, grant, task.operation)).rowcount, "used renewal")
            process(db, data)
            if switch is not None:
                _save(db, self.scope, job)
            _expect(self.verify(data), "unconfirmed assignment")
            if grant:
                _expect(_open(data, self.clock()), "expired renewal")
            _save(db, self.scope, data)
            if continuation:
                continuation["successor"] = task.operation
                _save(db, self.scope, continuation)
                retire_resume(db, self.scope, continuation["operation"], continuation["generation"])
                db.execute("UPDATE gui_subjects SET operation=? WHERE scope=? AND subject=?",
                           (task.operation, self.scope, subject))
            else:
                db.execute("INSERT OR IGNORE INTO gui_subjects VALUES(?,?,?)",
                           (self.scope, subject, task.operation))
            if not defer:
                post(db, self.scope, task.operation, generation, source.actor, dest["actor"],
                     "request", brief.reference)
            return dict(result, actor=dest["actor"], generation=generation)

    def record_attempt(self, operation, generation, attempt, cause):
        """Distinct, verified attempts only. A success clears the streak for this subject."""
        _expect(type(generation) is int, "missing generation")
        with transaction(self.path) as db:
            job = _load(db, self.scope, operation, generation)
            key = _subject(job["target"], job["purpose"], job["stage"], job["brief"]["scope"],
                           job["brief"]["remaining"])
            last = db.execute("""SELECT cause FROM gui_failures WHERE scope=? AND subject=?
                ORDER BY rowid DESC LIMIT 1""", (self.scope, key)).fetchone()
            if cause is not None:
                ref(cause)
            inserted = db.execute("INSERT OR IGNORE INTO gui_failures VALUES(?,?,?,?)",
                                  (self.scope, key, ref(attempt), cause)).rowcount
            if not inserted:
                old = db.execute("SELECT cause FROM gui_failures WHERE scope=? AND subject=? AND attempt=?",
                                 (self.scope, key, attempt)).fetchone()
                _expect(old[0] == cause, "conflicting evidence")
                return "existing"
            return "diagnose" if cause and last and last[0] == cause else "recorded"

    def confirm(self, operation, generation, *, target, run, evidence, actuals, decision,
                observed, contributors=None, blind=False):
        """Trusted receipt only. Neither a peer submission nor this receipt authorizes a merge."""
        _expect(type(generation) is int, "missing generation")
        process = self._process(operation, starting=False)
        with transaction(self.path) as db:
            job = _load(db, self.scope, operation, generation)
            at = self.clock()
            _expect(job["target"] == target and job.get("run") == run and job.get("submission") == evidence
                    and job["phase"] in ("submitted", "confirmed", "received")
                    and job["report"] == decision and observed == (job["actor"], job["family"]),
                    "unrelated receipt")
            _expect(self.verify(job) is True, "changed evidence or authority")
            if job["purpose"] == "review":
                _expect(blind is True and isinstance(contributors, tuple) and contributors,
                        "unconfirmed review")
                for writer in (*contributors, *(tuple(p) for p in job["writers"])):
                    identity = _identity(writer)
                    _expect(identity and identity[0] != observed[0] and identity[1] != observed[1],
                            "reviewer not independent")
            if self._control or (job["purpose"] == "work" and
                                 (job["phase"] == "submitted" or "declared" in job)):
                empty_work = job["purpose"] == "work" and (contributors is None or contributors == ())
                declared = [] if empty_work else _contributors(contributors)
                _expect(_encode(job.setdefault("declared", declared)) == _encode(declared),
                        "changed contributors")
            if job["phase"] == "submitted":
                _check_reviewer(db, self, job)
                process(db, job)
            settle_in(db, job["booking"], actuals, at)
            if job["phase"] == "submitted":
                job.update(phase="confirmed", decision=decision, confirmed=at)
                _save(db, self.scope, job)
                post(db, self.scope, operation, generation, job["actor"], job["source"],
                     "decision", decision)
            return job["phase"]


class Session:
    """One already bound GUI conversation. No attach, reassignment or evaluation tool."""
    def __init__(self, host, peer):
        self.host, self.peer = host, peer

    def _get(self, db, operation, generation):
        _expect(type(generation) is int, "missing generation")
        peer = _current(db, self.host.scope, self.peer, self.host.clock())
        job = _load(db, self.host.scope, operation, generation)
        if job["source"] != self.peer.actor and not (
                job["phase"] != "prepared" and job["actor"] == self.peer.actor
                and job["epoch"] == self.peer.epoch and job["route"] == peer["route"]):
            raise _Unavailable("not assigned")
        if not self.host.verify(job):
            raise _Unavailable("changed evidence or authority")
        return job

    def send(self, operation, generation):
        """The originator can signal only a specific host-prepared assignment."""
        process = self.host._process(operation, starting=True)
        prep_now = getattr(process, "prep_now", None)

        def seal(db, at):
            if type(generation) is int:
                try:
                    job = _load(db, self.host.scope, operation, generation, optional=True)
                except ValueError:
                    return
                if job and job["phase"] == "prepared":
                    seal_at = max(prep_now, at) if prep_now is not None else at
                    seal_job_in(db, self.host, job, seal_at, check_live=True, check_peers=(job["source"],))

        with _sealed_tx(self.host, seal_fn=seal) as (db, now):
            job = self._get(db, operation, generation)
            _expect(job["source"] == self.peer.actor, "wrong sender")
            if job["phase"] == "prepared":
                _check_reviewer(db, self.host, job)
                process(db, job)
                _expect(_open(job, now), "expired")
                _current(db, self.host.scope, Peer(job["actor"], job["epoch"]), now)
                why = job_seal_error(db, self.host, job, now, check_live=True,
                                     check_peers=(self.peer.actor,), op="send")
                _expect(why is None, why)
                post(db, self.host.scope, operation, generation, self.peer.actor, job["actor"],
                     "request", job["brief"]["reference"])
                job.update(phase="offered", sent=now)
                _save(db, self.host.scope, job)
            return job["phase"]

    def _notice(self, db, message):
        """Apply the same checks to a wake-up signal and an in-session poll."""
        try:
            job = self._get(db, message["operation"], message["generation"])
        except _Unavailable:
            return None
        if message["kind"] == "request" and (
                job["phase"] != "offered" or not _open(job, self.host.clock())
                or _is_expired_sealed(db, self.host.scope, job)):
            return None
        if job["phase"] == "stopped" and message["kind"] != _resume(job, self.host.clock()):
            return None
        if job["phase"] == "received" and message["kind"] != "received":
            return None
        return job

    def _pending(self, db):
        """A stopped parent may cross its deadline even with no child or outstanding ACK."""
        scope, actor, at = self.host.scope, self.peer.actor, self.host.clock()
        _current(db, scope, self.peer, at)
        rows = db.execute("""SELECT operation,generation FROM gui_mail
            WHERE scope=? AND recipient=? AND kind='handoff'""", (scope, actor)).fetchall()
        for op, gen in rows:
            job = _load(db, scope, op)
            if job["generation"] != gen or job.get("successor"):
                retire_resume(db, scope, op, gen)
            elif _resume(job, at) == "renewal-required":
                _announce(db, scope, job, at)
        return pending(db, scope, actor)

    def listen(self, seconds=0):
        def read():
            with transaction(self.host.path) as db:
                result = [m for m in self._pending(db) if self._notice(db, m)]
                return result if not seconds or any(m["kind"] != "progress" for m in result) else []
        return wait(read, seconds)

    def active(self):
        """Recover accepted work even after the last notification was acknowledged."""
        with transaction(self.host.path) as db:
            _current(db, self.host.scope, self.peer, self.host.clock())
            result = []
            for op, gen in db.execute("""SELECT operation,max(generation) FROM gui_jobs
                WHERE scope=? GROUP BY operation""", (self.host.scope,)):
                try:
                    job = self._get(db, op, gen)
                except _Unavailable:
                    continue
                if job["phase"] == "expired" or (job["phase"] in _UNSTARTED
                        and job["actor"] == self.peer.actor
                        and (not _open(job, self.host.clock())
                             or _is_expired_sealed(db, self.host.scope, job))):
                    continue
                if job["phase"] == "stopped" and (job.get("successor") or _released(job)
                                                  or job["source"] != self.peer.actor):
                    continue
                if job["phase"] != "received":
                    result.append(dict(operation=op, generation=gen, phase=job["phase"]))
                    if job["phase"] == "stopped":
                        result[-1]["resume"] = _resume(job, self.host.clock())
            return result

    def view(self, operation, generation):
        with transaction(self.host.path) as db:
            job = self._get(db, operation, generation)
            fields = ("operation", "generation", "target", "purpose", "source", "actor",
                      "phase", "brief", "run", "submission", "report", "decision", "expires")
            view = {k: job[k] for k in fields if k in job}
            if job["phase"] == "stopped":
                view["stop"] = {k: job["stop"][k] for k in ("reason", "evidence", "checkpoint", "remaining")}
                view["successor"] = job.get("successor")
                view["resume"] = _resume(job, self.host.clock())
            return dict(view, windows=_windows(db, job["booking"], self.host.clock()))

    def ack(self, seq):
        """Acknowledge one notice, never mark the work started or accept a result here."""
        def seal(db, at):
            scope = self.host.scope
            row = db.execute("SELECT operation, generation, kind, acknowledged FROM gui_mail "
                             "WHERE seq=? AND scope=? AND recipient=?",
                             (seq, scope, self.peer.actor)).fetchone()
            if row and row["kind"] == "request" and row["acknowledged"] is None:
                try:
                    job = _load(db, scope, row["operation"], row["generation"], optional=True)
                except ValueError:
                    return
                if job and job["phase"] == "offered":
                    seal_job_in(db, self.host, job, at)

        with _sealed_tx(self.host, seal_fn=seal) as (db, at):
            scope = self.host.scope
            row = db.execute("SELECT * FROM gui_mail WHERE seq=? AND scope=? AND recipient=?",
                             (seq, scope, self.peer.actor)).fetchone()
            _expect(row, "notice missing")
            job = self._get(db, row["operation"], row["generation"])
            _current(db, scope, self.peer, at)
            if row["kind"] in ("handoff", "renewal-required"):
                _expect(row["kind"] == _resume(job, at), "superseded notice")
            if row["kind"] == "request" and row["acknowledged"] is None:
                _expect(job["phase"] == "offered" and _open(job, at), "expired request")
                _check_reviewer(db, self.host, job)
                why = job_seal_error(db, self.host, job, at, op="ack")
                _expect(why is None, why)
            acknowledge(db, scope, self.peer.actor, seq, at)
            if row["kind"] == "request" and job["phase"] == "offered":
                job.update(phase="acknowledged", acknowledged=at)
                _save(db, scope, job)
            return job["phase"]

    def start(self, operation, generation, target, question):
        """Exactly one caller gets a fresh start. On a lost response, reconcile the existing run."""
        process = self.host._process(operation, starting=True)
        prep_now = getattr(process, "prep_now", None)

        def seal(db, at):
            if type(generation) is int:
                try:
                    job = _load(db, self.host.scope, operation, generation, optional=True)
                except ValueError:
                    return
                if job and "run" not in job:
                    seal_at = max(prep_now, at) if prep_now is not None else at
                    seal_job_in(db, self.host, job, seal_at, check_budget=True, check_live=True)

        with _sealed_tx(self.host, seal_fn=seal) as (db, at):
            job = self._get(db, operation, generation)
            _expect(job["actor"] == self.peer.actor and job["target"] == target and
                    job["brief"]["question"] == question, "wrong actor, target or question")
            if "run" in job:
                return dict(start=False, run=job["run"], phase=job["phase"])
            _check_reviewer(db, self.host, job)
            process(db, job)
            _current(db, self.host.scope, self.peer, at)
            rooms = _windows(db, job["booking"], at)
            _expect(job["phase"] == "acknowledged" and _open(job, at) and
                    rooms and not any(r["blocked"] for r in rooms), "not ready")
            _expect(at >= job.get("process_origin", at),
                    "host clock is before origin_ms: retry once it has passed, or correct a wrong origin_ms")
            why = job_seal_error(db, self.host, job, at, check_budget=True, check_live=True, op="start")
            _expect(why is None, why)
            job.update(phase="started", run=uuid.uuid4().hex, started=at)
            _save(db, self.host.scope, job)
            return dict(start=True, run=job["run"], phase=job["phase"])

    def report(self, operation, generation, run, kind, evidence):
        """Report a progress pointer or submit one result. An identical replay is harmless."""
        process = self.host._process(operation, starting=False)
        with transaction(self.host.path) as db:
            job = self._get(db, operation, generation)
            _expect(job["actor"] == self.peer.actor and job.get("run") == ref(run),
                    "wrong execution")
            if "submission" in job:
                _expect(job["submission"] == evidence and job.get("withdrawn", job)["report"] == kind,
                        "changed submission")
                return job["phase"]
            _expect(job["phase"] == "started" and (kind == "progress" or
                    (kind in ("pass", "fail") if job["purpose"] == "review" else kind == "done")),
                    "unexpected result")
            if kind != "progress":
                process(db, job)
                job.update(phase="submitted", submission=ref(evidence), report=kind,
                           submitted=self.host.clock())
                _save(db, self.host.scope, job)
            post(db, self.host.scope, operation, generation, job["actor"], job["source"],
                 "progress" if kind == "progress" else "result", evidence)
            return job["phase"]

    def _recipient(self, db, operation, generation):
        """Check the designated receiver before inspecting the development process."""
        _expect(type(generation) is int, "missing generation")
        _current(db, self.host.scope, self.peer, self.host.clock())
        job = _load(db, self.host.scope, operation, generation)
        history = job.get("receipt_delegations")
        if not history:
            _expect(job["source"] == self.peer.actor, "not assigned")
            return job, None
        last = history[-1]
        grant = ReceiptDelegation.from_record(last["grant"])
        _expect(grant.recipient == self.peer, "not assigned")
        _expect("revoked" not in last, "revoked receipt delegation")
        at = self.host._receipt_authority(db, job, grant)
        _expect(last["granted"] <= at, "receipt delegation not yet active")
        return job, grant

    def receive(self, operation, generation, run, evidence):
        # Preparation may read Git. Keep it outside the write lock and recheck
        # the same designation under lock before consulting the live controls.
        with transaction(self.host.path) as db:
            _, expected = self._recipient(db, operation, generation)
        process = self.host._process(operation, starting=False)
        with transaction(self.host.path) as db:
            job, grant = self._recipient(db, operation, generation)
            _expect(grant == expected, "changed recipient")
            if not self.host.verify(job):
                raise _Unavailable("changed evidence or authority")
            _expect(job["phase"] in ("confirmed", "received") and job["run"] == run
                    and job["submission"] == evidence, "unconfirmed result")
            if job["phase"] == "confirmed":
                _check_reviewer(db, self.host, job)
                process(db, job)
            if grant:
                at = self.host._receipt_authority(db, job, grant)
                _expect(job["receipt_delegations"][-1]["granted"] <= at, "receipt delegation not yet active")
                receipt = dict(actor=self.peer.actor, epoch=self.peer.epoch, approval=grant.approval)
                if job["phase"] == "received":
                    _expect(job.get("receipt") == receipt, "unrelated receipt")
            if job["phase"] == "confirmed":
                job.update(phase="received", received=at if grant else self.host.clock())
                if grant:
                    job["receipt"] = receipt
                _save(db, self.host.scope, job)
                post(db, self.host.scope, operation, generation, self.peer.actor, job["actor"],
                     "received", evidence)
            return job["decision"]
