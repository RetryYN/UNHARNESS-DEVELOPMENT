"""Check transaction boundaries separately from speed. No latency threshold."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import contention
from contention import short_begin
from observe_runtime import probe_source


class Admission(unittest.TestCase):
    def test_deadline_does_not_steal_or_repeat_a_transaction(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "shared.db"
            with closing(sqlite3.connect(path, isolation_level=None)) as a, \
                 closing(sqlite3.connect(path, isolation_level=None, timeout=0.025)) as b:
                a.execute("BEGIN IMMEDIATE")
                with self.assertRaises(sqlite3.OperationalError) as blocked:
                    short_begin(b)
                self.assertEqual(blocked.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                self.assertTrue(a.in_transaction)
                self.assertFalse(b.in_transaction)
                self.assertEqual(b.execute("PRAGMA busy_timeout").fetchone()[0], 25)
                a.rollback()
                short_begin(b)
                with self.assertRaises(sqlite3.OperationalError) as nested:
                    short_begin(b)
                self.assertNotEqual(nested.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
                self.assertTrue(b.in_transaction)
                self.assertEqual(b.execute("PRAGMA busy_timeout").fetchone()[0], 25)

    def test_wait_counts_from_the_first_busy_attempt(self):
        sample = dict(mode="current", wait=0, held=0, locks=0)
        with (TemporaryDirectory() as tmp, patch.object(contention, "sample", sample, create=True),
              patch.object(contention, "tick", side_effect=[100, 160, 200, 230, 250, 300])):
            path = Path(tmp) / "shared.db"
            with (closing(sqlite3.connect(path, isolation_level=None)) as owner,
                  closing(contention.Adapter.connect(path, isolation_level=None, timeout=0)) as db):
                owner.execute("BEGIN IMMEDIATE")
                with db:
                    with self.assertRaises(sqlite3.OperationalError):
                        db.execute("BEGIN IMMEDIATE")
                    owner.rollback()
                    db.execute("BEGIN IMMEDIATE")
                self.assertEqual((sample["wait"], sample["held"], sample["locks"]), (60, 40, 1))
                with db:
                    db.execute("BEGIN IMMEDIATE")
                self.assertEqual((sample["wait"], sample["held"], sample["locks"]), (80, 90, 2))

    def test_abandoned_wait_is_not_carried_over(self):
        sample = dict(mode="current", wait=0, held=0, locks=0)
        with (TemporaryDirectory() as tmp, patch.object(contention, "sample", sample, create=True),
              patch.object(contention, "tick", side_effect=[100, 900, 920, 950, 1000, 1010, 1030])):
            path = Path(tmp) / "shared.db"
            with (closing(sqlite3.connect(path, isolation_level=None)) as owner,
                  closing(contention.Adapter.connect(path, isolation_level=None, timeout=0)) as db):
                owner.execute("BEGIN IMMEDIATE")
                with self.assertRaises(sqlite3.OperationalError), db:
                    db.execute("BEGIN IMMEDIATE")
                owner.rollback()
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    # A nested BEGIN is an error, not a wait.
                    with self.assertRaises(sqlite3.OperationalError):
                        db.execute("BEGIN IMMEDIATE")
                    self.assertIsNone(db.waiting)
                self.assertEqual((sample["wait"], sample["held"], sample["locks"]), (20, 30, 1))
                with db:
                    db.execute("BEGIN IMMEDIATE")
                self.assertEqual((sample["wait"], sample["held"], sample["locks"]), (30, 50, 2))

    def test_multiple_projects_share_one_ledger(self):
        result = subprocess.run([sys.executable, "-B", Path(__file__).with_name("contention.py"),
                                 *probe_source(), "--controls-only"], text=True,
                                capture_output=True, timeout=90)
        self.assertEqual(result.returncode, 0, result.stderr[-1200:])
        report = json.loads(result.stdout)
        for mode in ("current", "short", "medium"):
            self.assertEqual(report["controls"][mode]["starts"], [1, 1, 0])
            self.assertEqual(report["controls"][mode]["charges"], [1, 1, 0])
            self.assertEqual(report["controls"][mode]["revoked"], 3)
            self.assertTrue(report["controls"][mode]["isolated"])
