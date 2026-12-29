"""Run with python -B experiments/pack/test_trial.py from this repository."""
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import source_repo
import trial

REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "tools"), str(REPO / "unharness")]

# Supervisor fixture, executed with only the installed tree and Python's standard library.
REGISTER = """
import json, sys
from dataclasses import replace
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "unharness"))
import runtime as r
from route import SAMPLE, compile_plan, demo, read
plan = compile_plan(read(SAMPLE))
ids = json.loads(Path("settings.json").read_bytes())
ticket = r.Ticket(*ids, "done", "demo", r.revision(plan), r.baseline(),
                  "test", "worker-1", "lease-1", "weekly")
ctrl = r.Control(Path("ledger.db"))
ctrl.publish(ticket, plan, demo(plan))
ctrl.limit(ticket, 2)
ctrl.register(ticket)
ctrl.grant(ticket, enabled=True, expires=r.now_ms()+60000)
ctrl.register(replace(ticket, operation="pending", reservation="lease-2"))
"""

SWITCH = """
import os, runpy, sqlite3, sys
from pathlib import Path
install = runpy.run_path("outside.py")["install"]
replace = os.replace
def interrupt(src, dst):
    probe = sqlite3.connect("switch.sqlite", timeout=0)
    try:
        probe.execute("BEGIN IMMEDIATE")
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
            raise
    else:
        raise AssertionError("switch is not locked")
    finally:
        probe.close()
    if sys.argv[1] == "after":
        replace(src, dst)
    os._exit(73)
if sys.argv[1] == "unpack":
    write = Path.write_bytes
    def stop_after_file(path, body):
        write(path, body)
        os._exit(73)
    Path.write_bytes = stop_after_file
else:
    os.replace = interrupt
install(Path.cwd(), Path("B.zip").read_bytes(), sys.argv[2])
"""

RESTORE = """
import json, runpy, sys
from pathlib import Path
restore = runpy.run_path("outside.py")["restore"]
print(json.dumps(restore(Path.cwd(), sys.argv[1], int(sys.argv[2]), sys.argv[3],
                         Path("A.zip").read_bytes())))
"""

INSTALL = """
import json, runpy, sys
from pathlib import Path
install = runpy.run_path("outside.py")["install"]
print(json.dumps(install(Path.cwd(), Path(sys.argv[1]).read_bytes(), sys.argv[2])))
"""

# Both children must finish checking their trees from the same starting generation.
# Let the first publish before the second resumes, even on a slow machine.
RACE = """
import json, runpy, sys, time
from pathlib import Path
api = runpy.run_path("outside.py")
role, action, site, target, active, previous = sys.argv[1:]
root = Path(site)
check = api["_check_tree"]
def wait_for(name):
    deadline = time.monotonic() + 45
    while not Path(name).exists():
        if time.monotonic() > deadline:
            raise TimeoutError(name)
        time.sleep(0.01)
def barrier(folder, files):
    check(folder, files)
    Path(role + ".ready").touch()
    wait_for("second.ready" if role == "first" else "first.done")
api["install"].__globals__["_check_tree"] = barrier
if action == "restore":
    result = api["restore"](root, active, 2, previous, Path("A.zip").read_bytes())
else:
    result = api["install"](root, Path(action + ".zip").read_bytes(), target)
Path(role + ".done").touch()
print(json.dumps(result))
"""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checkout_inputs():
    """Read the expected contents without Git or the builder."""
    import runtime
    return {path.relative_to(REPO).as_posix(): path.read_bytes()
            for path in runtime.input_paths() if path.is_file()}


class PackTrial(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        repo, cls.sha = source_repo.candidate()
        cls.good = trial.build(repo, cls.sha, root)
        cls.a = digest(cls.good)
        if cls.good != trial.build(repo, cls.sha, root):
            raise AssertionError("non-reproducible pack")
        with zipfile.ZipFile(io.BytesIO(cls.good)) as pack:
            manifest = json.loads(pack.read("manifest.json"))
            if manifest["commit"] != cls.sha or manifest["fault"] is not None:
                raise AssertionError("wrong source")
            cls.files = {name: pack.read(name) for name in manifest["files"]}
        # B is a labelled fault injection on the real artifact, never a release.
        damaged = dict(cls.files)
        damaged["unharness/runtime.py"] += b"\nif : # injected syntax error\n"
        cls.bad = trial._archive(cls.sha, damaged, "syntax-error")
        cls.b = digest(cls.bad)
        if cls.files != checkout_inputs():
            raise AssertionError("pack differs from the inputs declared by this checkout")
        print("files", len(cls.files), "A", cls.a, "B", cls.b)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pointer = self.root / "current.json"
        self.db = self.root / "ledger.db"
        self.settings = self.root / "settings.json"
        shutil.copyfile(trial.__file__, self.root / "outside.py")
        (self.root / "A.zip").write_bytes(self.good)
        (self.root / "B.zip").write_bytes(self.bad)
        trial.install(self.root, self.good, self.a)
        self.assertEqual(self.current(), dict(active=self.a, generation=1, previous=None))

    def current(self):
        return json.loads(self.pointer.read_bytes())

    def python(self, *args, code=0):
        env = {"SystemRoot": os.environ["SystemRoot"]} if os.name == "nt" else {}
        result = subprocess.run([sys.executable, "-I", "-S", "-B", *args], cwd=self.root,
                                env=env, capture_output=True, timeout=90)
        self.assertEqual(result.returncode, code, result.stderr)
        return result

    def cli(self, command, op, code=0):
        record = self.current()
        entry = self.root / record.get("directory", record["active"]) / "unharness/runtime.py"
        return self.python(entry, self.db, *json.loads(self.settings.read_bytes()),
                           command, op, code=code)

    def update(self, **details):
        trial.install(self.root, self.bad, self.b)
        self.assertEqual(self.current(), dict(active=self.b, generation=2, previous=self.a, **details))

    def recover(self, generation=2, code=0):
        return self.python("-c", RESTORE, self.b, str(generation), self.a, code=code)

    def test_round_trip(self):
        settings = b'["tenant","contract","project","worker"]'
        self.settings.write_bytes(settings)
        self.python("-c", REGISTER, self.root / self.current()["active"])
        done = json.loads(self.cli("dispatch", "done").stdout)
        self.assertEqual((done["state"], done["code"]), ("finished", 0))
        with closing(sqlite3.connect(self.db)) as db:
            tasks = db.execute("SELECT * FROM tasks ORDER BY op").fetchall()
            self.assertEqual([t[2] for t in tasks], ["done", "pending"])
        self.update()
        for command, op in (("status", "done"), ("dispatch", "recovery")):
            self.assertIn(b"SyntaxError", self.cli(command, op, code=1).stderr)
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("CREATE TABLE notes(body TEXT)")
            db.execute("INSERT INTO notes VALUES('after switch')")
        self.recover()
        self.assertEqual(self.current(), dict(active=self.a, generation=3, previous=self.b))
        trial._check_tree(self.root / self.a, self.files)
        self.assertEqual(self.settings.read_bytes(), settings)
        self.assertEqual(json.loads(self.cli("status", "done").stdout), done)
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT * FROM tasks ORDER BY op").fetchall(), tasks)
            self.assertEqual(db.execute("SELECT op FROM launches").fetchall(), [("done",)])
            self.assertEqual(db.execute("SELECT * FROM notes").fetchall(), [("after switch",)])

    def test_exit_before_replace(self):
        self.python("-c", SWITCH, "before", self.b, code=73)
        self.assertEqual(self.current(), dict(active=self.a, generation=1, previous=None))
        trial._check_tree(self.root / self.a, self.files)

    def test_exit_after_replace(self):
        self.python("-c", SWITCH, "after", self.b, code=73)
        self.assertEqual(self.current(), dict(active=self.b, generation=2, previous=self.a))
        self.recover()
        self.assertEqual(self.current(), dict(active=self.a, generation=3, previous=self.b))

    def inventory(self):
        return {p: (p.stat().st_mtime_ns, digest(p.read_bytes()))
                for p in self.root.rglob("*") if p.is_file()}

    def test_retry_before_replace(self):
        self.python("-c", SWITCH, "before", self.b, code=73)
        self.update()

    def race(self, first, second, *, initial=False):
        other = dict(self.files)
        other["unharness/runtime.py"] += b"\n# concurrent update C\n"
        candidate = trial._archive(self.sha, other, "comment-only")
        (self.root / "C.zip").write_bytes(candidate)
        packs = {"B": self.bad, "C": candidate, "restore": self.good}
        site = self.root
        if initial:
            site = self.root / "empty"
            site.mkdir()
        prior = None if initial else self.current()

        def run(role, action):
            result = self.python("-c", RACE, role, action, site, digest(packs[action]), self.b, self.a)
            return json.loads(result.stdout)

        with ThreadPoolExecutor(2) as pool:
            winner = pool.submit(run, "first", first)
            loser = pool.submit(run, "second", second)
            record = winner.result()
            held = loser.result()
        target = digest(packs[first])
        self.assertEqual(record, dict(active=target, generation=prior["generation"] + 1 if prior else 1,
                                      previous=prior["active"] if prior else None))
        self.assertEqual(json.loads((site / "current.json").read_bytes()), record)
        self.assertIsNone(held)
        trial._check_tree(site / target, trial._verified(packs[first], target))

    def test_race_initial(self):
        self.race("C", "B", initial=True)

    def test_race_updates(self):
        self.race("C", "B")

    def test_race_same_update(self):
        self.race("C", "C")

    def test_race_restore_loses(self):
        self.update()
        self.race("C", "restore")

    def test_race_update_loses(self):
        self.update()
        self.race("restore", "C")

    def test_retry_during_unpack(self):
        self.python("-c", SWITCH, "unpack", self.b, code=73)
        self.assertEqual(self.current(), dict(active=self.a, generation=1, previous=None))
        trial._check_tree(self.root / self.a, self.files)
        self.assertFalse((self.root / self.b).exists())
        partial, = self.root.glob(".unpack-*")
        item, = (p for p in partial.rglob("*") if p.is_file())
        original = item.read_bytes()
        self.update()
        self.assertEqual(item.read_bytes(), original)

    def test_retry_after_replace(self):
        self.python("-c", SWITCH, "after", self.b, code=73)
        before = self.inventory()
        self.update()
        self.assertEqual(self.inventory(), before)
        self.recover()

    def test_reinstall_good_pack(self):
        self.update()
        trial.install(self.root, self.good, self.a)
        self.assertEqual(self.current(), dict(active=self.a, generation=3, previous=self.b))
        self.settings.write_bytes(b'["tenant","contract","project","worker"]')
        self.python("-c", REGISTER, self.root / self.current()["active"])
        result = json.loads(self.cli("dispatch", "done").stdout)
        self.assertEqual((result["state"], result["code"]), ("finished", 0))

    def test_changed_or_extra_content(self):
        self.python("-c", SWITCH, "before", self.b, code=73)
        folder = self.root / self.b
        # Same byte count as the original, but different contents.
        entry = folder / "unharness/runtime.py"
        original = entry.read_bytes()
        for path, body in ((entry, b"!" + original[1:]), (folder / "extra", b"user")):
            with self.subTest(name=path.name):
                path.write_bytes(body)
                before = self.inventory()
                with self.assertRaisesRegex(ValueError, "installed files differ"):
                    trial.install(self.root, self.bad, self.b)
                self.assertEqual(self.inventory(), before)
                if path == entry:
                    entry.write_bytes(original)

    def test_retry_after_restore(self):
        self.update()
        self.recover()
        trial.install(self.root, self.bad, self.b)
        self.assertEqual(self.current(), dict(active=self.b, generation=4, previous=self.a))
        self.settings.write_bytes(b'["tenant","contract","project","worker"]')
        self.assertIn(b"SyntaxError", self.cli("status", "done", code=1).stderr)

    def test_old_generation(self):
        self.update()
        before = self.inventory()
        self.assertIsNone(json.loads(self.recover(1).stdout))
        self.assertEqual(self.inventory(), before)

    def user_cycle(self, path, kind):
        def verify(folder):
            if kind == "deleted":
                self.assertFalse((folder / path).exists())
            else:
                self.assertEqual((folder / path).read_bytes(), b"user change")

        a, b = self.root / self.a, self.root / self.b
        if kind == "deleted":
            (a / path).unlink()
        else:
            (a / path).write_bytes(b"user change")
        before = self.inventory()
        retry = trial.install(self.root, self.good, self.a)
        self.assertEqual(retry["changes"], {path: kind})
        self.assertEqual(self.inventory(), before)
        update = trial.install(self.root, self.bad, self.b)
        self.assertEqual(update["changes"], {path: kind})
        verify(a)
        verify(b)
        self.settings.write_bytes(b'["tenant","contract","project","worker"]')
        self.assertIn(b"SyntaxError", self.cli("status", "done", code=1).stderr)
        restored = json.loads(self.recover().stdout)
        self.assertNotIn("unapplied", restored)
        verify(trial.workspace(self.root, restored))
        verify(a)
        verify(b)
        clean = self.root / self.current()["directory"]
        trial._check_tree(clean, self.files)
        self.python("-c", REGISTER, clean)
        result = json.loads(self.cli("dispatch", "done").stdout)
        self.assertEqual((result["state"], result["code"]), ("finished", 0))

    def test_user_edit(self):
        self.user_cycle("docs/design/index.md", "edited")

    def test_user_add(self):
        self.user_cycle("notes.txt", "added")

    def test_user_delete(self):
        self.user_cycle("docs/design/index.md", "deleted")

    def test_unapplied_after_recovery(self):
        path = "docs/design/index.md"
        (self.root / self.a / path).write_bytes(b"user edit")
        self.update(shared={path: digest(b"user edit")})
        (self.root / self.b / path).write_bytes(b"other edit")
        pending = {self.a: {path: "edited"}, self.b: {path: "edited"}}
        restored = json.loads(self.recover().stdout)
        self.assertEqual(restored["unapplied"], pending)
        files = dict(self.files)
        files["unharness/runtime.py"] += b"\n# fixed C\n"
        pack = trial._archive(self.sha, files, "comment-only")
        (self.root / "C.zip").write_bytes(pack)
        c = digest(pack)
        update = json.loads(self.python("-c", INSTALL, "C.zip", c).stdout)
        self.assertEqual(update["unapplied"], pending)
        self.assertEqual(self.current()["active"], c)
        self.assertEqual((self.root / c / path).read_bytes(), self.files[path])
        retry = json.loads(self.python("-c", INSTALL, "C.zip", c).stdout)
        self.assertEqual(retry, update)
        (trial.workspace(self.root, restored) / "later.txt").write_bytes(b"another edit")
        (trial.workspace(self.root, update) / "new.txt").write_bytes(b"later")
        again = json.loads(self.python("-c", RESTORE, c, "4", self.a).stdout)
        work = trial.workspace(self.root, again)
        self.assertEqual((work / "later.txt").read_bytes(), b"another edit")
        self.assertEqual((work / "new.txt").read_bytes(), b"later")
        self.assertEqual(again["unapplied"], pending)
        self.assertEqual(self.current()["unapplied"], pending)
        self.assertEqual(self.current()["active"], self.a)

    def test_unapplied_on_rejected_reinstall(self):
        (self.root / self.a / "notes.txt").write_bytes(b"keep")
        self.update(shared={"notes.txt": digest(b"keep")})
        (self.root / self.b / "notes.txt").write_bytes(b"conflict")
        pending = json.loads(self.recover().stdout)["unapplied"]
        before = self.inventory()
        error = self.python("-c", INSTALL, "B.zip", self.b, code=1).stderr
        self.assertIn(b"installed files differ", error)
        self.assertIn(json.dumps({"unapplied": pending}).encode(), error)
        self.assertEqual(self.inventory(), before)

    def test_directory_last_file(self):
        self.user_cycle("experiments/research_quality/evidence.py", "deleted")
        for version in (self.a, self.b):
            self.assertTrue((self.root / version / "experiments/research_quality").is_dir())

    def test_directory_added(self):
        name = "my_empty_dir"
        (self.root / self.a / name).mkdir()
        update = trial.install(self.root, self.bad, self.b)
        restored = json.loads(self.recover().stdout)
        change = {name + "/": "added"}
        self.assertEqual(update["changes"], change)
        self.assertNotIn("unapplied", restored)
        self.assertTrue((trial.workspace(self.root, restored) / name).is_dir())
        for version in (self.a, self.b):
            self.assertTrue((self.root / version / name).is_dir())
        trial._check_tree(self.root / self.current()["directory"], self.files)

    def test_directory_in_inactive_target(self):
        self.python("-c", SWITCH, "before", self.b, code=73)
        extra = self.root / self.b / "extra"
        extra.mkdir()
        before = self.inventory()
        with self.assertRaisesRegex(ValueError, "installed files differ"):
            trial.install(self.root, self.bad, self.b)
        self.assertTrue(extra.is_dir())
        self.assertEqual(self.inventory(), before)

    def test_directory_added_during_update(self):
        publish = trial._publish

        def add_then_publish(*args):
            (self.root / self.a / "late").mkdir()
            return publish(*args)

        with patch.object(trial, "_publish", add_then_publish):
            result = trial.install(self.root, self.bad, self.b)
        self.assertEqual(result, dict(state="held", folder=self.a, changes={"late/": "added"}))
        self.assertEqual(self.current()["active"], self.a)

    def test_user_conflict(self):
        name = "unharness/runtime.py"
        (self.root / self.a / name).write_bytes(b"user edit")
        before = self.inventory()
        result = trial.install(self.root, self.bad, self.b)
        self.assertEqual(result, dict(state="held", changes={name: "edited"}, conflicts=[name]))
        self.assertEqual(self.inventory(), before)

    def test_user_changes_after_switch(self):
        self.update()
        b = self.root / self.b
        (b / "notes.txt").write_bytes(b"new")
        (b / "unharness/runtime.py").write_bytes(b"changed")
        (b / "docs/design/index.md").unlink()
        before = trial._tree(b)
        result = json.loads(self.recover().stdout)
        self.assertEqual(result["unapplied"], {self.b: {"unharness/runtime.py": "edited"}})
        work = trial.workspace(self.root, result)
        self.assertEqual((work / "notes.txt").read_bytes(), b"new")
        self.assertFalse((work / "docs/design/index.md").exists())
        trial._check_tree(trial._active(self.root, result), self.files)
        self.assertEqual(trial._tree(b), before)
        self.assertEqual(self.current()["active"], self.a)

    def test_recover_without_candidate(self):
        self.update()
        (self.root / self.b).rename(self.root / "offline")
        result = json.loads(self.recover().stdout)
        self.assertEqual(result["unapplied"], {self.b: {".": "unverified"}})
        self.assertEqual(self.current()["active"], self.a)
        trial._check_tree(self.root / self.a, self.files)

    def test_user_edit_during_update(self):
        name = "docs/design/index.md"
        path = self.root / self.a / name
        publish = trial._publish

        def edit_then_publish(*args):
            path.write_bytes(b"late")
            return publish(*args)

        with patch.object(trial, "_publish", edit_then_publish):
            result = trial.install(self.root, self.bad, self.b)
        self.assertEqual(result, dict(state="held", folder=self.a, changes={name: "edited"}))
        self.assertEqual(path.read_bytes(), b"late")
        self.assertEqual(self.current()["active"], self.a)

    def test_broken_backup(self):
        self.update()
        (self.root / "A.zip").write_bytes(self.good[:-1])
        before = self.inventory()
        self.assertIn(b"ValueError: wrong pack", self.recover(code=1).stderr)
        self.assertEqual(self.inventory(), before)


if __name__ == "__main__":
    unittest.main()
