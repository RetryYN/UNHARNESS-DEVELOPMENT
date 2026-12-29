"""Offline recovery and publication races."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import recover_unit
import trial


# Minimal installed status reader. The recovery and publication paths are real.
STATUS = b"""
import json, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.row_factory = sqlite3.Row
row = db.execute("SELECT state,started,finished,code FROM launches WHERE op=?",
                 (sys.argv[-1],)).fetchone()
print(json.dumps(dict(row)))
"""

WRITER = """
import sqlite3, sys
db = sqlite3.connect(sys.argv[1], timeout=0)
try:
    with db:
        db.execute("INSERT INTO launches VALUES('late','finished',3,4,0)")
except sqlite3.OperationalError as error:
    if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
        raise
    print("busy")
else:
    print("committed")
finally:
    db.close()
"""

RECOVER = """
import json, os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import recover_unit
source, backup, destination = map(Path, sys.argv[2:5])
if sys.argv[5] == "abort":
    rename = Path.rename
    def interrupt(path, target):
        if target == destination:
            os._exit(73)
        return rename(path, target)
    Path.rename = interrupt
print(recover_unit.recover(source, backup, destination, json.loads(sys.argv[6])))
"""


def receipts(site):
    uri = (site / "ledger.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return db.execute("SELECT * FROM launches ORDER BY op").fetchall()


class OfflineRecovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name).resolve()
        self.source = base / "source"
        self.source.mkdir()
        self.destination = base / "destination"
        self.backup = base / "unused"
        for label in ("A", "B"):
            data = trial._archive(label, {"unharness/runtime.py": STATUS})
            pointer = trial.install(self.source, data, trial._digest(data))
        settings = b'["tenant","contract","project","actor"]'
        (self.source / "settings.json").write_bytes(settings)
        self.ledger = self.source / "ledger.db"
        with closing(sqlite3.connect(self.ledger)) as db, db:
            db.execute("CREATE TABLE launches(op TEXT PRIMARY KEY,state TEXT,started,finished,code)")
            db.execute("INSERT INTO launches VALUES('first','finished',1,2,0)")
        self.pins = dict(pointer=pointer, settings=trial._digest(settings),
                         source=trial._digest(self.ledger.read_bytes()),
                         receipts={"first": dict(state="finished", started=1, finished=2, code=0)})

    def recover(self):
        return recover_unit.recover(self.source, self.backup, self.destination, self.pins)

    def writer(self):
        return subprocess.check_output([sys.executable, "-I", "-S", "-B", "-c", WRITER,
                                        self.ledger], timeout=10, text=True).strip()

    def child(self, mode):
        return subprocess.run([sys.executable, "-I", "-S", "-B", "-c", RECOVER,
                               Path(__file__).resolve().parent, self.source, self.backup,
                               self.destination, mode, json.dumps(self.pins)],
                              timeout=45, capture_output=True, text=True)

    def retry_latest(self):
        self.pins["source"] = trial._digest(self.ledger.read_bytes())
        self.pins["receipts"]["late"] = dict(state="finished", started=3, finished=4, code=0)
        self.assertEqual(self.recover(), "restored")
        self.assertEqual(receipts(self.destination), receipts(self.source))
        self.assertEqual(trial._digest(self.ledger.read_bytes()), self.pins["source"])

    def test_closed_source(self):
        self.assertEqual(self.recover(), "restored")
        self.assertEqual(receipts(self.source), [("first", "finished", 1, 2, 0)])
        self.assertEqual(receipts(self.destination), receipts(self.source))
        self.assertEqual(trial._current(self.destination)["active"], self.pins["pointer"]["previous"])

    def test_commit_after_verification_must_hold(self):
        check = recover_unit._check

        def verify_then_commit(*args):
            state = check(*args)
            self.assertEqual(state, "verified")
            self.assertEqual(self.writer(), "committed")
            return state

        with patch.object(recover_unit, "_check", verify_then_commit):
            result = self.recover()
        source = receipts(self.source)
        self.assertEqual(source, [("first", "finished", 1, 2, 0), ("late", "finished", 3, 4, 0)])
        published = receipts(self.destination) if self.destination.exists() else None
        self.assertEqual((result, published), ("held", None), f"source={source}, copy={published}")
        self.retry_latest()

    def test_writer_blocked_until_publication_finishes(self):
        rename = Path.rename
        attempts = []

        def publish(path, target):
            if target != self.destination:
                return rename(path, target)
            attempts.append(self.writer())
            result = rename(path, target)
            attempts.append(self.writer())
            return result

        with patch.object(Path, "rename", publish):
            self.assertEqual(self.recover(), "restored")
        self.assertEqual(attempts, ["busy", "busy"])
        self.assertEqual(receipts(self.source), receipts(self.destination))
        self.assertEqual(trial._digest(self.ledger.read_bytes()), self.pins["source"])

    def test_existing_writer_holds_only_until_release(self):
        with closing(sqlite3.connect(self.ledger)) as db:
            db.execute("BEGIN IMMEDIATE")
            result = self.child("normal")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "held")
            self.assertFalse(self.destination.exists())
        self.assertEqual(self.recover(), "restored")
        self.assertEqual(receipts(self.source), receipts(self.destination))

    def test_exit_releases_lock_for_write_and_retry(self):
        result = self.child("abort")
        self.assertEqual(result.returncode, 73, result.stderr)
        self.assertFalse(self.destination.exists())
        self.assertEqual(trial._digest(self.ledger.read_bytes()), self.pins["source"])
        self.assertEqual(self.writer(), "committed")
        self.retry_latest()

    def test_closed_wal_is_held_without_creating_sidecars(self):
        with closing(sqlite3.connect(self.ledger)) as db:
            self.assertEqual(db.execute("PRAGMA journal_mode=WAL").fetchone(), ("wal",))
        self.pins["source"] = trial._digest(self.ledger.read_bytes())
        self.assertEqual(self.recover(), "held")
        self.assertFalse(self.destination.exists())
        self.assertEqual(list(self.source.glob("ledger.db?*")), [])
        self.assertEqual(trial._digest(self.ledger.read_bytes()), self.pins["source"])


if __name__ == "__main__":
    unittest.main()
