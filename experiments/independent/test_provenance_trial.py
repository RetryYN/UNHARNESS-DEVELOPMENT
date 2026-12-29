"""Offline counterexamples for UT candidates 20–25. No release, real review or remote."""
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from check_registry import Batch
from provenance_trial import (Pack, SCHEMA, audit_due, inventory, preflight, readiness,
                              rebuild, retire, rollback, visible)


class Evidence(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("code", "test", "helper", "policy", "report"):
            (self.root / name).write_bytes(name.encode())
        self.target = Pack("example/app", "main", "a"*40, inventory(self.root), "job-42",
                           ("linux", "windows"), (("linux", 2), ("windows", 1)))
        self.linux = Batch(self.target.tree, "2", "job-42", "linux", "full")
        self.windows = replace(self.linux, runtime="windows", attempt="1")
        self.old = (replace(self.linux, attempt="1"), "linux", "pass")
        self.current = (self.linux, "linux", "pass")
        self.retained = (self.windows, "windows", "pass")
        self.journal = (self.old, self.current, self.retained)

    def check(self, events):
        return preflight(self.target, lambda: (self.target, self.target, events))

    def test_retry_is_per_check_and_never_inferred_from_successes(self):
        self.assertEqual(self.check(self.journal), "observed")
        failed = (self.linux, "linux", "fail")
        # A last-arrival summary turns a delayed success into a false all-clear.
        rows = (failed, self.retained, self.old)
        self.assertEqual(set({name: result for _, name, result in rows}.values()), {"pass"})
        for order in (rows, rows[::-1]):
            self.assertEqual(self.check(order), "defect")
        self.assertEqual(self.check((self.old, self.retained)), "event_gap")
        self.assertEqual(self.check((*self.journal, self.current)), "event_gap")
        self.assertEqual(self.check((*self.journal, (replace(self.linux, attempt="3"), "linux", "fail"))),
                         "unconfirmed_attempt")
        for change in (dict(tree="other"), dict(suite="other"), dict(shard="2/2")):
            row = (replace(self.linux, **change), "linux", "pass")
            self.assertNotEqual(self.check((row, self.old, self.retained)), "observed")
        for attempt in ("02", "?", 3):
            self.assertEqual(self.check((*self.journal, (replace(self.linux, attempt=attempt), "linux", "fail"))),
                             "unconfirmed_attempt")

    def test_recheck_at_use_does_not_transfer_approval(self):
        target = self.target
        for field, value in (("branch", "dev"), ("head", "b"*40), ("required", ()),
                             ("required", ("linux",)), ("run", "job-43"),
                             ("attempts", (("linux", 3), ("windows", 1)))):
            changed = replace(target, **{field: value})
            self.assertEqual(preflight(target, lambda: (changed, target, self.journal)), "changed")
            self.assertEqual(preflight(changed, lambda: (changed, target, self.journal)), "unapproved")

        def observe():
            return replace(target, files=inventory(self.root)), target, self.journal

        self.assertEqual(preflight(target, observe), "observed")
        (self.root / "code").write_bytes(b"edit")  # same length
        self.assertEqual(preflight(target, observe), "changed")
        changed, _, _ = observe()
        self.assertEqual(preflight(changed, lambda: (changed, changed, self.journal)), "wrong_run")
        self.assertEqual(preflight(target, lambda: None), "unknown")
        self.assertEqual(preflight(target, lambda: (target, None, self.journal)), "unapproved")
        updated = replace(changed, run="job-43")
        fresh = [(replace(batch, suite=updated.run, tree=updated.tree), key, result)
                 for batch, key, result in self.journal]
        self.assertEqual(preflight(updated, lambda: (updated, updated, fresh)), "observed")

    def test_incomplete_registry_cannot_validate_itself(self):
        for change in (dict(required=()), dict(required=("linux", "linux")),
                       dict(attempts=(("linux", 2),)), dict(attempts=(*self.target.attempts, ("linux", 2))),
                       dict(attempts=(("linux", True), ("windows", 1)))):
            incomplete = replace(self.target, **change)
            self.assertNotEqual(preflight(incomplete, lambda: (incomplete, incomplete, self.journal)), "observed")
        smaller = replace(self.target, required=("linux",), attempts=(("linux", 2),))
        self.assertEqual(preflight(smaller, lambda: (smaller, smaller, self.journal)), "wrong_run")
        alias = replace(self.target, attempts=(("linux", 2), ("windows", True)))
        self.assertEqual(preflight(self.target, lambda: (self.target, alias, self.journal)), "unapproved")

    def test_upstream_change_holds_only_the_dependent_request(self):
        required = {"design": "d", "contract": "c"}
        fresh = {"design": ("d", "d"), "contract": ("c", "c")}
        self.assertEqual(readiness(required, fresh.get), "ready")
        for revised, reason in ((("c", None), "blocked"), (("d", "d"), "blocked"), (None, "unknown")):
            fresh["contract"] = revised
            self.assertEqual(readiness(required, fresh.get), reason)
            self.assertEqual(readiness({"design": "d"}, fresh.get), "ready")
        fresh["design"] = ("d", None)
        self.assertEqual(readiness(required, fresh.get), "blocked")
        self.assertEqual(readiness({}, fresh.get), "ready")

    def test_only_verified_unchanged_audit_inputs_are_reusable(self):
        scopes = {"core": ("code", "test", "policy"), "adapter": ("helper", "test", "policy")}
        claims = {"core": ("run1", "receipt1"), "adapter": ("run2", "receipt2")}
        files = dict(inventory(self.root))
        issued = {("app", key): (*claims[key], {path: files[path] for path in names})
                  for key, names in scopes.items()}

        def due():
            return audit_due("app", scopes, dict(inventory(self.root)), claims, issued)

        (self.root / "report").write_bytes(b"new report")
        self.assertEqual(due(), set())
        (self.root / "code").write_bytes(b"edit")
        self.assertEqual(due(), {"core"})
        claims["adapter"] = ("run1", "receipt2")
        self.assertEqual(due(), set(scopes))
        claims["adapter"] = ("run2", "receipt2")
        issued.pop(("app", "adapter"))
        self.assertEqual(due(), set(scopes))


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.origin = Path(tmp.name) / "origin.db"
        self.copy = Path(tmp.name) / "copy.db"
        with closing(sqlite3.connect(self.origin)) as db, db:
            db.executescript(SCHEMA)
            self.manifest = {}
            for key in ("closed", "open", "unknown", "durable"):
                content = key.encode()
                self.manifest[key] = (7, key != "durable", sha256(content).hexdigest())
                version = 1 if key == "durable" else 2
                body = content if version == 1 else key.encode("utf-16-le")
                db.execute("INSERT INTO record VALUES(?,?,?,?,?)", (key, 7, key != "durable", version, body))
                db.execute("INSERT INTO backup VALUES(?,?,?,?)", (key, 7, 1, content))
            db.executemany("INSERT INTO reference VALUES(?,?)",
                           [("closed", "done"), ("open", "done"), ("open", "active"),
                            ("unknown", None), ("durable", "done")])
            rebuild(db)
        self.before = self.origin.read_bytes()
        shutil.copyfile(self.origin, self.copy)

    def tearDown(self):
        self.assertEqual(self.origin.read_bytes(), self.before)

    def test_unreadable_member_prevents_partial_rollback(self):
        for mutation in ("DELETE FROM backup", "UPDATE backup SET generation=6",
                         "UPDATE backup SET format=2", "UPDATE backup SET body=X'00'",
                         "UPDATE record SET temporary=0", "UPDATE record SET body=X'01'", "DELETE FROM record"):
            with self.subTest(mutation=mutation), closing(sqlite3.connect(self.copy)) as db:
                with db:
                    db.execute(mutation + " WHERE id='unknown'")
                before = self.copy.read_bytes()
                self.assertFalse(rollback(db, self.manifest))
                self.assertEqual(self.copy.read_bytes(), before)
            shutil.copyfile(self.origin, self.copy)

    def test_interruption_during_conversions_rolls_back_all_members(self):
        with closing(sqlite3.connect(self.copy)) as db:
            db.execute("""CREATE TEMP TRIGGER failed BEFORE UPDATE ON record
                WHEN (SELECT count(*) FROM record WHERE format=2)=2 BEGIN
                SELECT RAISE(ABORT, 'interrupted'); END""")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "interrupted"):
                rollback(db, self.manifest)
            self.assertEqual(db.execute("SELECT count(*) FROM record WHERE format=2").fetchone()[0], 3)

    def test_retired_entries_stay_in_history_after_recovery_and_reindex(self):
        # Kill only the fixture process, after retirement and before index refresh.
        code = ("import os,sqlite3,sys; sys.path.insert(0,sys.argv[1]); from provenance_trial import retire; "
                "db=sqlite3.connect(sys.argv[2]); os._exit(73 if retire(db)==1 else 1)")
        result = subprocess.run([sys.executable, "-I", "-B", "-c", code, Path(__file__).resolve().parent, self.copy],
                                cwd=self.copy.parent, timeout=10)
        self.assertEqual(result.returncode, 73)
        with closing(sqlite3.connect(self.copy)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM lookup").fetchone()[0], 4)
            keep = {"open", "unknown", "durable"}
            self.assertEqual(visible(db), keep)
            self.assertTrue(rollback(db, self.manifest))
            self.assertEqual(retire(db), 0)
            with db:
                rebuild(db)
            self.assertEqual(visible(db), keep)
            self.assertEqual({row[0] for row in db.execute("SELECT id FROM lookup")}, keep)
            rows = db.execute("SELECT id, generation, format, body FROM record").fetchall()
            self.assertEqual(set(rows), {(key, 7, 1, key.encode()) for key in self.manifest})
