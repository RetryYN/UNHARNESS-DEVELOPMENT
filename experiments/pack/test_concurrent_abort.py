"""Kill one of two installers in a disposable site."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

import source_repo
import test_trial as pack
import trial


EDIT = "REQUIREMENTS.md"
GENERATED = "docs/design/index.md"
CHANGES = {EDIT: "edited", GENERATED: "deleted"}
SETTINGS = b'["tenant","contract","project","worker"]'

# Observe real starts independently of the database, including on replay.
DISPATCH = """
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "unharness"))
import runtime as r
r.COMMANDS["test"] = ("-c", "import sys; open(sys.argv[1], 'ab').write(b'x')", sys.argv[2])
receiver = r.Receiver(Path("ledger.db"), *json.loads(Path("settings.json").read_bytes()))
print(json.dumps(receiver.dispatch("done")))
"""

# A marker means the child is at the requested boundary. Only the parent kills it.
RESTORE = """
import json, runpy, sys
from pathlib import Path
restore = runpy.run_path("../outside.py")["restore"]
active, generation, old = sys.argv[1:]
print(json.dumps(restore(Path.cwd(), active, int(generation), old, Path(old + ".zip").read_bytes())))
"""

WORKER = """
import json, os, runpy, sqlite3, sys
from pathlib import Path
install = runpy.run_path("../outside.py")["install"]
api = install.__globals__
mode, target = sys.argv[1:]
root = Path.cwd()

def pause():
    Path("../paused").touch()
    sys.stdin.readline()
    raise AssertionError("unexpected resume")

if mode == "before":
    api["_stage"] = lambda *args: pause()
elif mode == "partial":
    write = Path.write_bytes
    def first(path, data):
        write(path, data)
        pause()
    Path.write_bytes = first
elif mode == "rename":
    rename = Path.rename
    def move(path, dst):
        if dst == root / target:
            pause()
        return rename(path, dst)
    Path.rename = move
elif mode == "peer":
    # Probe at the peer's first read, before entering the real blocking lock.
    lock = api["_switch_lock"]
    def contend(site):
        api["_switch_lock"] = lock
        db = sqlite3.connect(site / "switch.sqlite", timeout=0)
        try:
            db.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
        else:
            raise AssertionError("missing switch lock")
        finally:
            db.close()
        Path("../busy").touch()
        return lock(site)
    api["_switch_lock"] = contend

replace = os.replace
def switch(src, dst):
    if mode == "commit":
        pause()
    replace(src, dst)
    with open("../switches", "ab") as log:
        log.write(Path(dst).read_bytes() + b"\\n")
    if mode == "lost":
        pause()
os.replace = switch
print(json.dumps(install(root, Path("../" + target + ".zip").read_bytes(), target)))
"""


class ConcurrentAbort(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        base = Path(tmp.name)
        repo, sha = source_repo.candidate()
        original = trial.build(repo, sha, base)
        cls.a = pack.digest(original)
        files = trial._verified(original, cls.a)
        cls.seed = trial._stage(base, files)
        cls.packs = {cls.a: original}

        def variant(label):
            entry = "unharness/runtime.py"
            data = trial._archive(sha, files | {entry: files[entry] + b"\n# " + label + b"\n"})
            key = pack.digest(data)
            cls.packs[key] = data
            return key

        cls.b, cls.c = variant(b"B"), variant(b"C")

    def prepare(self, work, update):
        self.work = work
        self.site = work / "site"
        self.site.mkdir()
        shutil.copyfile(trial.__file__, work / "outside.py")
        for key, data in self.packs.items():
            (work / (key + ".zip")).write_bytes(data)
        self.runner = pack.PackTrial()
        self.runner.root = self.site
        self.pointer = self.site / "current.json"
        self.marker = work / "starts"
        (self.site / "settings.json").write_bytes(SETTINGS)
        # A pre-existing ledger even when the site has no installed version.
        self.runner.python("-c", pack.REGISTER, self.seed)
        self.done = self.dispatch(self.seed)
        self.assertEqual((self.done["state"], self.done["code"]), ("finished", 0))
        self.ledger = (self.site / "ledger.db").read_bytes()
        if update:
            self.assertEqual(trial.install(self.site, self.packs[self.a], self.a),
                             dict(active=self.a, previous=None, generation=1))
            self.edit(self.a)

    def edit(self, key):
        (self.site / key / EDIT).write_bytes(b"local edit")
        (self.site / key / GENERATED).unlink()

    def dispatch(self, folder):
        return json.loads(self.runner.python("-c", DISPATCH, folder, self.marker).stdout)

    def check_shared(self):
        self.assertEqual((self.site / "settings.json").read_bytes(), SETTINGS)
        self.assertEqual((self.site / "ledger.db").read_bytes(), self.ledger)
        self.assertEqual(self.marker.read_bytes(), b"x")

    def check_tree(self, key, edited):
        files = trial._verified(self.packs[key], key)
        if edited:
            files[EDIT] = b"local edit"
            del files[GENERATED]
        trial._check_tree(self.site / key, files)
        self.assertEqual((self.site / (key + ".zip")).read_bytes(), self.packs[key])

    @contextmanager
    def worker(self, mode, marker):
        env = {"SystemRoot": os.environ["SystemRoot"]} if os.name == "nt" else {}
        with subprocess.Popen([sys.executable, "-I", "-S", "-B", "-c", WORKER, mode, self.b],
                              cwd=self.site, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE) as child:
            try:
                deadline = time.monotonic() + 45
                while not (self.work / marker).exists():
                    if child.poll() is not None:
                        self.fail((mode, child.communicate()))
                    if time.monotonic() > deadline:
                        self.fail((mode, marker))
                    time.sleep(0.01)
                yield child
            finally:
                if child.poll() is None:
                    child.kill()
                child.wait(timeout=15)

    def kill(self, child):
        self.assertIsNone(child.poll())
        child.kill()
        # In a Windows venv this stops only the launcher at once. Keep stdin open until the real
        # interpreter also ends (EOF on its output), or it wakes from pause() and writes an error.
        stdin, child.stdin = child.stdin, None
        with stdin:
            self.assertEqual(child.communicate(timeout=15), (b"", b""))
        self.assertNotEqual(child.returncode, 0)

    def install(self, key):
        return json.loads(self.runner.python("-c", WORKER, "install", key).stdout)

    def switches(self):
        path = self.work / "switches"
        return [json.loads(row) for row in path.read_bytes().splitlines()] if path.exists() else []

    def exercise(self, phase, update):
        early = phase in ("before", "partial")
        winner = self.c if early else self.b
        prior = dict(active=self.a, generation=1, previous=None) if update else None
        record = dict(active=winner, generation=2 if update else 1, previous=self.a if update else None)
        shared = {EDIT: pack.digest(b"local edit"), GENERATED: None}
        if update:
            record["shared"] = shared
        changes = {"changes": CHANGES} if update else {}
        with self.worker(phase, "paused") as victim:
            committed = phase == "lost"
            actual = json.loads(self.pointer.read_bytes()) if self.pointer.exists() else None
            self.assertEqual(actual, record if committed else prior)
            self.assertEqual(self.switches(), [record] if committed else [])
            self.check_shared()
            unpack = list(self.site.glob(".unpack-*"))
            self.assertEqual(len(unpack), int(phase in ("partial", "rename")))
            if phase in ("commit", "lost"):
                self.check_tree(self.b, update)
            else:
                self.assertFalse((self.site / self.b).exists())
                self.assertEqual((self.site / (self.b + ".zip")).exists(), phase == "rename")
            if phase == "partial":
                self.assertEqual(sum(p.is_file() for p in unpack[0].rglob("*")), 1)
            leftovers = {p: p.read_bytes() for d in unpack for p in d.rglob("*") if p.is_file()}
            if phase == "commit":
                pending, = self.site.glob("tmp*")
                leftovers[pending] = pending.read_bytes()
                self.assertEqual(json.loads(leftovers[pending]), record)

            if early:
                self.assertEqual(self.install(winner), record | changes)
                if not update:
                    self.edit(winner)
                before = self.runner.inventory()
                self.kill(victim)
                self.assertEqual(self.runner.inventory(), before)
            else:
                with self.worker("peer", "busy") as peer:
                    self.kill(victim)
                    output, error = peer.communicate(timeout=45)
                    self.assertEqual(peer.returncode, 0, error)
                    self.assertEqual(json.loads(output), record | changes)
                if not update:
                    self.edit(winner)

        self.assertEqual(json.loads(self.pointer.read_bytes()), record)
        self.assertEqual(self.switches(), [record])
        self.check_tree(winner, True)
        self.assertEqual(self.dispatch(self.site / winner), self.done)
        self.check_shared()

        # Retry the interrupted request. A peer may already have published its target.
        if early:
            first = record
            record = dict(active=self.b, generation=record["generation"] + 1, previous=winner, shared=shared)
            self.assertEqual(self.install(self.b), record | {"changes": CHANGES})
            self.assertEqual(self.switches(), [first, record])
        before = self.runner.inventory()
        self.assertEqual(self.install(self.b), record | {"changes": CHANGES})
        self.assertEqual(self.runner.inventory(), before)
        self.assertEqual(json.loads(self.pointer.read_bytes()), record)
        self.check_tree(self.b, True)
        if record["previous"] is None:
            # A first install has no predecessor. Exercise a real update and rollback.
            record = dict(active=self.c, generation=2, previous=self.b, shared=shared)
            self.assertEqual(self.install(self.c), record | {"changes": CHANGES})
        self.assertEqual(len(self.switches()), record["generation"] - int(update))
        self.check_shared()

        active, old = record["active"], record["previous"]
        result = self.runner.python("-c", RESTORE, active, str(record["generation"]), old)
        restored = json.loads(result.stdout)
        self.assertEqual(restored, json.loads(self.pointer.read_bytes()))
        self.assertEqual(restored, dict(active=old, generation=record["generation"] + 1,
                                       previous=active, directory=restored["directory"],
                                       workspace=restored["workspace"], shared=shared))
        work = self.site / restored["workspace"]
        self.assertEqual((work / EDIT).read_bytes(), b"local edit")
        self.assertFalse((work / GENERATED).exists())
        clean = self.site / restored["directory"]
        trial._check_tree(clean, trial._verified(self.packs[old], old))
        self.assertEqual(self.dispatch(clean), self.done)
        self.check_shared()
        for key in {active, old, winner} | ({self.a} if update else set()):
            self.check_tree(key, True)
        for path, data in leftovers.items():
            self.assertEqual(path.read_bytes(), data)

    def cases(self, update):
        for phase in ("before", "partial", "rename", "commit", "lost"):
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as folder:
                self.prepare(Path(folder), update)
                self.exercise(phase, update)

    def test_initial(self):
        self.cases(False)

    def test_update(self):
        self.cases(True)


if __name__ == "__main__":
    unittest.main()
