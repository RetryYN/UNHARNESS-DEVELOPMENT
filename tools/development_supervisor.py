"""Supply GUI jobs from host-approved routes. No worker input or executable configuration."""
from dataclasses import dataclass
from typing import TYPE_CHECKING

import development as dev
from supervisor_plan import ci_route, plan

if TYPE_CHECKING:
    from gui_relay import Peer, Transfer


@dataclass(frozen=True)
class Incident:
    repository: str
    number: int
    base: str
    head: str
    workflow: str
    job: int


@dataclass(frozen=True)
class RunIncident:
    """A failed workflow attempt without a job. Never interpret a run ID as a job ID."""
    repository: str
    number: int
    base: str
    head: str
    workflow: str
    run: int
    attempt: int


@dataclass(frozen=True)
class Handoff:
    """Host approval and attestation of unused work for this exact assignment."""
    operation: str
    former: "Peer"
    successor: "Peer"
    transfer: "Transfer"
    expires: int


@dataclass(frozen=True)
class Permit:
    """Host-only authorization for one operation. Never rebind a Candidate to another task.

    routes pairs a bound gui_relay.Peer with a placement.Candidate for that exact task.
    Keep the catalog outside the worktree. The host still verifies current authority.
    """
    request: str
    run: str
    step: str
    question: str
    deadline: int
    routes: tuple
    remaining: str | None = None
    previous: str | None = None
    evidence: tuple = ()
    contributors: tuple | None = None
    review_plan: object = None
    required_by_route: dict | None = None
    incident: Incident | RunIncident | None = None
    handoff: Handoff | None = None


def _offer(data, key, step, grant, permit, now, *, allow_handoffs):
    from gui_relay import Brief
    live, order = data["live"][key], data["orders"][key]
    snap = live["snapshot"]
    dev.require(dev.whole(snap.get("origin_ms")) and snap["origin_ms"] <= now and not live.get("invalid_reason")
                and live["enabled"] and now < live["expires"] and dev.whole(permit.deadline) and now < permit.deadline,
                "no active receipt clock or authority")
    remaining = permit.remaining if permit.remaining is not None else step
    dev.require((key, snap["run"], step, grant["question"], grant.get("remaining", step), grant.get("previous"))
                == (permit.request, permit.run, permit.step, permit.question, remaining, permit.previous),
                "changed permission")
    dev.require(permit.routes, "no authorized route")
    task = permit.routes[0][1].task
    dev.require(task.operation == grant["operation"] and task.target == dev.target(order, live)
                and task.suite.stage == dev.stage(step) and step not in ("release", "monitor"),
                "wrong operation, stage or target")
    handoff = permit.handoff
    if handoff is not None:
        from gui_relay import Peer, Transfer
        dev.require(allow_handoffs and isinstance(handoff, Handoff) and isinstance(handoff.transfer, Transfer)
                    and isinstance(handoff.former, Peer) and isinstance(handoff.successor, Peer)
                    and all(dev.whole(peer.epoch) and peer.epoch for peer in (handoff.former, handoff.successor))
                    and handoff.operation == task.operation and handoff.former.actor != handoff.successor.actor
                    and dev.whole(handoff.expires) and now < handoff.expires
                    and dev.whole(handoff.transfer.generation) and handoff.transfer.generation > 0
                    and handoff.transfer.remaining == remaining, "wrong handoff")
    if step in dev.INDEPENDENT:
        dev.require(permit.contributors, "unknown contributors")
    incident = permit.incident
    if incident is not None:
        dev.require(step == "scope" and isinstance(incident, (Incident, RunIncident))
                    and task.target == incident.head, "CI can only request investigation of this head")
        signal = ci_route(incident.repository, incident.number, incident.base, incident.head)
        dev.require(signal["action"] == "investigate", "missing or changed failure")
        if isinstance(incident, RunIncident):
            actual = signal.get("runs", {}).get(incident.workflow)
            expected = {"id": incident.run, "attempt": incident.attempt}
            dev.require(isinstance(actual, dict) and actual == expected
                        and all(type(v) is int and v > 0 for v in (*expected.values(), *actual.values()))
                        and incident.workflow not in signal["jobs"], "missing or changed run failure")
        else:
            actual = signal["jobs"].get(incident.workflow)
            dev.require(type(incident.job) is int and incident.job > 0
                        and type(actual) is int and actual == incident.job
                        and incident.workflow not in signal.get("runs", {}), "missing or changed failure")
    candidates = []
    for peer, candidate in permit.routes:
        dev.require(candidate.task == task and dev.whole(peer.epoch), "mixed tasks or invalid connection")
        if handoff is not None and peer != handoff.successor:
            continue
        actual = data["_peers"].get(peer.actor)
        if (actual and peer.actor in grant["workers"] and actual["epoch"] == peer.epoch
                and actual["channel"] == "gui" and actual["expires"] > now
                and candidate.approved_until > now
                and candidate.route.key() == actual["route"]):
            candidates.append(candidate)
    dev.require(candidates, "no current approved route")
    brief = Brief(key, order["reference"], remaining, permit.run, permit.question,
                  min(permit.deadline, live["expires"]), permit.evidence, permit.previous)
    offer = dict(task=task, brief=brief, candidates=candidates, contributors=permit.contributors,
                 review_plan=permit.review_plan, required_by_route=permit.required_by_route)
    if handoff is not None:
        offer["switch"] = handoff.transfer
    return offer


def offers(host, permits, *, allow_handoffs=False):
    """Join grants with the separate host catalog. Leave readiness and placement to dispatch."""
    data, now = dev.snapshot(host), host.clock()
    result = {}
    for key, step, grant in dev.granted(data):
        operation = grant.get("operation")
        if not dev.text(operation) or operation not in permits:
            continue
        if operation in result:
            result[operation] = "ambiguous operation"
            continue
        try:
            result[operation] = _offer(data, key, step, grant, permits[operation], now,
                                       allow_handoffs=allow_handoffs)
        except dev.INVALID:
            result[operation] = "reconcile host permission"
    return result


def serve(host, source, permits, stop, *, interval):
    """Run on the trusted host. The catalog maps operation IDs to immutable Permits.

    Reopen the same ledger with a booking-time check, preserving the host verifier.
    Sessions, confirmation and receipt stay with the original host. A transfer
    needs a host-attested Handoff even if the former route is disconnected.
    """
    from gui_relay import Supervisor
    issued = {}

    def supply():
        issued.clear()
        issued.update(permits)
        return offers(host, issued, allow_handoffs=True)

    def verify(job):
        # A connection or authorization can change between plan selection and booking.
        op = job["operation"]
        permit = issued.get(op)
        if (permit is None or job["process_step"] != permit.step or not host.verify(job)
                or permits.get(op) is not permit):
            return False
        handoff = permit.handoff
        actor_epoch = job["actor"], job["epoch"]
        if handoff is None:
            if job["generation"] != 1:
                return False
        else:
            if handoff.operation != op or host.clock() >= handoff.expires:
                return False
            previous = handoff.transfer.generation
            # schedule() already locked and matched the latest unstarted generation.
            # The former assignment may be absent from the current route catalog.
            if job["generation"] == previous:
                return actor_epoch == (handoff.former.actor, handoff.former.epoch) and "run" not in job
            if (job["generation"] != previous + 1 or host.clock() >= job["expires"]
                    or actor_epoch != (handoff.successor.actor, handoff.successor.epoch)):
                return False
        return any((peer.actor, peer.epoch, candidate.route.key()) == (*actor_epoch, job["route"])
                   for peer, candidate in permit.routes)

    scheduler = Supervisor(host.ledger, *host.ids, verify=verify, clock=host.clock)
    dev.require(scheduler.development_path() == host.development_path(), "changed host control")
    for result in dev.serve(scheduler, source, supply, stop, interval=interval):
        # A new projection after bookings. Roadmap proposals can never populate permits.
        try:
            control = dev.read(host.development_path())
            free = [actor for actor in control["free"] if actor not in result.get("assigned", {})]
            projection = plan(control["board"], free)
        except dev.INVALID:
            projection = {"outcome": "unavailable"}
        yield dict(result, roadmap=projection)
