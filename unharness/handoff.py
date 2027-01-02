"""Optional supervisor-side binding and read-only handoff for the fixed local jobs."""
from dataclasses import asdict, dataclass
import hashlib
import json
from pathlib import PurePosixPath
import platform

import runtime as rt
from continuation import _current, _context
try:
    from process_review import reconcile
except ImportError:
    from review import reconcile


@dataclass(frozen=True)
class Scope:
    product: str
    repository: str
    root: str
    dependency: str
    python: str
    command: tuple
    recipients: tuple

    def encode(self):
        if (type(self.command) is not tuple or not self.command
                or type(self.recipients) is not tuple or not self.recipients
                or not all(type(s) is str and s.strip() == s and s and s.lower() != "unknown"
                           for s in (self.product, self.repository, self.root, self.dependency,
                                     self.python, *self.command, *self.recipients))
                or len(set(self.recipients)) != len(self.recipients)):
            raise ValueError("incomplete or duplicate scope")
        p = PurePosixPath(self.root)
        if p.is_absolute() or self.root != str(p) or ".." in p.parts or "\\" in self.root or ":" in self.root:
            raise ValueError("invalid logical root")
        return json.dumps(asdict(self), sort_keys=True)


def pin(scope, generation, base):
    if type(generation) is not int or generation < 1 or not base:
        raise ValueError("missing observation")
    data = json.dumps([scope.encode(), generation, base]).encode()
    return "scope-v1:" + hashlib.sha256(data).hexdigest()


def observe(path, ticket, scope, generation):
    """Publish actual host inventory independently of the request. Never infer it from a ticket."""
    payload = scope.encode()
    if type(generation) is not int or generation < 1:
        raise ValueError("invalid generation")
    with rt.transaction(path) as db:
        updated = db.execute("""
            INSERT INTO observed VALUES(?,?,?,?,?)
            ON CONFLICT(ns,run,step) DO UPDATE SET seq=excluded.seq, data=excluded.data
            WHERE excluded.seq>observed.seq
        """, (ticket.namespace, ticket.run, ticket.step, generation, payload))
        if not updated.rowcount:
            raise ValueError("stale observation")


def binding(db, t, base):
    row = db.execute("SELECT seq, typeof(data), CAST(data AS BLOB) FROM observed WHERE ns=? AND run=? AND step=?",
                     (t.namespace, t.run, t.step)).fetchone()
    if not row:
        return None, None
    return bound({"seq": row[0], "data": rt._decode_json_column(db, row[1], row[2])}, t, base)


def bound(row, t, base):
    """Compare an observation already read from the ledger."""
    if not row:
        return None, None
    obj = json.loads(row["data"])
    obj["command"], obj["recipients"] = tuple(obj["command"]), tuple(obj["recipients"])
    scope = Scope(**obj)
    if scope.python != platform.python_version() or scope.command != rt.COMMANDS[t.step]:
        return None, None
    return pin(scope, row["seq"], base), scope


def evidence_id(ticket, record):
    return hashlib.sha256(json.dumps([ticket.encode(), record], sort_keys=True).encode()).hexdigest()


def recorded(db, ticket, record):
    """A recorded handoff prevents a new launch but need not invalidate the finished job."""
    plan, snap = _context(db, ticket)
    key = (ticket.plan, ticket.run, ticket.step, ticket.operation)
    rows = [a for a in snap["attempts"] if (a["plan"], a["run"], a["step"], a["id"]) == key]
    if len(rows) != 1 or rows[0].get("delivered_version") != evidence_id(ticket, record):
        return False
    result = rt.route(plan, snap)["steps"].get(ticket.step)
    if not result or result["state"] not in ("awaiting_receipt", "received"):
        return False
    prior = dict(snap, attempts=[a for a in snap["attempts"] if a is not rows[0]])
    return rt.executable_step(rt.route(plan, prior)["steps"].get(ticket.step), ticket.step)


def project(plan, snap, row, now):
    """Keep milliseconds in evidence. Feed only elapsed seconds into process_review."""
    origin = snap.get("origin_ms")
    if type(origin) is not int or not 0 <= origin <= row["start"]:
        return None

    def elapsed(ms):
        return (ms - origin) // 1000

    at = elapsed(now)
    if at < snap["as_of"]:
        return None
    attempt = dict(row, start=elapsed(row["start"]), delivered=elapsed(row["delivered"]),
                   receipts=[dict(r, received=elapsed(r["received"])) for r in row["receipts"]])
    # The current attempt may already be partially recorded. Preserve its identity and all
    # accepted events while revalidating dependencies, holds and outstanding questions.
    other = []
    for prior in snap["attempts"]:
        if all(prior[k] == row[k] for k in ("plan", "run", "step", "id")):
            if (prior != dict(attempt, receipts=prior.get("receipts"))
                    or not isinstance(prior.get("receipts"), list)
                    or any(event not in attempt["receipts"] for event in prior["receipts"])):
                return None
        else:
            other.append(prior)
    snapshot = dict(snap, attempts=other, as_of=at)
    step = row["step"]
    if not rt.executable_step(rt.route(plan, snapshot)["steps"].get(step), step):
        return None
    snapshot["attempts"].append(attempt)
    status = rt.route(plan, snapshot)["steps"][step]
    if status["state"] not in ("received", "awaiting_receipt"):
        return None
    return snapshot


def collect(path, t, checks, receipts, *, verify=None):
    """Read a complete snapshot of trusted host observations. No acknowledgement from the caller."""
    with rt.transaction(path) as db:
        key = t.namespace, t.actor, t.operation
        task = db.execute("SELECT ticket FROM tasks WHERE ns=? AND actor=? AND op=?", key).fetchone()
        if not task or task[0] != t.encode() or not t.target.startswith("scope-v1:"):
            return dict(state="unbound")
        record = rt.existing(db, key)
        if not record or record["state"] in ("claimed", "running"):
            return dict(state="reconcile")
        if record["state"] != "finished" or record["code"] != 0:
            return dict(state="historical" if record["state"] == "historical" else "failed")
        base = rt.baseline() if verify is None else verify()
        if not base:
            return dict(state="reconcile")
        target, scope = binding(db, t, base)
        if target != t.target or not _current(db, t):
            return dict(state="historical")
        now = rt.now_ms()
        if not (type(record["started"]) is int and type(record["finished"]) is int
                and 0 <= record["started"] <= record["finished"] <= now):
            return dict(state="reconcile")
        # One independently observed child and one exit for this exact attempt.
        expected = dict(ticket=t.encode(), command=list(scope.command), code=0)
        if checks != [expected] or type(checks[0]["code"]) is not int:
            return dict(state="check_mismatch")
        version = evidence_id(t, record)
        ids = dict(plan=t.plan, run=t.run, step=t.step, id=t.operation)
        roster = list(scope.recipients)
        valid, rejected = [], 0
        for event in receipts:
            if (isinstance(event, dict) and all(event.get(k) == v for k, v in ids.items())
                    and event.get("received_version") == version and event.get("recipient") in roster
                    and type(event.get("received")) is int and record["finished"] <= event["received"] <= now):
                normalized = dict(**ids, recipient=event["recipient"], received=event["received"],
                                  received_version=version)
                if normalized not in valid:
                    valid.append(normalized)
            else:
                rejected += 1
        if len(valid) != len({event["recipient"] for event in valid}):
            return dict(state="reconcile", reason="conflicting_receipts")
        row = dict(**ids, start=record["started"], delivered=record["finished"],
                   delivered_version=version, recipients=roster, receipts=valid)
        plan, snap = _context(db, t)
        updated = project(plan, snap, row, now)
        if updated is None:
            return dict(state="historical")
        view = reconcile(row, now)
        return dict(state="awaiting_receipt" if view["pending_recipients"] else "received",
                    attempt_ms=view, snapshot=updated, rejected=rejected)


def observations(view):
    """Project one entry per expected destination, including missing responses."""
    row = view["attempt_ms"]
    return [dict(run=row["run"], step=row["step"], id=row["id"], delivered=row["delivered"],
                 delivered_version=row["delivered_version"], recipient=who,
                 received=min((r["received"] for r in row["receipts"] if r["recipient"] == who), default=None))
            for who in row["recipients"]]
