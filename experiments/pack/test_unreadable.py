"""AT-02: offline, single-ledger recovery units in disposable directories."""
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import source_repo
import test_trial as pack
import trial
from recover_unit import recover


# As in test_runtime.test_upgrade_with_ambiguous_claim_keeps_one_launch_and_its_budget,
# the child really runs. Lose the reply before the receiver records its start.
PROBE = """
import json, subprocess, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "unharness"))
import runtime as r
marker = Path(sys.argv[2])
spawn = subprocess.Popen
def lost(*args, **kwargs):
    with spawn(*args, **kwargs) as child:
        assert child.wait(timeout=15) == 0
    raise OSError("reply lost")
r.COMMANDS["test"] = ("-c", "import sys; open(sys.argv[1], 'ab').write(b'x')", str(marker))
if sys.argv[3] == "lose":
    subprocess.Popen = lost
receiver = r.Receiver(Path("ledger.db"), *json.loads(Path("settings.json").read_bytes()))
print(json.dumps(receiver.dispatch("pending")))
"""


class Unreadable(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.base = Path(tmp.name)
        repo, sha = source_repo.candidate()
        cls.a_pack = trial.build(repo, sha, cls.base)
        cls.a = pack.digest(cls.a_pack)
        files = trial._verified(cls.a_pack, cls.a)
        files["unharness/runtime.py"] += b"\nif :\n"
        cls.b_pack = trial._archive(sha, files, "syntax-error")
        cls.b = pack.digest(cls.b_pack)

    def unit(self, project, unreadable=True):
        p = pack.PackTrial()
        p.good, p.a, p.bad, p.b = self.a_pack, self.a, self.b_pack, self.b
        self.addCleanup(p.doCleanups)
        p.setUp()
        p.settings.write_text(json.dumps(["tenant", "contract", project, "worker"]), "utf8")
        p.python("-c", pack.REGISTER, p.root / self.a)
        done = json.loads(p.cli("dispatch", "done").stdout)
        self.assertEqual((done["state"], done["code"]), ("finished", 0))
        marker = self.base / (project + ".starts")
        p.python("-c", """
import json, sqlite3, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "unharness"))
import runtime as r
with sqlite3.connect("ledger.db") as db:
    ticket, = db.execute("SELECT ticket FROM tasks WHERE op='pending'").fetchone()
r.Control(Path("ledger.db")).grant(r.Ticket(**json.loads(ticket)), enabled=True, expires=r.now_ms()+60000)
""", p.root / self.a)
        if unreadable:
            result = p.python("-c", PROBE, p.root / self.a, marker, "lose")
            self.assertEqual(json.loads(result.stdout), {"state": "reconcile"})
            self.assertEqual(marker.read_bytes(), b"x")
        receipts = {"done": done}
        if unreadable:
            receipts["pending"] = json.loads(p.cli("status", "pending").stdout)
            self.assertEqual(receipts["pending"]["state"], "claimed")
        p.update()
        backup = self.base / (project + ".db")
        shutil.copyfile(p.db, backup)
        if unreadable:
            with closing(sqlite3.connect(p.db)) as db, db:
                db.execute("ALTER TABLE launches RENAME COLUMN code TO result_v2")
        pins = dict(pointer=p.current(), settings=pack.digest(p.settings.read_bytes()),
                    source=pack.digest(p.db.read_bytes()), backup=pack.digest(backup.read_bytes()),
                    receipts=receipts)
        before = p.inventory()
        self.addCleanup(lambda: self.assertEqual(p.inventory(), before))
        return p, backup, pins, marker

    def test_switch_alone_does_not_prove_readability(self):
        p, _, _, _ = self.unit("switch")
        root = self.base / "switch-copy"
        shutil.copytree(p.root, root)
        record = trial.restore(root, self.b, 2, self.a, self.a_pack)
        self.assertEqual(record["active"], self.a)
        result = p.python(root / self.a / "unharness/runtime.py", root / "ledger.db",
                          *json.loads(p.settings.read_bytes()), "status", "done")
        self.assertEqual(json.loads(result.stdout), {"state": "reconcile"})

    def attempt(self, p, backup, target, pins, expected):
        def image():
            return (backup.read_bytes(), backup.stat().st_mtime_ns) if backup.exists() else None
        before = image()
        self.assertEqual(recover(p.root, backup, target, pins), expected)
        self.assertEqual(image(), before)
        self.assertEqual(target.exists(), expected == "restored")

    def test_bad_backups_hold_only_their_unit_then_valid_copy_keeps_claim(self):
        p, backup, pins, marker = self.unit("affected")
        target = self.base / "affected-copy"
        good = backup.read_bytes()
        for name, data in [("missing", None), ("damaged", b"!" + good[1:]),
                           ("truncated", good[:len(good) // 2])]:
            with self.subTest(name=name):
                path = self.base / name
                if data is not None:
                    path.write_bytes(data)
                self.attempt(p, path, target, pins, "held")
                self.assertEqual(marker.read_bytes(), b"x")

        other, _, other_pins, other_marker = self.unit("independent", unreadable=False)
        copy = self.base / "independent-copy"
        self.attempt(other, self.base / "missing", copy, other_pins, "restored")
        self.assertFalse(target.exists())
        result = self.dispatch(other, copy, other_marker)
        self.assertEqual((result["state"], result["code"]), ("finished", 0))
        self.assertEqual(other_marker.read_bytes(), b"x")

        self.attempt(p, backup, target, pins, "restored")
        self.assertEqual((target / "settings.json").read_bytes(), p.settings.read_bytes())
        self.assertEqual((target / "ledger.db").read_bytes(), good)
        for _ in range(2):
            self.assertEqual(self.dispatch(p, target, marker), pins["receipts"]["pending"])
        self.assertEqual(marker.read_bytes(), b"x")
        self.assertEqual((target / "ledger.db").read_bytes(), good)

    def dispatch(self, p, target, marker):
        # Run the probe with the restored copy as cwd, never the original.
        with patch.object(p, "root", target):
            return json.loads(p.python("-c", PROBE, target / self.a, marker, "retry").stdout)

    def test_matching_hash_cannot_replace_missing_claim_or_confirm_wrong_receipt(self):
        p, backup, pins, marker = self.unit("partial")
        changed = self.base / "changed-source"
        shutil.copytree(p.root, changed)
        with closing(sqlite3.connect(changed / "ledger.db")) as db, db:
            db.execute("UPDATE launches SET result_v2=1 WHERE op='done'")
        with patch.object(p, "root", changed):
            self.attempt(p, backup, self.base / "partial-copy",
                         pins | {"source": pack.digest((changed / "ledger.db").read_bytes())}, "held")
        for name, sql in [("lost", "DELETE FROM launches WHERE op='pending'"),
                          ("wrong", "UPDATE launches SET code=1 WHERE op='done'")]:
            with self.subTest(name=name):
                path = self.base / name
                shutil.copyfile(backup, path)
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute(sql)
                self.attempt(p, path, self.base / "partial-copy",
                             pins | {"backup": pack.digest(path.read_bytes())}, "held")
                self.assertEqual(marker.read_bytes(), b"x")

    def variant(self, p, backup, pins, name, *, source=(), kept=(), receipts=None):
        """Independently edited copies whose digests are pinned again."""
        root, copy = self.base / name, self.base / (name + ".db")
        shutil.copytree(p.root, root)
        shutil.copyfile(backup, copy)
        for path, statements in [(root / "ledger.db", source), (copy, kept)]:
            with closing(sqlite3.connect(path)) as db, db:
                for sql in statements:
                    self.assertGreater(db.execute(sql).rowcount, 0, sql)
        return root, copy, pins | {
            "source": pack.digest((root / "ledger.db").read_bytes()),
            "backup": pack.digest(copy.read_bytes()), "receipts": receipts or pins["receipts"]}

    def test_recorded_pack_is_enough_without_the_host_copy(self):
        p, backup, pins, _ = self.unit("recorded")
        root, copy, pins = self.variant(p, backup, pins, "recorded-source")
        (root / "A.zip").unlink()
        self.assertEqual(recover(root, copy, self.base / "recorded-copy", pins), "restored")

    def test_every_recorded_state_can_be_restored(self):
        p, backup, pins, _ = self.unit("states")
        for state in ("historical", "stopped", "timeout", "unused"):
            with self.subTest(state=state):
                sql = [f"UPDATE launches SET state='{state}' WHERE op='done'"]
                receipts = pins["receipts"] | {"done": pins["receipts"]["done"] | {"state": state}}
                root, copy, changed = self.variant(p, backup, pins, state, source=sql, kept=sql,
                                                   receipts=receipts)
                self.assertEqual(recover(root, copy, self.base / (state + "-copy"), changed), "restored")

    def test_other_differences_between_source_and_backup_are_held(self):
        p, backup, pins, _ = self.unit("differences")
        for name, source, kept in [
                ("owner", ["UPDATE launches SET actor='other' WHERE op='done'"], []),
                ("budget", [], ["UPDATE budgets SET capacity=99"]),
                ("revoked", ["UPDATE live SET enabled=0"], []),
                ("hidden", ["INSERT INTO hidden_history SELECT ns,actor,'old' FROM tasks WHERE op='done'"], []),
                ("reservation", [], ["UPDATE launches SET reservation='lease-9' WHERE op='pending'"])]:
            with self.subTest(name=name):
                root, copy, changed = self.variant(p, backup, pins, name, source=source, kept=kept)
                target = self.base / (name + "-copy")
                self.assertEqual(recover(root, copy, target, changed), "held")
                self.assertFalse(target.exists())

    def test_incomplete_or_malformed_pins_are_held(self):
        p, backup, pins, _ = self.unit("pins")
        target = self.base / "pins-copy"
        cases = [{k: v for k, v in pins.items() if k != name} for name in pins]
        cases += [pins | {"receipts": bad} for bad in (None, [], ["done"], {"done": None}, {"done": {}},
                                                      {"done": {"state": []}})]
        for case in cases:
            with self.subTest(case=case):
                self.attempt(p, backup, target, case, "held")


if __name__ == "__main__":
    unittest.main()
