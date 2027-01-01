"""Write the GUI work ledger as input for uncode/view.mjs. Host only: reads the ledger, never changes it.

    python -B unharness/uncode_snapshot.py LEDGER OUTPUT TENANT CONTRACT PROJECT... --environment NAME
        [--pending PROJECT RECORD]... [--viewer NAME]

RECORD is a record of tools/pending_decision.py. It is only read too, and names no project, so the caller does.
Whatever the ledger does not establish is null. On any failure nothing is written and the exit code is not 0.
"""
import argparse
from contextlib import closing
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from gui_mail import ref
from gui_relay import _encode, _expect, _load, _open, _released, _resume, _UNSTARTED
from runtime import now_ms

STATE = {"prepared": "queued", "offered": "queued", "acknowledged": "assigned", "started": "running",
         "submitted": "reconciling", "confirmed": "completed", "received": "completed"}
TIMES = "issued", "sent", "acknowledged", "started", "submitted", "confirmed", "received", "stopped", "expired"


def _iso(ms, now):
    _expect(type(ms) is int and 0 <= ms <= now, "recorded time is later than the clock")
    return (datetime(1970, 1, 1) + timedelta(milliseconds=ms)).isoformat(timespec="milliseconds") + "Z"


def _check_times(job, now):
    """Under a clock behind the ledger, work that is still open would read as expired."""
    grants = [grant.get(k) for grant in job.get("receipt_delegations", []) for k in ("granted", "revoked")]
    for at in (*(job.get(k) for k in TIMES), *grants):
        if at is not None:
            _iso(at, now)


def _line(jobs):
    """Every version of one request from first to newest, or nothing unless the ledger proves that order."""
    after = {}
    for job in jobs:
        if job["purpose"] != "work":
            continue
        output = (job.get("stop") or {}).get("checkpoint", job.get("output_head"))
        # In a development process only a build makes a version. Other work does not say what it made.
        if not output and job.get("process_step", "build") == "build" and job["phase"] in (
                "submitted", "confirmed", "received"):
            return []
        if output and output != job["target"] and after.setdefault(job["target"], output) != output:
            return []  # Two results of one version: neither is known to be the newest.
    versions = {job["target"] for job in jobs} | set(after.values())
    first = versions - set(after.values())
    if not after or len(first) != 1:
        return []
    line = [*first]
    while line[-1] in after and len(line) < len(versions):
        line.append(after[line[-1]])
    # A version outside the line, for example in a cycle or known only from a review, leaves the newest unknown.
    return line if set(line) == versions and line[-1] not in after else []


def _version(line, head):
    """A version and where its line began, so that every version of a request has the same base."""
    return dict(base=line[0], head=head) if head in line else None


def _next(job, late, leased, now):
    """Who has to act on this operation. null if the ledger names nobody, unassigned only if nobody can act."""
    phase = job["phase"]
    name = None
    if late or phase in ("submitted", "received"):
        return None  # The host has to check, or the next step is decided outside this ledger.
    if phase in ("offered", "acknowledged", "started"):
        name = job["actor"]
    elif phase == "prepared":
        name = job["source"]
    elif phase == "confirmed":
        name = job["source"]
        if job.get("receipt_delegations"):
            last = job["receipt_delegations"][-1]
            recipient = last["grant"]["recipient"]
            # Only the delegated connection can receive. A later connection of the same worker cannot.
            usable = "revoked" not in last and now < last["grant"]["expires"] and leased(recipient)
            name = recipient["actor"] if usable else None
    elif phase == "stopped" and (job.get("successor") or _released(job)):
        return None  # A successor has its own row, and a withdrawn result leaves no remainder.
    return dict(assigned=True, name=name) if name else dict(assigned=False)


def _acceptance(job, line, now):
    if job["phase"] != "received":
        return dict(recorded=False)
    review = job["purpose"] == "review"
    version = _version(line, job["target"] if review else job.get("output_head"))
    # A receipt that names no version cannot be compared with the current one.
    return version and dict(version, recorded=True, verdict=job["decision"] if review else None,
                            at=_iso(job["received"], now))


def _row(job, project, environment, line, leased, now):
    phase = job["phase"]
    _expect(phase in (*STATE, "stopped", "expired"), "unknown phase")
    _check_times(job, now)
    late = phase in _UNSTARTED and not _open(job, now)
    revision = _version(line, line[-1]) if line else None
    acceptance = _acceptance(job, line, now)
    # The page shows a verdict as one on the newest version, unless the acceptance beside it says otherwise.
    judged = revision and job["purpose"] == "review" and (
        job["target"] == revision["head"] or acceptance and acceptance["recorded"])
    stop = None
    if phase == "stopped":
        stop = dict(reason=job["stop"]["reason"], resume=_resume(job, now), confirmed=True)
    elif late:
        stop = dict(reason="expired-unsettled", resume=None)
    return dict(
        project=project, environment=environment, session=f"{project} {job['operation']}", run=job.get("run"),
        title=job["operation"], worker=None if phase == "expired" else job["actor"], model=None,
        state="reconciling" if late else STATE.get(phase, phase),
        verdict=job.get("decision") if judged else None,
        # Like Supervisor.holds: after submission the record no longer depends on the worker's connection.
        connection="connected" if leased(job) or phase not in (*_UNSTARTED, "started") else "disconnected",
        # The ledger itself decides every phase except a run in progress, last seen when it started.
        observed_at=_iso(job["started"] if phase == "started" else now, now),
        question=None, stop=stop, revision=revision and dict(revision, files=None), usage=None, origin=None,
        reply_to=None, next=_next(job, late, leased, now), acceptance=acceptance)


def _read(db, scope, project, environment, now):
    _expect(db.execute("SELECT 1 FROM gui_peers WHERE scope=?", (scope,)).fetchone(),
            "no record for a requested project")
    for at, in db.execute("SELECT max(acknowledged) FROM gui_mail WHERE scope=?", (scope,)):
        if at is not None:
            _iso(at, now)
    operations = db.execute("SELECT DISTINCT operation FROM gui_jobs WHERE scope=? ORDER BY operation", (scope,))
    jobs = [_load(db, scope, op) for op, in operations.fetchall()]
    peers = {(r["actor"], r["epoch"]): r["expires"] for r in
             db.execute("SELECT actor,epoch,expires FROM gui_peers WHERE scope=?", (scope,))}
    requests = {}
    for job in jobs:
        requests.setdefault(job["brief"]["request"], []).append(job)
    lines = {key: _line(group) for key, group in requests.items()}
    leased = lambda peer: now < peers.get((peer["actor"], peer["epoch"]), 0)
    return [_row(job, project, environment, lines[job["brief"]["request"]], leased, now) for job in jobs]


def _check_files(path):
    """Even a read-only connection leaves two new files beside a closed WAL ledger."""
    with path.open("rb") as stream:
        wal = stream.read(20)[18:] == b"\2\2"
    _expect(not wal or all(os.path.lexists(f"{path}-{name}") for name in ("wal", "shm")),
            "closed WAL ledger is not supported")


def _plain(value):
    """The page refuses text with space around it, which the record allows."""
    return re.sub(r"^[\s\ufeff]+|[\s\ufeff]+$", "", value) or json.dumps(value)


def _pending(pending, projects):
    """What each record holds, by project. Read before the clock, so that nothing in it can be later."""
    _expect(isinstance(pending, (list, tuple)) and all(isinstance(pair, (list, tuple)) and len(pair) == 2
            and isinstance(pair[0], str) for pair in pending), "expected a project and its record for each")
    if not pending:
        return []
    names, paths = zip(*((name, Path(path).resolve()) for name, path in pending))
    # Without the names: a record of another project must leave no trace.
    _expect(set(names) <= set(projects), "pending record for a project that was not requested")
    _expect(len(set(names)) == len(names) == len(set(paths)), "expected one pending record for each project")
    tools = str(Path(__file__).resolve().parents[1] / "tools")
    if tools not in sys.path:
        sys.path.append(tools)
    from pending_decision import person, RESUME, standing
    return [(name, *standing(path), person, RESUME) for name, path in zip(names, paths)]


def _asked(row, project, environment, viewer, observed, person, resume):
    """A held operation has its own row. Nothing recorded ties it to an operation of the ledger."""
    known, operation = row["unclear"] is None, row["operation"]
    who = known and (viewer if viewer and person(viewer) == person(row["decider"]) else row["decider"])
    return dict(
        # No operation of the ledger has a space or a quote, so the two never share a session.
        project=project, environment=environment, session=f"{project} pending {json.dumps(operation)}", run=None,
        title=_plain(operation), worker=None, model=None, state="waiting_reply" if known else None, verdict=None,
        # The record itself says what was asked. It depends on no worker's connection.
        connection="connected", observed_at=observed,
        question=dict(open=True, id=_plain(f"{operation} {row['number']}"), text=_plain(row["question"]),
                      version=_plain(" ".join(f"{k}={v}" for k, v in row["target"].items()))) if known else None,
        stop=dict(reason=_plain(row["grounds"]), resume=_plain(row["release"])) if known else
        dict(reason=row["unclear"], resume=resume[row["unclear"]]),
        revision=None, usage=None, origin=None, reply_to=who or None,
        next=dict(assigned=True, name=who) if known else None, acceptance=None)


def snapshot(path, tenant, contract, projects, environment, *, pending=(), viewer=None, stale=900, clock=now_ms):
    """Only the named projects of one contract are queried, so nothing else can reach the output or an error."""
    path = Path(path).resolve()
    _expect(isinstance(projects, (list, tuple)) and projects and len(set(projects)) == len(projects),
            "expected distinct projects")
    _expect(isinstance(environment, str) and environment and environment == environment.strip(),
            "expected an environment name")
    _check_files(path)
    _expect(viewer is None or isinstance(viewer, str) and viewer and viewer == viewer.strip()
            and viewer.isprintable(), "expected a viewer name")
    held = _pending(pending, projects)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")  # Every project comes from the same state of the ledger.
        # Checking the pair would open the second ledger for writing.
        _expect(not os.path.lexists(f"{path}.watch") and not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='watch_pair'").fetchone(), "paired ledger is not supported")
        now = clock()  # That read holds off writers, so no later record can appear below.
        sessions = [row for project in projects for row in
                    _read(db, _encode([ref(v) for v in (tenant, contract, project)]), project, environment, now)]
    for project, checked, latest, rows, *rules in held:
        if latest is not None:
            _iso(latest, now)
        observed = None if checked is None else _iso(checked, now)
        sessions += [_asked(row, project, environment, viewer, observed, *rules) for row in rows]
    return dict(contract=contract, scope=dict(contract=contract, projects=list(projects)), now=_iso(now, now),
                stale_after_seconds=stale, viewer=viewer, sessions=sessions)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("ledger", type=Path)
    parser.add_argument("output", type=Path, help="new file, an existing one is never replaced")
    parser.add_argument("tenant")
    parser.add_argument("contract")
    parser.add_argument("projects", nargs="+", metavar="project")
    parser.add_argument("--environment", required=True, help="name of this ledger's environment on the page")
    parser.add_argument("--pending", nargs=2, action="append", default=[], metavar=("PROJECT", "RECORD"),
                        help="record of questions to a person, and the requested project it belongs to")
    parser.add_argument("--viewer", help="who looks at the page, by the name that the record gives a decider")
    args = parser.parse_args(argv)
    try:
        data = json.dumps(snapshot(args.ledger, args.tenant, args.contract, args.projects, args.environment,
                                   pending=args.pending, viewer=args.viewer))
        stream = args.output.open("x", encoding="utf-8")
        try:
            with stream:
                stream.write(data)
        except BaseException:
            args.output.unlink()  # Created just above. A cut file must not pass for a list.
            raise
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, ImportError,
            RecursionError) as error:
        # Never repeat a stored value. Only messages raised here or by the relay are fixed text.
        print("snapshot not written:", error if type(error) is ValueError else type(error).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
