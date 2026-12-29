"""Run with python -B experiments/pack/test_stale_backup.py."""
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest

import source_repo
import stale_backup as recovery
import test_trial as pack
import trial

ERASED = "deleted-payload-47e6a1ef"
EVENTS = [[2, "revoke", "p"], [3, "withdraw", "v"], [4, "erase", "d"]]
KEYS = [("grant", "p"), ("version", "v"), ("content", "d")]


def snapshot(root):
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in root.iterdir()}


class StaleBackup(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        repo, sha = source_repo.candidate()
        cls.good = trial.build(repo, sha, Path(tmp.name))
        cls.a = pack.digest(cls.good)
        files = trial._verified(cls.good, cls.a)
        files["unharness/runtime.py"] += b"\nif :\n"
        cls.bad = trial._archive(sha, files, "syntax-error")
        cls.b = pack.digest(cls.bad)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sources = Path(tmp.name)
        self.backup = self.sources / "old"
        self.latest = self.sources / "latest"
        self.other = self.sources / "other"
        scopes = {}
        for scope, payload in [("A", ERASED), ("B", "public")]:
            scopes[scope] = dict(settings=scope, receipts=["done-" + scope], values={
                "grant": {"p": "assign", "safe": "keep"}, "version": {"v": "release"},
                "content": {"d": payload}})
        self.backup.write_text(json.dumps(dict(generation=1, scopes=scopes)), "utf8")
        source = pack.digest(self.backup.read_bytes())
        self.log = dict(backup=source, scope="A", events=EVENTS)
        self.latest.write_text(json.dumps(self.log), "utf8")
        self.other.write_text(json.dumps(dict(backup=source, scope="B",
                              events=[[i, "unchanged", None] for i in range(2, 5)])), "utf8")
        self.pins = dict(backup=source, heads={"A": (4, pack.digest(self.latest.read_bytes())),
                                              "B": (4, pack.digest(self.other.read_bytes()))})

        runner = self.runner = pack.PackTrial()
        runner.good, runner.a, runner.bad, runner.b = self.good, self.a, self.bad, self.b
        self.addCleanup(runner.doCleanups)
        runner.setUp()
        runner.settings.write_bytes(b'["tenant","contract","project","worker"]')
        runner.python("-c", pack.REGISTER, runner.root / self.a)
        self.done = json.loads(runner.cli("dispatch", "done").stdout)
        self.assertEqual(self.done["state"], "finished")
        runner.update()
        self.restored = trial.restore(runner.root, self.b, 2, self.a, self.good)
        self.assertEqual(self.restored["active"], self.a)

    def begin(self):
        before = snapshot(self.sources)
        self.addCleanup(lambda: self.assertEqual(snapshot(self.sources), before))
        self.db = recovery.begin(self.runner.root, self.restored, self.backup, self.pins)
        self.addCleanup(self.db.close)
        self.check_scope("A", "held")
        self.check_files()

    def check_files(self):
        for path in self.runner.root.rglob("*"):
            if path.is_file():
                self.assertNotIn(ERASED.encode(), path.read_bytes(), str(path))
        self.assertEqual(self.db.execute("SELECT settings,receipts FROM copies ORDER BY scope").fetchall(),
                         [("A", '["done-A"]'), ("B", '["done-B"]')])
        self.assertEqual(json.loads(self.runner.cli("status", "done").stdout), self.done)

    def check_scope(self, scope, state):
        for (kind, key), value in zip(KEYS, ["assign", "release", "public"]):
            self.assertEqual(recovery.access(self.db, scope, kind, key),
                             (state, value if state == "allowed" else None))

    def unrelated(self):
        self.assertEqual(recovery.reconcile(self.db, "B", self.backup, self.other), "applied")
        self.check_scope("B", "allowed")

    def test_replay_and_reopen(self):
        self.begin()
        self.unrelated()
        for _ in range(2):
            self.assertEqual(recovery.reconcile(self.db, "A", self.backup, self.latest), "applied")
            self.db.close()
            self.db = sqlite3.connect(self.runner.root / "restored.sqlite")
            self.addCleanup(self.db.close)
            self.check_scope("A", "denied")
            self.assertEqual(recovery.access(self.db, "A", "grant", "safe"), ("allowed", "keep"))
            self.check_scope("B", "allowed")
            self.check_files()

    def test_missing_unreadable_wrong_digest_and_retry(self):
        self.begin()
        self.unrelated()
        for path in [self.sources / "absent", self.sources, self.other, self.backup]:
            self.assertEqual(recovery.reconcile(self.db, "A", self.backup, path), "held")
            self.check_scope("A", "held")
            self.check_scope("B", "allowed")
        self.check_files()
        self.assertEqual(recovery.reconcile(self.db, "A", self.backup, self.latest), "applied")
        self.check_scope("A", "denied")
        self.check_files()

    def test_no_trusted_head(self):
        del self.pins["heads"]["A"]
        self.begin()
        self.assertEqual(recovery.reconcile(self.db, "A", self.backup, self.latest), "held")
        self.check_scope("A", "held")
        self.unrelated()
        self.check_files()

    def test_invalid_history_even_with_matching_digest(self):
        self.begin()
        self.unrelated()
        bad = [b"{", b'{"scope":"A","scope":"B"}', b'[]']
        for change in [dict(scope="B"), dict(backup="other"), dict(events=EVENTS[:-1]),
                       dict(events=EVENTS[::-1]), dict(events=EVENTS[:2] + [[5, "erase", "d"]]),
                       dict(events=EVENTS[:2] + [[4, "erase", "unknown"]]),
                       dict(events=EVENTS[:2] + [[4, "unknown", "d"]])]:
            bad.append(json.dumps(self.log | change).encode())
        for head, data in [(4, body) for body in bad] + [(1, self.latest.read_bytes())]:
            with self.subTest(head=head, data=data):
                path = self.runner.root / "malformed.log"
                path.write_bytes(data)
                with self.db:
                    self.db.execute("UPDATE copies SET generation=?,digest=? WHERE scope='A'",
                                    (head, pack.digest(data)))
                self.assertEqual(recovery.reconcile(self.db, "A", self.backup, path), "held")
                self.check_scope("A", "held")
                self.check_scope("B", "allowed")
                self.assertEqual(path.read_bytes(), data)
        self.check_files()

    def test_outdated_pack_or_wrong_backup(self):
        for pointer, backup in [(self.restored | {"generation": 1}, self.backup),
                                (self.restored, self.latest)]:
            with self.assertRaises(ValueError):
                recovery.begin(self.runner.root, pointer, backup, self.pins)
            self.assertFalse((self.runner.root / "restored.sqlite").exists())

    def test_recovery_that_kept_user_edits(self):
        root = self.runner.root
        shutil.rmtree(root / self.b)
        (root / self.a / "docs/design/index.md").write_text("mine", "utf8")
        moved = trial.install(root, self.bad, self.b)
        self.restored = trial.restore(root, self.b, moved["generation"], self.a, self.good)
        self.assertNotIn("unapplied", self.restored)
        self.assertEqual((trial.workspace(root, self.restored) / "docs/design/index.md").read_bytes(), b"mine")
        self.begin()
        self.assertEqual(recovery.reconcile(self.db, "A", self.backup, self.latest), "applied")
        self.check_scope("A", "denied")

    def rewrite(self, change):
        """A backup and logs whose digests match, but whose content differs."""
        old = json.loads(self.backup.read_bytes())
        change(old)
        self.backup.write_text(json.dumps(old), "utf8")
        source = self.pins["backup"] = pack.digest(self.backup.read_bytes())
        self.log["backup"] = source
        self.latest.write_text(json.dumps(self.log), "utf8")
        self.other.write_text(json.dumps(json.loads(self.other.read_bytes()) | {"backup": source}), "utf8")
        for scope, path in [("A", self.latest), ("B", self.other)]:
            self.pins["heads"][scope] = (self.pins["heads"][scope][0], pack.digest(path.read_bytes()))

    def test_failed_begin_leaves_nothing_and_can_be_retried(self):
        good = self.backup.read_bytes()
        self.rewrite(lambda old: old["scopes"]["B"].pop("settings"))
        with self.assertRaises(KeyError):
            recovery.begin(self.runner.root, self.restored, self.backup, self.pins)
        self.assertFalse((self.runner.root / "restored.sqlite").exists())
        self.backup.write_bytes(good)
        self.rewrite(lambda old: None)
        self.begin()
        self.unrelated()

    def test_unknown_or_malformed_values_hold_only_their_scope(self):
        self.log["events"] = [[i, "unchanged", None] for i in range(2, 5)]
        good = self.backup.read_bytes()
        for extra in [{"secret": {"leak": ERASED}}, {"grant": ["p"]}, {"grant": {"p": 1}}]:
            with self.subTest(extra=extra):
                self.backup.write_bytes(good)
                self.rewrite(lambda old: old["scopes"]["A"]["values"].update(extra))
                db = recovery.begin(self.runner.root, self.restored, self.backup, self.pins)
                try:
                    self.assertEqual(recovery.reconcile(db, "A", self.backup, self.latest), "held")
                    self.assertEqual(recovery.access(db, "A", "secret", "leak"), ("held", None))
                    self.assertEqual(recovery.reconcile(db, "B", self.backup, self.other), "applied")
                finally:
                    db.close()
                    (self.runner.root / "restored.sqlite").unlink()

    def test_confirmed_unchanged_backup(self):
        self.log["events"] = []
        self.rewrite(lambda old: None)
        self.pins["heads"]["A"] = (1, self.pins["heads"]["A"][1])
        self.begin()
        self.assertEqual(recovery.reconcile(self.db, "A", self.backup, self.latest), "applied")
        self.assertEqual(recovery.access(self.db, "A", "grant", "p"), ("allowed", "assign"))


if __name__ == "__main__":
    unittest.main()
