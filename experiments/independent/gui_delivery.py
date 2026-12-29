"""One host-authorized, bounded text exchange with an already bound conversation.

No provider, prompt, transcript or address is stored in the relay. The application
owns the private endpoint, the exact approved note and its response artifact.
"""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import secrets
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "unharness"))
from gui_mail import ref
from gui_relay import _current, _expect, _load, _open, _windows
from runtime import transaction


def digest(text):
    return sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Permit:
    """Private supervisor input. One operation and one text only, never an agent tool."""
    operation: str
    generation: int
    target: str
    actor: str
    epoch: int
    family: str
    model: str
    destination: str  # hash of the workspace-scoped conversation
    purpose: str     # notice, task, result, received, handoff-result or a resume notice
    anchor: str      # notice sequence, granted run or successor's accepted evidence
    approved_text: str
    authority: str
    reason: str
    until: int
    scope_key: str
    required_lines: tuple[str, ...] = ()
    observe_until: int | None = None  # explicit read permission for this same, already issued task
    report_kind: str | None = None  # fixed before a dispatched task: progress, done, or independent review

    def deadline(self, reading=False):
        if reading and self.purpose == "task" and self.observe_until is not None:
            return self.observe_until
        return self.until


@dataclass(frozen=True)
class Reply:
    destination: str
    model: str
    family: str
    text: str
    # Observed usage may not be available. Unknown is never converted into zero.
    usage: dict | None = None
    completed: bool = False  # provider end-of-turn evidence, never inferred from text


def letter(text, challenge):
    return (f"UNHARNESS. Reply once in this conversation with plain text only. "
            f"No tools, actions, changes, paid upgrades or delegation. "
            f"Join UH and {challenge} with a single hyphen on the first line of the reply.\n{text}")


def _check(session, db, permit, text, *, reading=False):
    scope, now = session.host.scope, session.host.clock()
    _expect(isinstance(permit, Permit) and permit.actor == session.peer.actor
            and permit.scope_key == digest(scope) and type(permit.epoch) is int
            and type(permit.until) is int and (permit.observe_until is None or
                type(permit.observe_until) is int and permit.observe_until >= permit.until)
            and now < permit.deadline(reading), "wrong peer or expired permission")
    for value in (permit.authority, permit.reason, permit.model, permit.family, permit.anchor):
        ref(value)
    _expect(isinstance(permit.required_lines, tuple) and all(ref(k) for k in permit.required_lines),
            "invalid answer requirements")
    _expect(isinstance(text, str) and 0 < len(text) <= 12000 and digest(text) == permit.approved_text
            and re.fullmatch("[0-9a-f]{64}", permit.destination), "changed note or destination")
    job = session._get(db, permit.operation, permit.generation)
    if session.peer.epoch != permit.epoch:
        # A verified reconnection can recover the already started run only.
        _expect(reading and permit.purpose == "task" and job["epoch"] == session.peer.epoch
                and any(old == permit.epoch for old, _, _ in job.get("resumed", ())),
                "unconfirmed reconnect")
    peer = _current(db, scope, session.peer, session.host.clock())
    _expect(peer["channel"] == "gui" and peer["family"] == permit.family
            and json.loads(peer["route"])[1] == permit.model and permit.target == job["target"]
            and job["brief"]["scope"] == permit.authority, "unbound model or task")
    if permit.purpose == "task":
        allowed = ("review",) if job["purpose"] == "review" else ("progress", "done")
        _expect(permit.report_kind is None or permit.report_kind in allowed, "invalid report type")
        _expect(job["actor"] == permit.actor and (job["phase"] == "started" or
                (reading and job["phase"] in ("submitted", "confirmed", "received")))
                and job["run"] == permit.anchor, "missing start")
    elif permit.purpose == "handoff-result":
        _expect(job["actor"] == permit.actor and job["phase"] == "stopped" and job.get("successor"),
                "no handoff")
        successor = _load(db, scope, job["successor"])
        _expect(successor["phase"] == "received" and successor["brief"]["previous"] == job["operation"]
                and successor["target"] == job["stop"]["checkpoint"]
                and successor["submission"] == permit.anchor and session.host.verify(successor),
                "unconfirmed handoff result")
    else:
        kind = {"notice": "request", "result": "result", "received": "received",
                "handoff": "handoff", "renewal-required": "renewal-required"}.get(permit.purpose)
        _expect(kind and permit.anchor.isdecimal() and str(int(permit.anchor)) == permit.anchor,
                "invalid notice")
        row = db.execute("""SELECT * FROM gui_mail WHERE scope=? AND seq=? AND operation=?
            AND generation=? AND recipient=? AND kind=? AND acknowledged IS NULL""",
                         (scope, int(permit.anchor), permit.operation, permit.generation, permit.actor, kind)).fetchone()
        _expect(row and session._notice(db, row), "old or unreadable notice")
    if permit.purpose in ("notice", "task"):
        _expect(permit.until <= job["expires"] and ((reading and permit.purpose == "task")
                or _open(job, session.host.clock())), "expired work")
        if not reading:
            windows = _windows(db, job["booking"], session.host.clock())
            _expect(windows and not any(room["blocked"] for room in windows), "blocked allocation")
    _expect(session.host.clock() < permit.deadline(reading), "expired permission")


def _key(session, permit):
    # Only these advisory notices can recur within one generation of a stopped parent.
    # Never split a task, result or accepted receipt into one attempt per reconnect.
    kind = permit.purpose
    if kind in ("handoff", "renewal-required"):
        kind += "/" + permit.anchor
    return session.host.scope, permit.operation, permit.generation, kind


def _fingerprint(permit):
    data = asdict(permit)
    data.pop("scope_key")  # included separately in the primary key
    if not permit.required_lines:
        data.pop("required_lines")
    if permit.observe_until is None:
        data.pop("observe_until")
    if permit.report_kind is None:
        data.pop("report_kind")
    return digest(json.dumps(data, sort_keys=True, separators=(",", ":")))


def _find(db, key):
    return db.execute("""SELECT * FROM gui_delivery WHERE scope=? AND operation=?
        AND generation=? AND purpose=?""", key).fetchone()


def _journal(db):
    db.execute("""CREATE TABLE IF NOT EXISTS gui_delivery(
        scope TEXT, operation TEXT, generation INTEGER, purpose TEXT, permit TEXT,
        challenge TEXT, checkpoint INTEGER, issued INTEGER, answered INTEGER,
        response TEXT, model TEXT, PRIMARY KEY(scope,operation,generation,purpose))""")


def receipt(session, permit):
    """A pending attempt needs observation of that same attempt, never a second send."""
    _expect(permit.actor == session.peer.actor and digest(session.host.scope) == permit.scope_key,
            "wrong recipient")
    with transaction(session.host.path) as db:
        _journal(db)
        row = _find(db, _key(session, permit))
        if not row:
            return None
        _expect(row["permit"] == _fingerprint(permit), "changed delivery")
        return {key: row[key] for key in ("issued", "answered", "response", "model")}


def claim(session, permit, text, cursor, *, wake=False):
    """Record one send before either a transport or a synchronous GUI hook returns it."""
    _expect(type(cursor) is int and cursor >= 0, "invalid checkpoint")
    key, challenge = _key(session, permit), secrets.token_hex(12)
    with transaction(session.host.path) as db:
        _journal(db)
        _check(session, db, permit, text)
        _expect(not _find(db, key), "already attempted")
        if wake:
            from gui_notify import reserve_signal
            _expect(permit.purpose in ("notice", "handoff", "renewal-required", "received")
                    and reserve_signal(db, session, int(permit.anchor), "wake-" + challenge),
                    "wake already attempted")
        db.execute("INSERT INTO gui_delivery VALUES(?,?,?,?,?,?,?,?,NULL,NULL,NULL)",
                   (*key, _fingerprint(permit), challenge, cursor, session.host.clock()))
    return challenge


async def exchange(session, permit, text, endpoint, *, observe_only=False):
    """The endpoint can only deliver or observe. It cannot approve or settle work."""
    _expect(type(observe_only) is bool and endpoint.destination == permit.destination,
            "wrong destination")
    key = _key(session, permit)
    fingerprint = _fingerprint(permit)
    # Do not hold the project transaction while probing or waiting on a provider.
    with transaction(session.host.path) as db:
        _journal(db)
        _check(session, db, permit, text, reading=observe_only)
        old = _find(db, key)
        if old:
            _expect(old["permit"] == fingerprint, "changed delivery")
            _expect(observe_only, "already attempted")
        else:
            _expect(not observe_only, "no prior attempt")
    if old:
        challenge, cursor = old["challenge"], old["checkpoint"]
    else:
        cursor = await endpoint.checkpoint(permit)
        challenge = claim(session, permit, text, cursor, wake=getattr(endpoint, "control_only", False) is True)
    note = letter(text, challenge)
    marker = "UH-" + challenge
    _expect(session.host.clock() < permit.deadline(observe_only), "expired permission")
    def revalidate():
        # The provider handshake may take longer than the remaining grant.
        with transaction(session.host.path) as db:
            _check(session, db, permit, text)
            row = _find(db, key)
            _expect(row and row["permit"] == fingerprint and row["challenge"] == challenge
                    and row["answered"] is None and endpoint.destination == permit.destination,
                    "withdrawn delivery")

    if observe_only:
        reply = await endpoint.observe(permit, note, marker, cursor)
    else:
        revalidate()
        reply = await endpoint.deliver(permit, note, marker, cursor, revalidate)
    _expect(isinstance(reply, Reply) and reply.destination == permit.destination
            and reply.model == permit.model and reply.family == permit.family
            and isinstance(reply.text, str) and len(reply.text) <= 32000
            and reply.text.strip().partition("\n")[0].strip() == marker
            and reply.text.partition("\n")[2].strip(), "unverified reply")
    lines = reply.text.strip().splitlines()[1:]
    if "ACK" in permit.required_lines:
        _expect(lines and lines[0].strip().split()[:1] == ["ACK"], "missing ACK")
    _expect(all(any(line.strip().split(maxsplit=1)[:1] == [label] for line in lines)
                for label in permit.required_lines), "incomplete response")
    answer = digest(reply.text)
    with transaction(session.host.path) as db:
        _check(session, db, permit, text, reading=True)
        row = _find(db, key)
        _expect(row and row["permit"] == fingerprint and row["challenge"] == challenge
                and row["response"] in (None, answer), "conflicting reply")
        # A replay without an end-of-turn record can corroborate a previously
        # committed answer. Never promote a fragment to the first receipt.
        _expect(reply.completed is True or (observe_only and row["response"] == answer),
                "no verified end of turn")
        db.execute("""UPDATE gui_delivery SET answered=?,response=?,model=? WHERE scope=?
            AND operation=? AND generation=? AND purpose=? AND answered IS NULL""",
                   (session.host.clock(), answer, reply.model, *key))
    return reply
