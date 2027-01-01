"""Offline acceptance for host-only copies. All databases are disposable."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Event
import json
import os
import subprocess
import sys
import sqlite3
import unittest
from unittest.mock import patch
import zipfile

import ledger_copy as copy
import runtime as rt
import supervised
import test_runtime


class Copies(unittest.TestCase):
    def setUp(self):
        self.run_case = c = test_runtime.RunCase()
        self.addCleanup(c.doCleanups)
        c.setUp()
        self.db = c.path
        self.archive = self.db.parent / "snapshot"
        self.new = self.db.parent / "restored"

    def pair(self):
        with rt.transaction(self.db) as db:
            supervised.Watch(self.db, "owner", 1).initialize(db)

    def counts(self, path):
        with rt.transaction(path) as db:
            return tuple(db.execute("SELECT count(*) FROM " + table).fetchone()[0] for table in
                         ("tasks", "launches", "launches WHERE pool IS NOT NULL"))

    def check_claim(self, paired):
        c = self.run_case
        original = rt.transaction
        if paired:
            self.pair()
            c.rec.witness = supervised.Watch(self.db, "owner", 1)

        def intercept(path, **kw):
            if kw.get("short") and not self.archive.exists():
                with original(path) as db:
                    claimed = db.execute("SELECT 1 FROM launches WHERE state='claimed'").fetchone()
                if claimed:
                    copy.backup(self.db, self.archive)
            return original(path, **kw)

        with patch.object(rt, "transaction", intercept):
            self.assertEqual(c.rec.dispatch("op")["state"], "finished")
        report = copy.restore(self.archive, self.new)
        with rt.transaction(self.new) as db:
            self.assertEqual(db.execute("SELECT state FROM launches").fetchone()[0], "claimed")
        self.assertEqual([row[2] for row in report["possibly_started_after_backup_reconcile"]], ["op"])

    def test_claim_before_launch(self):
        self.check_claim(False)

    def test_supervised_claim_before_launch(self):
        self.check_claim(True)

    def test_reserved_output_aliases(self):
        copy.backup(self.db, self.archive)
        for suffix in (".watch", ".WATCH", "-wal", "-shm", "-journal", ".watch.", ".watch "):
            path = Path(str(self.db) + suffix)
            for action, source in (("backup", self.db), ("restore", self.archive)):
                self.reject(action, source, path)

    def test_history_and_authority_are_independent(self):
        c = self.run_case
        self.assertEqual(c.rec.dispatch("op")["state"], "finished")
        hidden = replace(c.t, operation="hidden", reservation="hidden")
        late = replace(c.t, operation="late", reservation="late")
        c.ctrl.register(hidden)
        c.ctrl.set_history(hidden, readable=False)
        c.allow(late)
        before = self.db.read_bytes()
        copy.backup(self.db, self.archive)
        self.assertEqual(before, self.db.read_bytes())
        self.assertEqual(c.rec.dispatch("late")["state"], "finished")
        c.ctrl.revoke(late)
        c.ctrl.set_history(c.t, readable=False)
        report = copy.restore(self.archive, self.new)
        self.assertEqual(self.counts(self.new), (3, 1, 1))
        self.assertEqual(self.counts(self.db), (3, 2, 2))
        self.assertEqual([r[2] for r in report["previously_hidden"]], ["hidden"])
        self.assertEqual([r[2] for r in report["possibly_started_after_backup_reconcile"]], ["hidden", "late"])
        host = rt.Control(self.new)
        receiver = rt.Receiver(self.new, *c.ids)
        with patch.object(rt.subprocess, "Popen") as spawn:
            for op in ("op", "late", "hidden"):
                self.assertEqual(receiver.status(op)["state"], "not_found")
                self.assertEqual(receiver.dispatch(op)["state"], "not_found")
            host.set_history(late, readable=True)
            self.assertEqual(receiver.dispatch("late")["reason"], "authority")
            host.grant(late, enabled=True, expires=rt.now_ms()+60000)
            self.assertEqual(receiver.status("op")["state"], "not_found")
            host.set_history(c.t, readable=True)
            self.assertEqual(receiver.dispatch("op")["state"], "finished")
            spawn.assert_not_called()
        self.assertEqual(receiver.dispatch("late")["state"], "finished")
        self.assertEqual(self.counts(self.new), (3, 2, 2))

    def test_pair_excludes_writer_between_backups(self):
        self.pair()
        c = self.run_case
        waiting = Event()
        original = rt.lock_step

        def trace(db, *a, **kw):
            db.set_trace_callback(lambda sql: waiting.set() if sql == "BEGIN IMMEDIATE" else None)
            return original(db, *a, **kw)

        class Reader(sqlite3.Connection):
            def backup(reader, target):
                super().backup(target)
                if not waiting.is_set():
                    with patch.object(rt, "lock_step", trace):
                        self.writer = pool.submit(c.ctrl.register, replace(c.t, operation="later"))
                        self.assertTrue(waiting.wait(5))
                        self.assertFalse(self.writer.done())

        connect = sqlite3.connect

        def opened(path, **kw):
            if kw.get("uri"):
                kw["factory"] = Reader
            return connect(path, **kw)

        with ThreadPoolExecutor(1) as pool, patch.object(sqlite3, "connect", opened):
            copy.backup(self.db, self.archive)
            self.writer.result(timeout=5)
        copy.restore(self.archive, self.new)
        self.assertEqual(self.counts(self.new), (1, 0, 0))
        self.assertEqual(self.counts(self.db), (2, 0, 0))
        with rt.transaction(self.new) as db:
            self.assertFalse(db.execute("SELECT 1 FROM live WHERE enabled").fetchone())
            self.assertEqual(db.execute("SELECT count(*) FROM hidden_history").fetchone()[0], 1)

    def reject(self, action, source, output):
        self.assertNotEqual(copy.main([action, str(source), str(output)]), 0)
        self.assertFalse(output.exists())
        self.assertFalse(Path(str(output)+".watch").exists())

    def test_cli_reports_hidden_and_unconfirmed_operations(self):
        self.pair()
        c = self.run_case
        c.ctrl.set_history(c.t, readable=False)
        cmd = [sys.executable, "-B", copy.__file__]
        subprocess.run([*cmd, "backup", self.db, self.archive], check=True)
        out = subprocess.check_output([*cmd, "restore", self.archive, self.new])
        report = json.loads(out)
        self.assertEqual(report["previously_hidden"], [[c.t.namespace, c.t.actor, c.t.operation]])
        self.assertEqual(report["possibly_started_after_backup_reconcile"], report["previously_hidden"])
        self.assertEqual(rt.Receiver(self.new, *c.ids).dispatch("op")["state"], "not_found")
        self.assertNotEqual(subprocess.run([*cmd, "restore", self.archive, self.new],
                                           capture_output=True).returncode, 0)

    def test_broken_pair_and_corrupt_archive(self):
        self.pair()
        copy.backup(self.db, self.archive)
        side = Path(str(self.db)+".watch")
        side.unlink()
        self.reject("backup", self.db, self.new)
        with zipfile.ZipFile(self.archive) as z:
            data = z.read("ledger")
            hidden = z.read("hidden")
            comment = z.comment
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("ledger", data)
            z.writestr("hidden", hidden)
            z.comment = comment
        self.reject("restore", self.archive, self.new)
        self.archive.write_bytes(b"broken")
        self.reject("restore", self.archive, self.new)

    def test_unknown_table_and_existing_output(self):
        self.archive.write_bytes(b"keep")
        self.assertNotEqual(copy.main(["backup", str(self.db), str(self.archive)]), 0)
        self.assertEqual(self.archive.read_bytes(), b"keep")
        with rt.transaction(self.db) as db:
            db.execute("CREATE TABLE repository_bindings(id)")
        self.reject("backup", self.db, self.new)

    def test_reserved_names_corruption_and_restore_collision(self):
        for suffix in (".watch", "-journal", "-wal", "-shm", ".watch-journal"):
            self.reject("backup", self.db, Path(str(self.db) + suffix))
        copy.backup(self.db, self.archive)
        self.new.write_bytes(b"keep")
        self.assertNotEqual(copy.main(["restore", str(self.archive), str(self.new)]), 0)
        self.assertEqual(self.new.read_bytes(), b"keep")
        self.new.unlink()
        with rt.transaction(self.db) as db:
            db.execute("UPDATE tasks SET ticket='{}'")
        self.reject("backup", self.db, self.new)
        with zipfile.ZipFile(self.archive) as z:
            hidden = z.read("hidden")
            comment = z.comment
            data = bytearray(z.read("ledger"))
        data[-1] ^= 1
        with zipfile.ZipFile(self.archive, "w") as z:
            z.writestr("ledger", data)
            z.writestr("hidden", hidden)
            z.comment = comment
        self.reject("restore", self.archive, self.new)

    def test_pair_rejects_revision_mismatch_and_foreign_side_table(self):
        self.pair()
        with rt.transaction(self.db) as db:
            db.execute("CREATE TABLE observer.foreign_data(value)")
        self.reject("backup", self.db, self.archive)
        with rt.transaction(self.db) as db:
            db.execute("DROP TABLE observer.foreign_data")
        with sqlite3.connect(str(self.db) + ".watch") as side:
            side.execute("UPDATE watch_pair SET id='stale'")
        side.close()
        self.reject("backup", self.db, self.archive)

    def test_abrupt_exit_never_leaves_active_staging_database(self):
        self.pair()
        copy.backup(self.db, self.archive)
        child = """
import ledger_copy as c
import os, sys
def crash(*args):
    os._exit(77)
if sys.argv[1] == "extract":
    c.runtime.transaction = crash
else:
    link = os.link
    def publish(src, dst):
        link(src, dst)
        if str(dst).endswith(".watch"):
            crash()
    os.link = publish
c.restore(sys.argv[2], sys.argv[3])
"""
        for stage in ("extract", "publish"):
            folder = self.db.parent / stage
            folder.mkdir()
            out = folder / "new"
            result = subprocess.run([sys.executable, "-B", "-c", child, stage, self.archive, out],
                                    cwd=Path(copy.__file__).parent)
            self.assertEqual(result.returncode, 77)
            self.assertFalse(out.exists())
            self.assertEqual(Path(str(out) + ".watch").exists(), stage == "publish")
            staged, = folder.glob(".uh-copy-*/ledger")
            with rt.transaction(staged) as db:
                self.assertFalse(db.execute("SELECT 1 FROM live WHERE enabled").fetchone())
                self.assertEqual(db.execute("SELECT count(*) FROM hidden_history").fetchone()[0], 1)
            self.assertEqual(rt.Receiver(staged, *self.run_case.ids).dispatch("op")["state"], "not_found")

    def test_failed_publication_removes_side(self):
        self.pair()
        copy.backup(self.db, self.archive)
        link = os.link

        def fail(src, dst):
            if dst == self.new:
                raise OSError("publication failed")
            link(src, dst)

        with patch.object(os, "link", fail):
            self.reject("restore", self.archive, self.new)


if __name__ == "__main__":
    unittest.main()
