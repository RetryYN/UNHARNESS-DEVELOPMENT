"""Local fixtures for AT-02/14/16–19/34. No actual product, VM, remote or release."""
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
sys.path[:0] = [str(TOOLS), str(ROOT / "modules/design_cycle")]

import credit_check
import destinations
import identity_plan
import stage_identity
import template_check
import test_credit_check
import test_identity_plan
from snapshot import snapshot
from worktree_probe import _runner


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def inventory(root):
    return [{"key": k, "origin": "file", "sha256": digest(p)}
            for k, p in sorted(credit_check.files(root).items())]


# Only run our own template_check.py or a deliberate startup failure.
# Observe Python socket attempts. This is not an OS-level network sandbox.
LAUNCH = """
import runpy, sys
def guard(event, args):
    if event.startswith("socket."):
        print("socket attempt", file=sys.stderr)
        raise RuntimeError(event)
sys.addaudithook(guard)
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""

# Leave the settings bundled with the active version. Never roll back the ledger.
SWITCH = """
import os, sqlite3, sys
db = sqlite3.connect("control.db")
db.execute("UPDATE live SET version='B', config='new', generation=1")
if sys.argv[1] == 'after':
    db.commit()
os._exit(73)
"""


class Transfers(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.git = _runner(self.root)
        self.source = self.root / "main"
        self.source.mkdir()
        self.init("main")
        self.check = self.source / "__main__.py"
        shutil.copyfile(TOOLS / "template_check.py", self.check)
        self.check.chmod(0o755)
        self.sha = self.save("main")
        self.image = self.archive("main", self.sha, "A.pyz")
        self.pin = digest(self.image)
        self.client = self.root / "client"
        self.client.mkdir()
        self.expected = [{"key": "check", "origin": "file", "sha256": digest(self.check)}]
        for name in ("before", "after"):
            (self.client / name).write_text(json.dumps(self.expected))

    def init(self, name):
        self.git("init", "--template=", "--object-format=sha1", "-b", "main", at=name)

    def save(self, name):
        self.git("add", ".", at=name)
        self.git("commit", "-m", "local fixture", at=name)
        return self.git("rev-parse", "HEAD", at=name).strip()

    def archive(self, name, sha, filename):
        out = self.root / filename
        self.git("archive", "--format=zip", "-o", str(out), sha, at=name)
        return out

    def observe(self, path, folder, pin, status=0):
        if digest(path) != pin:
            return "version-mismatch"
        result = subprocess.run([sys.executable, "-I", "-S", "-B", "-c", LAUNCH, path,
                                 "--before", "before", "--after", "after"],
                                check=False, cwd=folder, capture_output=True, timeout=5, text=True)
        self.assertEqual((result.returncode, result.stderr), (status, ""))
        return json.loads(result.stdout) if result.stdout else None

    def test_trial_and_existing_checks(self):
        # AT-14. Synthetic consumer. Preserve the original checks and its Git history.
        self.init("client")
        rules = self.client / "checks.json"
        rules.write_text(json.dumps(["syntax", "boundary"]))
        draft = self.client / "draft.py"
        draft.write_text("def valid(n): return n > 0\n")
        base = self.save("client")
        config = rules.read_bytes()

        def existing_checks():
            compile(draft.read_bytes(), "draft.py", "exec")
            cmd = [sys.executable, "-I", "-B", "-c",
                   "import runpy; f = runpy.run_path('draft.py')['valid']; print(f(-1), f(0), f(1))"]
            return subprocess.check_output(cmd, cwd=self.client, timeout=5, text=True).strip()

        self.assertEqual(existing_checks(), "False False True")
        local = self.client / "pack.pyz"
        shutil.copyfile(self.image, local)
        rules.write_text(json.dumps(["syntax", "pack"]))
        required = set(json.loads(config))
        self.assertEqual(required - set(json.loads(rules.read_bytes())), {"boundary"})
        rules.write_text(json.dumps(["syntax", "boundary", "pack"]))
        (self.client / "after").write_text(json.dumps(self.expected + [
            {"key": "new", "origin": "file", "sha256": "0" * 64}]))
        self.assertEqual(self.observe(local, self.client, self.pin, 1)["added"], 1)
        (self.client / "after").write_text(json.dumps(self.expected))
        draft.write_text("def valid(n): return n >= 0\n")
        self.assertEqual(existing_checks(), "False True True")
        self.assertEqual(self.observe(local, self.client, self.pin)["state"], "equal")
        with ZipFile(local) as contents:
            self.assertEqual(contents.namelist(), ["__main__.py"])
            self.assertEqual(contents.comment.decode(), self.sha)
        local.unlink()
        rules.write_bytes(config)
        self.assertEqual(self.git("rev-parse", "HEAD", at="client").strip(), base)
        self.assertEqual(self.git("status", "--porcelain", at="client"), " M draft.py\n")
        self.assertEqual(existing_checks(), "False True True")

    def test_new_history_and_rebuild(self):
        # AT-16/17. The identity fixture provides inert example manifests, not an npm package.
        old = test_identity_plan.ManifestPreview()
        self.addCleanup(old.doCleanups)
        old.setUp()
        self.assertEqual(destinations.scan(old.root)["state"], "blocked")
        staged = self.root / "staged"
        result = stage_identity.stage(old.root, staged, identity_plan.plan(old.root))
        self.assertTrue(result["verified"])
        shutil.copytree(staged, self.source, dirs_exist_ok=True)
        revision = self.save("main")
        target = self.root / "target"
        with self.assertRaisesRegex(ValueError, "既存"):
            snapshot(self.source, revision, self.client)
        self.assertEqual({p.name for p in self.client.iterdir()}, {"before", "after"})
        report = snapshot(self.source, revision, target)
        self.assertEqual((report["tracked_files"], report["executable_files"]), (5, 1))
        self.assertEqual(destinations.scan(target)["state"], "no-static-hits")
        self.init("target")
        first = self.save("target")
        self.assertEqual(self.git("rev-parse", "HEAD^{tree}", at="target").strip(), report["tree_sha"])
        self.assertEqual(self.git("rev-list", "--count", "HEAD", at="target").strip(), "1")
        self.source.rename(self.root / "offline")
        replica = self.root / "replica"
        self.assertEqual(snapshot(target, first, replica)["manifest_sha256"], report["manifest_sha256"])
        release = self.archive("target", first, "release.pyz")
        for name in ("before", "after"):
            shutil.copyfile(self.client / name, replica / name)
        restored = self.archive("target", first, "rebuild.pyz")
        pin = digest(release)
        self.assertEqual(self.observe(restored, replica, pin)["state"], "equal")
        (target / "__main__.py").write_text("raise SystemExit(70)\n")
        failed = self.archive("target", self.save("target"), "failed.pyz")
        self.observe(failed, self.client, digest(failed), 70)
        self.assertEqual(self.observe(release, self.client, pin)["state"], "equal")

    def test_credits_and_independent_inventory(self):
        # AT-18. Real, pinned Apache text with synthetic attribution from the test fixture.
        raw = self.root / "raw"
        raw.mkdir()
        shutil.copyfile("/usr/share/common-licenses/Apache-2.0", raw / "LICENSE")
        (raw / "NOTICE").write_text(test_credit_check.NOTICE)
        (raw / "README.md").write_text(test_credit_check.README)
        (raw / "example.py").write_text("pass\n")
        shutil.copytree(raw, self.source, dirs_exist_ok=True)
        (self.source / "example.py").write_text("# Modified by UNHARNESS\nprint('local')\n")
        release = self.save("main")
        fixed = self.root / "original"
        snapshot(self.source, release, fixed)
        credits = credit_check.compare(raw, fixed, ["example.py"])
        required = inventory(fixed)
        ledger = {r["key"]: {"origin": "fixture", "terms": "test-only"} for r in required}
        schema = Draft202012Validator({"type": "object", "additionalProperties": False,
                                      "properties": {k: {"const": v} for k, v in ledger.items()},
                                      "required": list(ledger)})
        self.assertFalse(schema.is_valid({**ledger, "example.py": {"origin": "fixture", "terms": None}}))
        for extra in ("dev/tool.py", "vendor/indirect.py", "ui/unknown.js"):
            out = self.root / Path(extra).stem
            snapshot(self.source, release, out)
            (out / extra).parent.mkdir()
            (out / extra).write_text("fixture")
            self.assertEqual(credit_check.compare(raw, out, ["example.py"]), credits)
            self.assertTrue(schema.is_valid(ledger))  # The declared list alone misses all three.
            self.assertEqual(template_check.compare(required, inventory(out))["added"], 1)
            self.assertFalse(schema.is_valid({**ledger, extra: {"origin": None}}))
        (fixed / "NOTICE").unlink()
        with self.assertRaisesRegex(ValueError, "missing-target"):
            credit_check.compare(raw, fixed, ["example.py"])
        restored = self.root / "restored"
        snapshot(self.source, release, restored)
        self.assertEqual(credit_check.compare(raw, restored, ["example.py"]), credits)

    def test_handover_gaps(self):
        # AT-19. The list is supplied separately from the transferred files.
        records = ("reference", "jobs", "artifact", "results", "pending")
        for name in records:
            (self.source / name).write_text(f"{name}: v1")
        revision = self.save("main")
        export = self.root / "export"
        snapshot(self.source, revision, export)
        expected = inventory(export)
        self.source.rename(self.root / "offline")
        for name in records:
            dest = self.root / name
            shutil.copytree(export, dest, ignore=shutil.ignore_patterns(name))
            self.assertEqual(template_check.compare(expected, inventory(dest))["missing"], 1)
        result = self.observe(export / "__main__.py", self.client, self.expected[0]["sha256"])
        self.assertEqual(result["state"], "equal")
        # An unrecorded job on the old side is invisible to file comparison.
        with subprocess.Popen([sys.executable, "-I", "-B", "-c", "input()"],
                              cwd=self.root / "offline", stdin=subprocess.PIPE) as job:
            self.assertEqual(template_check.compare(expected, inventory(export))["state"], "equal")
            self.assertIsNone(job.poll())
            job.communicate(b"done\n", timeout=5)
            self.assertEqual(job.returncode, 0)

    def test_pinned_input_transfer(self):
        # AT-34. Two directories and separate processes on one host, not a VM.
        remote = self.root / "receiver"
        remote.mkdir()
        (self.client / "local-only").write_text("never send")
        for name in ("before", "after"):
            shutil.copyfile(self.client / name, remote / name)
        other = remote / self.image.name
        shutil.copyfile(self.image, other)
        self.assertEqual({x.name for x in remote.iterdir()}, {"before", "after", "A.pyz"})
        self.assertEqual(self.observe(other, remote, self.pin), self.observe(self.image, self.client, self.pin))
        other.write_bytes(other.read_bytes() + b"changed")
        self.assertEqual(self.observe(other, remote, self.pin), "version-mismatch")

    @unittest.skipUnless(os.getenv("ACTIONLINT"), "optional actionlint binary")
    def test_workflow_transfer_and_coverage(self):
        # AT-14/34. Do not run the workflow. Compare runner and step coverage separately.
        import yaml

        binary = Path(os.environ["ACTIONLINT"]).resolve(strict=True)
        remote = self.root / "lint"
        remote.mkdir()
        executable = remote / "actionlint"
        shutil.copy(binary, executable)
        self.assertEqual(digest(binary), digest(executable))
        original = (ROOT / ".github/workflows/design.yml").read_text()

        def inspect(tool, workflow, folder):
            result = subprocess.run([tool, "-format", "{{json .}}", "-shellcheck=", "-pyflakes=", "-"],
                                    check=False, cwd=folder, input=workflow, capture_output=True, text=True, timeout=5)
            errors = json.loads(result.stdout)
            self.assertEqual((result.returncode, result.stderr), (int(bool(errors)), ""))
            return [entry["kind"] for entry in errors]

        def contract(workflow):
            job = yaml.safe_load(workflow)["jobs"]["design"]
            return {"runner": job["runs-on"], "commands": [s["run"] for s in job["steps"] if "run" in s]}

        baseline = contract(original)
        self.assertIn("node --test unharness/*.test.ts", baseline["commands"])
        self.assertEqual(inspect(binary, original, self.client), [])
        runner = "runs-on: " + baseline["runner"]
        self.assertEqual(original.count(runner), 1)
        variants = [
            (original.replace("  design:\n", "  design:\n    needs: missing\n"), ["job-needs"], True),
            (original.replace(runner, "runs-on: ubuntu-missing"), ["runner-label"], False),
            (original.replace(runner, "runs-on: windows-latest"), [], False),
            (original.split("      - name: Check isolated")[0], [], False),
        ]
        self.assertTrue(all(value != original for value, _, _ in variants))
        for value, errors, matches in [(original, [], True), *variants]:
            self.assertEqual(inspect(executable, value, remote), errors)
            self.assertEqual(contract(value) == baseline, matches)

    def test_interrupted_switch(self):
        # AT-02. Real SQLite file, stopped publisher, external known-good process.
        self.check.write_text("raise SystemExit(70)\n")
        broken = self.archive("main", self.save("main"), "B.pyz")
        for initial in ("uninstalled", "A"):
            for phase in ("before", "after"):
                folder = self.root / (initial + "-" + phase)
                folder.mkdir()
                db = sqlite3.connect(folder / "control.db")
                self.addCleanup(db.close)
                db.executescript("CREATE TABLE live(version,config,generation);"
                                 "CREATE TABLE ledger(id PRIMARY KEY,status);")
                db.execute("INSERT INTO live VALUES(?, 'old', 0)", (initial,))
                records = [(1, "confirmed"), (2, "pending")]
                db.executemany("INSERT INTO ledger VALUES(?, ?)", records)
                db.commit()
                rc = subprocess.run([sys.executable, "-I", "-B", "-c", SWITCH, phase], check=False, cwd=folder, timeout=5)
                self.assertEqual(rc.returncode, 73)
                if phase == "after":
                    self.assertEqual(db.execute("SELECT * FROM live").fetchone(), ("B", "new", 1))
                    self.observe(broken, self.client, digest(broken), 70)
                    # Preserve later receipts. A stale recovery must not undo a later switch.
                    records.append((3, "confirmed"))
                    db.execute("INSERT INTO ledger VALUES(?, ?)", records[-1])
                    db.commit()
                    restore = ("UPDATE live SET version=?, config='old', generation=generation+1 "
                               "WHERE version='B' AND config='new' AND generation=?")
                    self.assertEqual(db.execute(restore, (initial, 0)).rowcount, 0)
                    self.assertEqual(db.execute(restore, (initial, 1)).rowcount, 1)
                    db.commit()
                gen = 2 if phase == "after" else 0
                self.assertEqual(db.execute("SELECT * FROM live").fetchone(), (initial, "old", gen))
                self.assertEqual(db.execute("SELECT * FROM ledger ORDER BY id").fetchall(), records)
                # A is an external known-good probe even when no local installation existed.
                self.assertEqual(self.observe(self.image, self.client, self.pin)["state"], "equal")


if __name__ == "__main__":
    unittest.main(verbosity=2)
