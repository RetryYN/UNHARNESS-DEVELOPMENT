"""Write the GUI work ledger as input for uncode/view.mjs. Host only: reads the ledger, never changes it.

    python -B unharness/uncode_snapshot.py LEDGER OUTPUT TENANT CONTRACT PROJECT... --environment NAME

Whatever the ledger does not establish is null. One unreadable assignment is a row of its own, with nothing but its
operation and the reason. On any other failure nothing is written and the exit code is not 0.
"""
import argparse
from contextlib import closing, suppress
from datetime import datetime, timedelta
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import NamedTemporaryFile
from time import monotonic, sleep

from allowance import count
from gui_mail import ref
from gui_relay import Brief, ReceiptDelegation, _encode, _expect, _load, _open, _released, _resume, _UNSTARTED
from ledger_copy import check_output
from placement import _identity
from runtime import now_ms

STATE = {"prepared": "queued", "offered": "queued", "acknowledged": "assigned", "started": "running",
         "submitted": "reconciling", "confirmed": "completed", "received": "completed"}
JOURNAL = bytes.fromhex("d9d505f920a163d7")  # Without this header string SQLite ignores a rollback journal.
TIMES = "issued", "sent", "acknowledged", "started", "submitted", "confirmed", "received", "stopped", "expired"

DAMAGED = ValueError, TypeError, KeyError, AttributeError, RecursionError  # In one record. Never a database error.


def _iso(ms, now):
    _expect(type(ms) is int and 0 <= ms <= now, "recorded time is later than the clock")
    return (datetime(1970, 1, 1) + timedelta(milliseconds=ms)).isoformat(timespec="milliseconds") + "Z"


def _times(job):
    yield from (job.get(k) for k in TIMES)
    for grant in job.get("receipt_delegations", []):
        yield from (grant.get(k) for k in ("granted", "revoked"))


def _check_times(data, now):
    """Under a clock behind the ledger, work that is still open would read as expired.

    That concerns every row, so each time that can be read counts, even in a damaged or earlier assignment.
    What cannot be read proves nothing about the clock. It is left to the row of its own assignment.
    """
    late = False
    with suppress(*DAMAGED):
        late = any(count(at) and at > now for at in _times(json.loads(data)))
    _expect(not late, "recorded time is later than the clock")


def _check_whole(job):
    """What the relay needs from unfinished work, also where the page does not show it. The host has to reconcile it."""
    brief, phase, results = Brief(**job["brief"]), job["phase"], ("run", "submission", "report", "decision")
    needed = results[:dict(started=1, submitted=3, confirmed=4).get(phase, 0)]
    names = [brief.request, brief.reference, brief.remaining, brief.scope, brief.question, *brief.evidence]
    names += (job[k] for k in ("source", "actor", "family", "target", *needed))
    names += (job[k] for k in results if k in job)
    if phase == "stopped":
        names += (job["stop"][k] for k in ("reason", "evidence", "checkpoint", "remaining"))
    times, grants = [job["epoch"], job["issued"], job["expires"], brief.deadline], job.get("receipt_delegations", [])
    for entry in grants:
        names.append(ReceiptDelegation.from_record(entry["grant"]).recipient.actor)
        times.append(entry["granted"])
    _expect(all(map(ref, names)) and all(map(count, times))
            and all(isinstance(job[k], str) for k in ("channel", "route", "booking", "purpose", "stage", "fixed"))
            and isinstance(grants, list) and isinstance(job["writers"], list)
            and all(_identity(tuple(pair)) for pair in job["writers"]), "incomplete assignment")


def _row(job, project, environment, connected, now, seals):
    phase = job["phase"]
    _expect(phase in (*STATE, "stopped", "expired"), "unknown phase")
    _expect(all(at is None or count(at) for at in _times(job)), "invalid time")
    for name in (job["actor"], *([job["run"]] if "run" in job else [])):
        ref(name)  # The page refuses the whole list for one value that is no text.
    if not (phase in ("received", "expired") or job.get("successor") or _released(job)):
        _check_whole(job)
    late = phase in _UNSTARTED and (not _open(job, now) or "expires" in seals)
    stop = None
    if phase == "stopped":
        stop = dict(reason=job["stop"]["reason"], resume=_resume(job, now), confirmed=True)
    elif late:
        stop = dict(reason="expired-unsettled", resume=None)
    return dict(
        project=project, environment=environment, session=f"{project} {job['operation']}", run=job.get("run"),
        title=job["operation"], worker=None if phase == "expired" else job["actor"], model=None,
        state="reconciling" if late else STATE.get(phase, phase),
        # The ledger holds neither the order in force nor the newest version, so a verdict could belong to an old one.
        verdict=None, revision=None, acceptance=None if phase == "received" else dict(recorded=False),
        # The connection that has this assignment. Its recorded end counts even if the clock goes back.
        connection="disconnected" if "worker" in seals else
        {True: "connected", False: "disconnected", None: None}[connected(job["actor"], job["epoch"])],
        # The ledger itself decides every phase except a run in progress, last seen when it started.
        observed_at=_iso(job["started"] if phase == "started" else now, now),
        question=None, stop=stop, usage=None, origin=None,
        # Each operation checks evidence, authority and limits again, and the host can switch or delegate work.
        # So the ledger proves neither that somebody can act next nor that nobody can.
        reply_to=None, next=None)


def _is_ref(value):
    with suppress(ValueError):
        return bool(ref(value))
    return False


def _unreadable(operation, project, environment):
    return dict(
        project=project, environment=environment, session=f"{project} {operation}", title=operation,
        # The relay names the same reason to its host.
        stop=dict(reason="unreadable: reconcile the saved assignment", resume=None),
        **dict.fromkeys(("run", "worker", "model", "state", "verdict", "revision", "acceptance", "connection",
                         "observed_at", "question", "usage", "origin", "reply_to", "next")))


def _seals(db, scope, job):
    """What ended this assignment for good, even if the clock goes back. Not every ledger records it."""
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='gui_job_seals'").fetchone():
        return ()
    return {subject for subject, in db.execute("""SELECT subject FROM gui_job_seals
        WHERE scope=? AND operation=? AND generation=? AND kind='start'""",
                                               (scope, job["operation"], job["generation"]))}


def _read(db, scope, project, environment, now):
    _expect(db.execute("SELECT 1 FROM gui_peers WHERE scope=?", (scope,)).fetchone(),
            "no record for a requested project")
    for data, in db.execute("SELECT CAST(data AS BLOB) FROM gui_jobs WHERE scope=?", (scope,)):
        _check_times(data, now)
    for at, in db.execute("SELECT max(acknowledged) FROM gui_mail WHERE scope=?", (scope,)):
        if at is not None:
            _iso(at, now)
    operations = db.execute("SELECT DISTINCT operation FROM gui_jobs WHERE scope=? ORDER BY operation", (scope,))
    peers = {r["actor"]: r for r in db.execute("SELECT actor,epoch,expires FROM gui_peers WHERE scope=?", (scope,))}

    def connected(actor, epoch):
        """null if the ledger has no record of this actor."""
        peer = peers.get(actor)
        return None if peer is None else epoch == peer["epoch"] and now < peer["expires"]

    def row(operation):
        try:
            job = _load(db, scope, operation)  # Only the latest assignment. An earlier one is never shown instead.
            return _row(job, project, environment, connected, now, _seals(db, scope, job))
        except DAMAGED:
            return _unreadable(operation if _is_ref(operation) else ascii(operation), project, environment)

    return [row(operation) for operation, in operations.fetchall()]


def _image(path, patience=3):
    """The ledger of one moment, read without SQLite: its connection can add or change files beside a WAL ledger.

    A writer completes the header of its journal before it changes the ledger, and removes the journal or its
    header to commit. Two equal readings around a moment without a valid header are the ledger of that moment.
    Changes not committed by then are missing, as for every other reader of SQLite.
    See https://www.sqlite.org/fileformat2.html#the_rollback_journal

    Run this in a process without connections to this ledger, because closing a file on Linux drops the locks
    of its process.
    """
    limit = monotonic() + patience
    while True:
        # Checking the pair would open the second ledger for writing.
        _expect(not os.path.lexists(f"{path}.watch"), "paired ledger is not supported")
        data = path.read_bytes()
        _expect(data.startswith(b"SQLite format 3\0"), "not a ledger")  # Some versions fail on empty input in other ways.
        _expect(2 not in data[18:20], "WAL ledger is not supported")  # Either the write or the read version.
        try:
            with open(f"{path}-journal", "rb", buffering=0) as journal:
                idle = journal.read(len(JOURNAL)) != JOURNAL
        except FileNotFoundError:
            idle = True
        except PermissionError:  # Windows, while SQLite deletes it.
            idle = False
        if idle and path.read_bytes() == data:
            # The second ledger exists before the first one names it.
            _expect(not os.path.lexists(f"{path}.watch"), "paired ledger is not supported")
            return data
        _expect(monotonic() < limit, "ledger is being written or was left unfinished")
        sleep(0.02)


def _check_output(path):
    try:
        check_output(path)
    except ValueError:
        raise ValueError("output exists or has a name kept for a ledger") from None


def _publish(path, text):
    """The name appears only with the whole text. A link never replaces a file, on Windows and Linux alike."""
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=".uncode-", delete=False) as stream:
        try:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
            stream.close()
            os.link(stream.name, path)
        finally:
            stream.close()
            with suppress(OSError):  # Whether the list was written does not depend on this.
                os.unlink(stream.name)


def snapshot(path, tenant, contract, projects, environment, *, stale=900, clock=now_ms):
    """Only the named projects of one contract are queried, so nothing else can reach the output or an error."""
    path = Path(path).resolve()
    _expect(isinstance(projects, (list, tuple)) and projects and len(set(projects)) == len(projects),
            "expected distinct projects")
    _expect(isinstance(environment, str) and environment
            and environment == environment.strip().strip("\ufeff"),  # The page refuses that mark at either end.
            "expected an environment name")
    _expect(type(stale) is int and stale >= 0, "expected whole seconds")
    image = _image(path)
    now = clock()  # Later than every record in the image, unless the clock went back.
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(image)
        db.row_factory = sqlite3.Row
        db.text_factory = lambda raw: str(raw, "utf-8")  # SQLite reports text it cannot decode as its own failure.
        _expect(not db.execute("SELECT 1 FROM sqlite_schema WHERE name='watch_pair'").fetchone(),
                "paired ledger is not supported")
        sessions = [row for project in projects for row in
                    _read(db, _encode([ref(v) for v in (tenant, contract, project)]), project, environment, now)]
    return dict(contract=contract, scope=dict(contract=contract, projects=list(projects)), now=_iso(now, now),
                stale_after_seconds=stale, viewer=None, sessions=sessions)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("ledger", type=Path)
    parser.add_argument("output", type=Path, help="new file, an existing one is never replaced")
    parser.add_argument("tenant")
    parser.add_argument("contract")
    parser.add_argument("projects", nargs="+", metavar="project")
    parser.add_argument("--environment", required=True, help="name of this ledger's environment on the page")
    args = parser.parse_args(argv)
    try:
        _check_output(args.output)
        _publish(args.output, json.dumps(
            snapshot(args.ledger, args.tenant, args.contract, args.projects, args.environment)))
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, AttributeError, IndexError,
            RecursionError) as error:
        # Never repeat a stored value. Only messages raised here or by the relay are fixed text.
        print("snapshot not written:", error if type(error) is ValueError else type(error).__name__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
