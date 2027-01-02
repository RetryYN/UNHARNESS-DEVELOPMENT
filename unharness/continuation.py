"""Supervisor side only. Resume already delegated work on new receipts, without a new model turn."""
from dataclasses import dataclass, replace
import json

import runtime as rt
from provider_tools import handle, tools


def screen(authority, hard_block, complete):
    """Triage one proposed action. A suggestion cannot authorize a launch."""
    if authority not in ("yes", "no", "?") or type(hard_block) is not bool or type(complete) is not bool:
        raise ValueError("invalid observation")
    if hard_block or authority == "no":
        return "defer"
    return "proceed" if authority == "yes" and complete else "check"


@dataclass(frozen=True)
class Route:
    provider: str
    model: str
    adapter: str
    constraints: str  # host fingerprint of the actual capabilities, destinations and allowed limits
    epoch: str

    def key(self):
        tools(self.provider)
        parts = [self.provider, self.model, self.adapter, self.constraints, self.epoch]
        if not all(isinstance(s, str) and s.strip() == s and s and s.lower() != "unknown" for s in parts):
            raise ValueError("incomplete route")
        return json.dumps(parts, ensure_ascii=False, separators=(",", ":"))


def _context(db, t):
    row = db.execute(
        "SELECT typeof(contract), CAST(contract AS BLOB), typeof(snap), CAST(snap AS BLOB) "
        "FROM plans WHERE ns=? AND run=?",
        (t.namespace, t.run)).fetchone()
    if not row:
        raise ValueError("missing plan")
    if row[0] != "text" or row[2] != "text":
        raise ValueError("damaged plan")
    plan, snap = json.loads(row[1].decode("utf-8")), json.loads(row[3].decode("utf-8"))
    if rt.revision(plan) != t.plan or snap["plan"] != t.plan or snap["run"] != t.run:
        raise ValueError("changed plan")
    return plan, snap


def _current(db, t):
    grant = db.execute("SELECT * FROM live WHERE ns=? AND run=? AND step=?",
                       (t.namespace, t.run, t.step)).fetchone()
    return bool(grant and grant["binding"] == t.encode() and grant["enabled"]
                and grant["expires"] > rt.now_ms())


def _gaps(result, step):
    """Never copy supporting documents or a provider's own preferred action into a tool response."""
    rec = result["steps"].get(step, {})
    fields = ("branch", "method", "missing", "finding", "measure_mismatch", "back")
    gaps = {q: {k: d[k] for k in fields if k in d}
            for q in rec.get("questions", []) for d in (result["questions"][q],)}
    return dict(questions=gaps, state=rec.get("state"), waiting_for=rec.get("waiting_for", []))


class Continuation:
    """One host-bound operation. No provider may call observe(), switch() or wake() directly."""
    def __init__(self, path, ticket, route, *, verify=None):
        if ticket.assignment != route.key():
            raise ValueError("wrong route")
        self.path, self.t, self.route = path, ticket, route
        self.local = rt.Receiver(path, ticket.tenant, ticket.contract, ticket.project, ticket.actor, verify=verify)

    def receive(self, observed, response):
        if observed != self.route:
            raise ValueError("provider, model, capability or assignment changed")
        return handle(observed.provider, response, self)

    def _view(self, db, result):
        try:
            # A historical success remains in the ledger, but may no longer apply to the proposed work.
            if result.get("state") == "finished":
                gap = rt.plan_gap(db, self.t)
                if gap in ("wait", "recorded", "review_question") and self.t.target.startswith("scope-v1:"):
                    from handoff import recorded
                    if recorded(db, self.t, result):
                        gap = None
                if gap or self.t.target != rt.current_target(db, self.t, self.local.verify):
                    result = dict(result, state="historical", reason=gap or "target_changed")
            if result.get("reason") in ("review_question", "wait", "reconcile"):
                plan, snap = _context(db, self.t)
                result = dict(result, gap=_gaps(rt.route(plan, snap), self.t.step))
            return result
        except (ValueError, KeyError, TypeError, RecursionError):
            return {"state": "reconcile"}

    def status(self, operation):
        if operation != self.t.operation:
            return {"state": "not_found"}
        with rt.transaction(self.path) as db:
            key = self.t.namespace, self.t.actor, operation
            if not _current(db, self.t) or not rt.available_task(db, key, expected=self.t):
                return {"state": "not_found"}
            receipt = rt.existing(db, key)
            return self._view(db, receipt) if receipt else {"state": "not_found"}

    def dispatch(self, operation):
        if operation != self.t.operation:
            return {"state": "not_found"}
        return self.wake()

    def wake(self):
        """Host invokes on an accepted change. Existing runtime revalidates at actual launch."""
        t = self.t
        key = t.namespace, t.actor, t.operation
        with rt.transaction(self.path) as db:
            if not rt.available_task(db, key, expected=t):
                return {"state": "not_found"}
            if not _current(db, t):
                return {"state": "held", "reason": "assignment"}
        result = self.local.dispatch(t.operation)
        with rt.transaction(self.path) as db:
            if not rt.available_task(db, key, expected=t):
                return {"state": "not_found"}
            if not _current(db, t):
                return {"state": "held", "reason": "assignment"}
            return self._view(db, result)

    def observe(self, *, expected_time, at, question, record):
        """Append one independently verified original. Never delete conflicts or refill allowances."""
        t = self.t
        with rt.transaction(self.path) as db:
            if not _current(db, t):
                raise ValueError("assignment no longer live")
            plan, snap = _context(db, t)
            if (type(at) is not int or type(expected_time) is not int or snap["as_of"] != expected_time
                    or at <= expected_time or question not in plan.get("questions", {})):
                raise ValueError("stale evidence event")
            q = plan["questions"][question]
            if (not isinstance(record, dict) or type(record.get("measured")) is not bool
                    or record.get("source") not in q["sources"] or record.get("current") is not True
                    or any(record.get(k) != q.get(k) for k in ("claim", "kind", "target", "measure"))):
                raise ValueError("wrong evidence scope")
            facts = snap.setdefault("inquiries", {}).setdefault(question, {})
            rows = facts.setdefault("records", [])
            # Resolve only an unread placeholder for this exact original. Preserve every contrary fact.
            rows[:] = [row for row in rows if not (
                row.get("measured") is None and row.get("current") is True
                and all(row.get(k) == record.get(k) for k in
                        ("locator", "source", "kind", "claim", "target", "measure", "counter")))]
            if record not in rows:
                rows.append(record)
            snap["as_of"] = at
            rt.route(plan, snap)  # Validate the entire ledger, including independent and opposing sources.
            db.execute("UPDATE plans SET snap=? WHERE ns=? AND run=?",
                       (json.dumps(snap), t.namespace, t.run))
        return self.wake()

    def switch(self, replacement, *, approved, observed, expires, expected_time, refresh):
        """Trusted host only. Delegate only an unstarted ticket with an explicit new authorization.
        refresh is the complete set of inquiry entries revalidated by the host for this destination.
        """
        t, n = self.t, replacement
        if (approved != observed or approved.key() != n.assignment or approved.epoch == self.route.epoch
                or n.actor == t.actor or type(expires) is not int or type(expected_time) is not int
                or replace(t, actor=n.actor, assignment=n.assignment) != n):
            raise ValueError("wrong handoff")
        binding = n.encode()
        with rt.transaction(self.path) as db:
            if not _current(db, t):
                raise ValueError("old route changed")
            started = db.execute("SELECT actor,op,state,code FROM launches WHERE ns=? AND reservation=?",
                                 (t.namespace, t.reservation)).fetchone()
            if started:
                if (started["actor"], started["op"]) != (t.actor, t.operation):
                    return dict(transfer=False, reason="reservation")
                return dict(transfer=False, receipt={k: started[k] for k in ("state", "code")})
            plan, snap = _context(db, t)
            if snap["as_of"] != expected_time:
                raise ValueError("stale handoff")
            # Discard route-specific assumptions unless explicitly re-observed by the host.
            # Do not alter another step's evidence behind its back or silently lose counterevidence.
            if (not isinstance(refresh, dict)
                    or json.dumps(refresh, sort_keys=True) != json.dumps(snap.get("inquiries", {}), sort_keys=True)):
                raise ValueError("publish revised evidence before transfer")
            rt.route(plan, snap)
            if not rt.now_ms() < expires <= db.execute(
                    "SELECT expires FROM live WHERE ns=? AND run=? AND step=?",
                    (t.namespace, t.run, t.step)).fetchone()[0]:
                raise ValueError("invalid lifetime")
            rt.insert_task(db, n, binding)
            db.execute("UPDATE live SET binding=?,expires=? WHERE ns=? AND run=? AND step=?",
                       (binding, expires, t.namespace, t.run, t.step))
        return {"transfer": True}
