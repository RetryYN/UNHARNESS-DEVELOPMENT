"""Local three-change rehearsal. Host inputs only. No publication, retries or merge."""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from pathlib import Path

from review_records import unique
from development import independent, require


@dataclass(frozen=True)
class Change:
    build: object
    review: object
    brief: object
    writers: tuple
    reviewers: tuple


@dataclass(frozen=True)
class Result:
    # Host observations, not self-reported worker identity or cost.
    identity: tuple
    usage: dict
    stdout: bytes
    artifact: bytes
    blind: bool = False


class Rehearsal:
    """Use a fresh directory and an isolated relay. A stopped trial is never resumed."""

    def __init__(self, folder, source, sessions, permit, invoke, verify):
        self.folder = Path(folder)
        self.source = source
        self.host = source.host
        self.sessions = sessions
        self.permit = permit
        self.invoke = invoke
        self.verify = verify

    def record(self, event, **fields):
        row = dict(event=event, step=self.step, operation=self.operation,
                   at=self.host.clock(), **fields)
        line = json.dumps(row, sort_keys=True) + "\n"
        with self.log.open("a", encoding="utf-8", newline="") as stream:
            stream.write(line)
        self.history += line
        require(self.log.read_text(encoding="utf-8") == self.history, "journal changed")

    def check(self):
        require(self.permit(self.operation, self.step) is True, "permission missing")
        require(self.log.read_text(encoding="utf-8") == self.history, "journal changed")
        for digest in self.proofs:
            require(sha256((self.folder / digest).read_bytes()).hexdigest() == digest, "artifact changed")
        require(self.host.clock() < self.deadline, "expired")

    def work(self, change, attempt, target, previous, authors, *, review=False):
        from placement import ReviewPlan
        template = change.review if review else change.build
        role = "review" if review else "build"
        self.operation = f"{template.operation}-{attempt}"
        task = replace(template, operation=self.operation, target=target)
        brief = replace(change.brief, remaining=self.operation, previous=previous)
        candidates = change.reviewers if review else change.writers
        self.step = "dispatch"
        self.check()
        estimate = replace(change.review, target=target)
        plan = None if review else ReviewPlan(estimate, tuple(replace(c, task=estimate)
                                                             for c in change.reviewers), {}, authors)
        result = self.host.schedule(self.source.peer, brief, task,
                                    [replace(c, task=task) for c in candidates],
                                    contributors=authors if review else None, review_plan=plan)
        require(result["state"] == "reserved", "not a new assignment")
        job = self.host.status(self.operation)
        generation = job["generation"]
        identity = (job["actor"], job["family"])
        if review:
            require(independent(*identity, authors), "related reviewer")
        session = self.sessions[job["actor"]]
        notice, = [m for m in session.listen() if m["operation"] == self.operation
                   and m["kind"] == "request" and m["generation"] == generation]
        self.check()
        session.ack(notice["seq"])
        self.step = role
        self.check()
        start = session.start(self.operation, generation, target, brief.question)
        require(start["start"] is True, "already started")
        request = dict(operation=self.operation, generation=generation, run=start["run"],
                       role=role, target=target, previous=previous, request=brief.request,
                       prior_proof=self.host.status(previous)['submission'] if previous else None)
        self.record("launch_intent", binding=request, identity=identity)
        self.check()
        result = self.invoke(identity, request.copy())
        self.check()
        require(isinstance(result, Result) and result.identity == identity, "missing or wrong response")
        proof = sha256(result.artifact).hexdigest()
        answer = json.loads(result.stdout, object_pairs_hook=unique)
        decision, head = answer["decision"], answer["head"]
        require(type(answer["binding"]["generation"]) is int and answer["binding"] == request
                and answer["proof"] == proof, "stale or corrupt result")
        if review:
            require(decision in ("pass", "fail") and head == target and result.blind is True,
                    "invalid review")
        else:
            require(decision == "done" and isinstance(head, str) and head.strip() and head != target,
                    "missing change")
        require(self.verify(request.copy(), head, decision, result.artifact) is True, "unverified artifact")
        with (self.folder / proof).open("xb") as artifact:
            artifact.write(result.artifact)
        self.proofs.add(proof)
        self.step = "receive"
        self.check()
        run = start["run"]
        require(session.report(self.operation, generation, run, decision, proof) == "submitted", "not submitted")
        self.check()
        self.host.confirm(self.operation, generation, target=target, run=run, evidence=proof,
                          actuals=result.usage, observed=identity, decision=decision,
                          contributors=authors if review else None, blind=result.blind)
        self.check()
        require(self.source.receive(self.operation, generation, run, proof) == decision, "receipt mismatch")
        final = self.host.status(self.operation)
        require((final["generation"], final["phase"], final["run"], final["submission"], final["decision"])
                == (generation, "received", run, proof, decision), "unconfirmed receipt")
        self.check()
        self.record("received", head=head, decision=decision, proof=proof)
        return head, identity, decision

    def run(self, changes):
        changes = tuple(changes)
        require(len(changes) == len({c.brief.request for c in changes}) == 3, "need three changes")
        require(len({t.operation for c in changes for t in (c.build, c.review)}) == 6,
                "duplicate operation")
        require(all(c.build.suite.stage == "implementation" and c.build.purpose == "work"
                    and c.review.purpose == "review" for c in changes),
                "wrong roles")
        self.folder.mkdir()
        self.log = self.folder / "events.jsonl"
        self.log.touch(exist_ok=False)
        self.history = ""
        self.proofs = set()
        accepted = {}
        self.step, self.operation = "plan", None
        try:
            for change in changes:
                previous, authors, target = None, (), change.build.target
                self.deadline = change.brief.deadline
                for attempt in (1, 2):
                    head, writer, _ = self.work(change, attempt, target, previous, authors)
                    authors += (writer,)
                    _, _, decision = self.work(change, attempt, head, self.operation, authors, review=True)
                    if decision == "pass":
                        self.check()
                        self.record("local_accept", request=change.brief.request, head=head)
                        accepted[change.brief.request] = head
                        break
                    previous, target = self.operation, head
                else:
                    self.record("rejected")
                    return "rejected", accepted
        except Exception as exc:
            # Keep a separate marker even when the journal itself is unreadable.
            with (self.folder / "uncertain.json").open("x", encoding="utf-8") as marker:
                json.dump(dict(operation=self.operation, step=self.step, reason=type(exc).__name__), marker)
            return "uncertain", accepted
        return "local_only", accepted
