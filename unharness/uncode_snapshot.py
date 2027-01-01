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


def _next(job, late, connected, now):
    """Who has to act on this operation. null if the ledger cannot tell, unassigned only if nobody can act."""
    phase, source, worker = job["phase"], job["source"], (job["actor"], job["epoch"])
    if late or phase in ("submitted", "received"):
        return None  # The host has to check, or the next step is decided outside this ledger.
    name = None
    if phase == "prepared":
        name = source if connected(source) and connected(*worker) else None  # Sending needs both.
    elif phase in ("offered", "acknowledged", "started"):
        name = job["actor"] if connected(*worker) else None
    elif phase == "confirmed" and job.get("receipt_delegations"):
        last = job["receipt_delegations"][-1]
        recipient = last["grant"]["recipient"]
        if "revoked" not in last and now < last["grant"]["expires"] and connected(recipient["actor"], recipient["epoch"]):
            return None  # Only the host can tell whether its reason for the delegation still holds.
    elif phase == "confirmed":
        name = source if connected(source) else None
    elif phase == "stopped" and (job.get("successor") or _released(job)):
        return None  # A successor has its own row, and a withdrawn result leaves no remainder.
    return dict(assigned=True, name=name) if name else dict(assigned=False)


def _row(job, project, environment, connected, now):
    phase = job["phase"]
    _expect(phase in (*STATE, "stopped", "expired"), "unknown phase")
    late = phase in _UNSTARTED and not _open(job, now)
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
        reply_to=None, next=_next(job, late, connected, now))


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

    return [_row(job, project, environment, connected, now) for job in jobs]


def _check_files(path):
    """Before SQLite opens it: even a read-only connection can add or change files beside a WAL ledger."""
    with path.open("rb") as stream:
        wal = 2 in stream.read(20)[18:]
    _expect(not wal, "WAL ledger is not supported")  # Either the write or the read version.
    # Checking the pair would open the second ledger for writing.
    _expect(not os.path.lexists(f"{path}.watch"), "paired ledger is not supported")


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
    _check_files(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=3, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")  # Every project comes from the same state of the ledger.
        _expect(not db.execute("SELECT 1 FROM sqlite_schema WHERE name='watch_pair'").fetchone(),
                "paired ledger is not supported")
        now = clock()  # That read holds off writers, so no later record can appear below.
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
