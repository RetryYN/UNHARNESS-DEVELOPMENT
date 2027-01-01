"""Write the GUI work ledger as input for uncode/view.mjs. Host only: reads the ledger, never changes it.

    python -B unharness/uncode_snapshot.py LEDGER OUTPUT TENANT CONTRACT PROJECT... --environment NAME

Whatever the ledger does not establish is null. On any failure nothing is written and the exit code is not 0.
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

from gui_mail import ref
from gui_relay import _encode, _expect, _load, _open, _released, _resume, _UNSTARTED
from ledger_copy import check_output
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


def _next(job, connected, now, seals):
    """Unassigned only if the ledger proves that nobody can act. It never proves that somebody can:
    evidence, authority, limits and the independence of a review are checked again by each operation."""
    phase, source, worker = job["phase"], job["source"], (job["actor"], job["epoch"])
    if phase in _UNSTARTED and ("worker" in seals or phase == "acknowledged" and "window" in seals):
        possible = False  # Only the start needs the budget period.
    elif phase == "prepared":
        possible = connected(source) and connected(*worker)  # Sending needs both.
    elif phase in ("offered", "acknowledged", "started"):
        possible = connected(*worker)
    elif phase == "confirmed" and job.get("receipt_delegations"):
        last = job["receipt_delegations"][-1]
        recipient = last["grant"]["recipient"]
        possible = ("revoked" not in last and now < last["grant"]["expires"]
                    and connected(recipient["actor"], recipient["epoch"]))
    elif phase == "confirmed":
        possible = connected(source)
    elif phase == "stopped":  # A successor has its own row, and a withdrawn result leaves no remainder.
        possible = job.get("successor") or _released(job)
    else:  # The host has to check, or the next step is decided outside this ledger.
        possible = phase != "expired"
    return None if possible else dict(assigned=False)


def _row(job, project, environment, connected, now, seals):
    phase = job["phase"]
    _expect(phase in (*STATE, "stopped", "expired"), "unknown phase")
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
        # The connection that has this assignment. A later one of the same worker cannot continue it by itself.
        connection={True: "connected", False: "disconnected", None: None}[connected(job["actor"], job["epoch"])],
        # The ledger itself decides every phase except a run in progress, last seen when it started.
        observed_at=_iso(job["started"] if phase == "started" else now, now),
        question=None, stop=stop, usage=None, origin=None,
        reply_to=None, next=None if late else _next(job, connected, now, seals))


def _seals(db, scope, job):
    """What ended this assignment for good, even if the clock goes back. Not every ledger records it.

    Other kinds end with a renewal, which the ledger alone cannot rule out."""
    if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='gui_job_seals'").fetchone():
        return ()
    return {subject for subject, in db.execute("""SELECT subject FROM gui_job_seals
        WHERE scope=? AND operation=? AND generation=? AND kind='start'""",
                                               (scope, job["operation"], job["generation"]))}


def _read(db, scope, project, environment, now):
    _expect(db.execute("SELECT 1 FROM gui_peers WHERE scope=?", (scope,)).fetchone(),
            "no record for a requested project")
    for data, in db.execute("SELECT data FROM gui_jobs WHERE scope=?", (scope,)):
        _check_times(json.loads(data), now)  # An earlier assignment of the same operation counts too.
    for at, in db.execute("SELECT max(acknowledged) FROM gui_mail WHERE scope=?", (scope,)):
        if at is not None:
            _iso(at, now)
    operations = db.execute("SELECT DISTINCT operation FROM gui_jobs WHERE scope=? ORDER BY operation", (scope,))
    jobs = [_load(db, scope, op) for op, in operations.fetchall()]
    peers = {r["actor"]: r for r in db.execute("SELECT actor,epoch,expires FROM gui_peers WHERE scope=?", (scope,))}

    def connected(actor, epoch=None):
        """Without an epoch any connection of this actor counts. null if the ledger has no record of one."""
        peer = peers.get(actor)
        return None if peer is None else epoch in (None, peer["epoch"]) and now < peer["expires"]

    return [_row(job, project, environment, connected, now, _seals(db, scope, job)) for job in jobs]


def _image(path, patience=3):
    """The ledger of one moment, read without SQLite: its connection can add or change files beside a WAL ledger.

    A writer keeps a journal until its changes are complete. Two equal readings around a moment without
    one are the ledger of that moment. Run this in a process without connections to this ledger, because
    closing a file on Linux drops the locks of its process.
    """
    limit = monotonic() + patience
    while True:
        # Checking the pair would open the second ledger for writing.
        _expect(not os.path.lexists(f"{path}.watch"), "paired ledger is not supported")
        data = path.read_bytes()
        _expect(data.startswith(b"SQLite format 3\0"), "not a ledger")  # Some versions fail on empty input in other ways.
        _expect(2 not in data[18:20], "WAL ledger is not supported")  # Either the write or the read version.
        try:
            idle = os.stat(f"{path}-journal").st_size == 0
        except FileNotFoundError:
            idle = True
        if idle and path.read_bytes() == data:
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
