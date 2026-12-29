"""Offline rehearsal for one closed, unpaired ledger and a fresh destination."""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

import trial

# Every state the receiver writes to a launch.
STATES = {"claimed", "running", "finished", "historical", "stopped", "timeout", "unused"}


def _contents(ledger):
    """All tables, columns and rows. The one known rename reads as its old name."""
    with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True)) as db:
        found = {}
        for table, in db.execute("SELECT name FROM sqlite_schema WHERE type='table'").fetchall():
            columns = [row[0] for row in db.execute("SELECT name FROM pragma_table_info(?)", (table,))]
            if table == "launches":
                columns = ["code" if name == "result_v2" else name for name in columns]
            quoted = table.replace('"', '""')
            found[table] = columns, sorted(map(repr, db.execute(f'SELECT * FROM "{quoted}"')))
        return found


def _check(root, entry, ids, receipts):
    ledger = root / "ledger.db"
    with closing(sqlite3.connect(ledger.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            return "held"
        if db.execute("SELECT count(*) FROM launches").fetchone()[0] != len(receipts):
            return "held"
        columns = {row[1] for row in db.execute("PRAGMA table_info(launches)")}
        newer = "result_v2" in columns and "code" not in columns
        if newer:
            # The host knows this one column migration. A cannot decode it.
            db.row_factory = sqlite3.Row
            *scope, actor = ids
            for op, expected in receipts.items():
                row = db.execute("""SELECT state,started,finished,result_v2 AS code FROM launches
                                    WHERE ns=? AND actor=? AND op=?""", (json.dumps(scope), actor, op)).fetchone()
                if not row or dict(row) != expected:
                    return "held"
    env = {"SystemRoot": os.environ["SystemRoot"]} if os.name == "nt" else {}
    for op, expected in receipts.items():
        result = subprocess.check_output(
            [sys.executable, "-I", "-S", "-B", entry, ledger, *ids, "status", op],
            cwd=root, env=env, timeout=30)
        if json.loads(result) != ({"state": "reconcile"} if newer else expected):
            return "held"
    return "incompatible" if newer else "verified"


def recover(source: Path, backup: Path, destination: Path, pins):
    """Trusted host pins both ledger formats and all receipts at the same generation."""
    source, destination = source.resolve(), destination.absolute()
    if destination.exists() or destination.resolve().is_relative_to(source):
        return "held"
    try:
        with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
            root = Path(folder) / "copy"
            shutil.copytree(source, root)
            current = pins["pointer"]
            ledger = root / "ledger.db"
            settings = (root / "settings.json").read_bytes()
            receipts = pins["receipts"]
            if (trial._current(root) != current or trial._digest(settings) != pins["settings"]
                    or trial._digest(ledger.read_bytes()) != pins["source"]
                    or any(root.glob("ledger.db?*")) or not receipts
                    or any(r["state"] not in STATES for r in receipts.values())):
                return "held"
            old = current["previous"]
            record = trial.restore(root, current["active"], current["generation"], old,
                                   (root / (old + ".zip")).read_bytes())
            if not record or record.get("active") != old:
                return "held"
            entry = trial._active(root, record) / "unharness/runtime.py"
            ids = json.loads(settings)
            state = _check(root, entry, ids, receipts)
            if state == "incompatible":
                data = backup.read_bytes()
                if trial._digest(data) != pins["backup"]:
                    return "held"
                # Receipts cover launches only. Grants, budgets and hidden history must match too.
                before = _contents(ledger)
                ledger.write_bytes(data)
                if _contents(ledger) != before:
                    return "held"
                state = _check(root, entry, ids, receipts)
            if state != "verified":
                return "held"
            # Only closed rollback-mode ledgers. Avoid opening WAL or journal
            # recovery paths on the source, and never create a missing database.
            original = source / "ledger.db"
            if any(source.glob("ledger.db?*")):
                return "held"
            # Keep this descriptor open through publication: on POSIX closing
            # another descriptor for the same file can release SQLite's locks.
            with original.open("rb", buffering=0) as stream:
                if stream.read(20)[18:20] != b"\x01\x01":
                    return "held"
                with closing(sqlite3.connect(original.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
                    db.execute("BEGIN IMMEDIATE")
                    stream.seek(0)
                    if trial._digest(stream.read()) != pins["source"]:
                        return "held"
                    root.rename(destination)
            return "restored"
    except (OSError, ValueError, KeyError, TypeError, AttributeError,
            sqlite3.Error, subprocess.SubprocessError):
        return "held"
