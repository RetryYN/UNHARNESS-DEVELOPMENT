"""Offline PR reconciliation. Notifications only schedule a fresh authoritative read."""
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from subprocess import SubprocessError
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from experiments.decision_flow.compare import ci
from inbox import Inbox, Notice


@dataclass(frozen=True)
class Record:
    kind: str
    id: str
    head: str
    author: str
    recipient: str | None
    at: int
    reply: str | None = None
    verdict: str | None = None


@dataclass(frozen=True)
class Delivery:
    pr: tuple[str, int]
    cursor: int
    body: Record


@dataclass(frozen=True)
class Snapshot:
    pr: tuple[str, int]
    head: str
    records: tuple[Record, ...]
    runs: tuple[dict, ...]
    complete: bool = True


@dataclass(frozen=True)
class View:
    stage: str
    head: str | None = None
    records: tuple[Record, ...] = ()
    ci: dict | None = None


def index(notices):
    feed = Inbox("single PR and head")
    for cursor, notice in enumerate(notices):
        feed.push(feed.scope, cursor, notice)
    return feed.snapshot()


def checks(snapshot):
    # Run IDs are unique in this archive. Never merge attempts by workflow name.
    runs = {}
    for row in snapshot.runs:
        if (row["group"] != f"pr-{snapshot.pr[1]}" or row["event"] != "pull_request"
                or runs.setdefault(row["id"], row) != row):
            raise ValueError("ambiguous run")
    selected = [r for r in runs.values() if r["sha"] == snapshot.head]
    for r in selected:
        # Only conclusions represented in the pinned archive are supported.
        if r["result"] not in ("success", "failure", "cancelled"):
            raise ValueError("missing terminal result")
        queued = datetime.fromisoformat(r["queued"])
        finished = datetime.fromisoformat(r["finished"])
        if not queued <= finished <= datetime.fromisoformat(r.get("updated", r["finished"])):
            raise ValueError("inconsistent run times")
    # A single complete run row establishes enqueue before termination even at
    # second precision. These logical ticks apply only to the CI projection.
    events = (replace(e, at=2 * e.at + int(e.author == "run")) for e in ci(None, selected))
    answers = index(sorted(events, key=lambda e: e.at))
    results = {}
    for r in selected:
        key = "/".join((r["group"], r["workflow"], r["sha"], r["id"],
                        str(r.get("attempt", "unrecorded"))))
        if answers[key, "run"] != ("final/" + key + "/" + r["result"],):
            raise ValueError("unverified run terminal")
        results[r["id"]] = r["result"]
    return results


def project(pr, snapshot):
    if (not isinstance(snapshot, Snapshot) or snapshot.complete is not True
            or snapshot.pr != pr or not isinstance(snapshot.head, str)
            or not snapshot.head.strip() or snapshot.head != snapshot.head.strip()):
        raise ValueError("missing complete snapshot")
    results = checks(snapshot)
    rows = {}
    for r in snapshot.records:
        if not isinstance(r, Record) or rows.setdefault(r.id, r) != r:
            raise ValueError("conflicting original")
    current = sorted((r for r in rows.values() if r.head == snapshot.head), key=lambda r: r.at)
    answers = index(Notice(r.id, r.at, r.author, (r.recipient,) if r.recipient else (),
                           (r.reply,) if r.reply else ()) for r in current)
    requests = [r for r in current if r.kind == "request"]
    if not current:
        return View("pending", snapshot.head, (), results)
    if len(requests) != 1:
        raise ValueError("expected one request per head")
    request, = requests
    chain = [request]
    stage = "requested"
    for kind in ("review", "receipt"):
        parent = chain[-1]
        matches = [rows[k] for k in answers[parent.id, parent.recipient] if rows[k].kind == kind]
        if not matches:
            break
        if len(matches) != 1:
            raise ValueError("ambiguous reply")
        reply, = matches
        if kind == "review":
            if reply.recipient != request.author or reply.verdict not in ("APPROVED", "CHANGES_REQUESTED"):
                raise ValueError("unbound review")
            if reply.verdict == "CHANGES_REQUESTED":
                chain.append(reply)
                stage = "changes-requested"
                break
            stage = "reviewed"
        else:
            stage = "received"
        chain.append(reply)
    # An unmatched denial, receipt or extra candidate cannot be silently lost.
    if len(chain) != len(current):
        raise ValueError("unbound current record")
    return View(stage, snapshot.head, tuple(chain), results)


def rebuild(watched, deliveries, read, *, due=()):
    """Replace these PR views, including holds. Never append counts or trust payloads."""
    dirty = set(due)
    dirty.update(event.pr for event in deliveries)
    views = {}
    for pr in set(watched) & dirty:
        try:
            views[pr] = project(pr, read(pr))
        except (OSError, ValueError, TypeError, KeyError, RuntimeError, SubprocessError):
            views[pr] = View("held")
    return views
