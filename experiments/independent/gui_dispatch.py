"""Bounded host driver. Uses the existing supervisor, never starts a worker on its own."""
from dataclasses import dataclass, replace
import unicodedata

from gui_delivery import Permit, digest, exchange, receipt
from gui_mail import ref


@dataclass(frozen=True)
class Assignment:
    # Both messages, their scope and the response shape are chosen by the trusted host.
    notice: Permit
    invitation: str
    question: str
    request: str
    approved_request: str
    required_lines: tuple[str, ...]
    partial: bool = False


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _declaration(line):
    # A second declaration can invalidate a decision but can never supply it.
    # Ignore display punctuation and width. Japanese suffixes need no word boundary.
    normalized = unicodedata.normalize("NFKC", line).casefold()
    return "".join(c for c in normalized if c.isalnum()).startswith(("verdictpass", "verdictfail"))


async def _collect(session, endpoint, permit, text, save, *, recover=False):
    previous = receipt(session, permit)
    _require(not recover or previous, "reconcile the existing execution before dispatch")
    answer = await exchange(session, permit, text, endpoint, observe_only=previous is not None)
    key = digest(answer.text)
    # The application owns the evidence store. A crash here leaves an observable
    # receipt; never redeliver to compensate for a missing local artifact.
    _require(save(key, answer) is True, "unverified response artifact")
    return key, answer


async def acknowledge(session, endpoint, permit, text, save):
    """Deliver one approved control note. An ACK is distinct from the work result."""
    _require(permit.purpose in ("notice", "result", "received", "handoff-result",
                                "handoff", "renewal-required")
             and "ACK" in permit.required_lines, "expected acknowledgment")
    key, reply = await _collect(session, endpoint, permit, text, save)
    _require(reply.text.strip().partition("\n")[2].split()[:1] == ["ACK"], "missing ACK")
    if permit.purpose != "handoff-result":
        session.ack(int(permit.anchor))
    return key


async def dispatch(session, endpoint, plan, *, save):
    """Wake, collect an ACK, start once, persist a response and submit its reference.

    Approval, stopping, accounting and final acceptance remain with the supervisor.
    Reentry after an uncertain send uses the previous attempt's observation path.
    """
    notice = plan.notice
    args = (notice.operation, notice.generation)
    job = session.view(*args)
    _require(notice.purpose == "notice" and "ACK" in notice.required_lines
             and job["actor"] == notice.actor == session.peer.actor
             and notice.target == job["target"] and job["brief"]["question"] == plan.question
             and digest(plan.invitation) == notice.approved_text
             and plan.request.strip() and len(plan.request) <= 12000
             and digest(plan.request) == plan.approved_request and callable(save)
             and isinstance(plan.required_lines, tuple) and plan.required_lines
             and all(ref(k) and k != "ACK" for k in plan.required_lines)
             and (job["purpose"] != "review" or "VERDICT" in plan.required_lines)
             and type(plan.partial) is bool and (not plan.partial or job["purpose"] == "work"),
             "unapproved text assignment")
    if job["phase"] in ("submitted", "confirmed", "received", "stopped"):
        return job["phase"]
    # A verified control ACK does not make the observer a task transport.
    # Check this before consuming the only start, including after a reconnect.
    _require(not getattr(endpoint, "control_only", False), "control-only receiver")
    if job["phase"] == "offered":
        await acknowledge(session, endpoint, notice, plan.invitation, save)
        job = session.view(*args)
    _require(job["phase"] in ("acknowledged", "started"), "not an active assignment")
    proof = receipt(session, notice)
    _require(proof and proof["answered"] is not None and endpoint.destination == notice.destination and
             (job["phase"] == "started" or (session.peer.epoch == notice.epoch
              and session.host.clock() < notice.until)), "unverified invitation")
    start = session.start(*args, notice.target, plan.question)
    kind = "review" if job["purpose"] == "review" else ("progress" if plan.partial else "done")
    # Bind how this response may be reported before the first send. The journal
    # rejects a different kind even after the answer was saved but not submitted.
    permit = replace(notice, purpose="task", anchor=start["run"], report_kind=kind,
                     approved_text=plan.approved_request, required_lines=plan.required_lines)
    key, reply = await _collect(session, endpoint, permit, plan.request, save, recover=not start["start"])
    if kind == "review":
        lines = reply.text.strip().splitlines()
        choices = ("VERDICT PASS", "VERDICT FAIL")
        _require(len(lines) >= 2 and lines[1].strip() in choices
                 and not any(_declaration(line) for line in lines[2:]),
                 "missing or ambiguous reviewer decision")
        kind = lines[1].split()[1].lower()
    return session.report(*args, start["run"], kind, key)
