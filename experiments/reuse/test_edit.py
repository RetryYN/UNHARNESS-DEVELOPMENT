"""Local Git mechanics for AT-50/52/58. No product installer, reviewer or formatter."""
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "modules/design_cycle"), str(ROOT / "tools")]

import inventory
from snapshot import snapshot
from worktree_probe import _changes, _rollback, _runner


class EditTrial(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.git = _runner(self.root)
        self.main = self.root / "main"
        self.main.mkdir()
        self.git("init", "--template=", "--object-format=sha1", "-b", "main")
        ci = self.main / ".github/workflows/custom.yml"
        ci.parent.mkdir(parents=True)
        ci.write_bytes(b"name: custom-check\n")
        (self.main / "settings").write_bytes(b"checks=custom\n")
        (self.main / "limit.py").write_bytes(b"def valid(n): return n > 0")
        self.git("add", ".")
        self.git("commit", "-m", "fixture")
        self.base = self.git("rev-parse", "HEAD").strip()
        (self.main / "draft").write_bytes(b"local")
        ci.write_bytes(b"name: edited-locally\n")
        self.candidate = self.root / "change"
        self.git("worktree", "add", "-b", "change", str(self.candidate), self.base)

    def patch(self, path, content):
        (self.candidate / path).write_bytes(content)
        file = self.root / "candidate.patch"
        file.write_bytes(self.git("diff", "--", path, at="change").encode())
        self.assertTrue(file.stat().st_size)
        return str(file)

    def assert_local_edits(self):
        self.assertEqual((self.main / "draft").read_bytes(), b"local")
        self.assertEqual((self.main / ".github/workflows/custom.yml").read_bytes(), b"name: edited-locally\n")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "")
        self.assertEqual(self.git("rev-parse", "HEAD").strip(), self.base)

    def test_inspect_add_and_reverse_only_the_local_integration(self):
        before = _changes(self.git, "main")
        export = self.root / "export"
        source = snapshot(self.main, self.base, export)
        result = inventory.scan(export)
        self.assertEqual(source["tracked_files"], result["files"])
        self.assertEqual((export / ".github/workflows/custom.yml").read_bytes(), b"name: custom-check\n")
        self.assertIn("no-active-candidates", result["reasons"])  # UT scan cannot infer a custom CI.
        self.assertEqual(_changes(self.git, "main"), before)
        patch = self.patch("settings", b"checks=custom\nintegration=trial\n")
        self.git("apply", "--check", patch)
        self.assertEqual(_changes(self.git, "main"), before)
        self.git("apply", patch)
        self.git("apply", "--reverse", patch)
        self.assertEqual(_changes(self.git, "main"), before)
        self.git("apply", patch)
        settings = self.main / "settings"
        settings.write_bytes(b"checks=custom\nintegration=other\n")
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("apply", "--reverse", patch)
        self.assertEqual(settings.read_bytes(), b"checks=custom\nintegration=other\n")
        self.assertIn(b"+integration=trial", Path(patch).read_bytes())
        self.assert_local_edits()

    def test_isolated_fix_then_handover_and_recheck(self):
        check = "from runpy import run_path; f=run_path('limit.py')['valid']; print(f(-1),f(0),f(1))"

        def observed(folder):
            return subprocess.check_output([sys.executable, "-I", "-B", "-c", check],
                                           cwd=folder, timeout=5, text=True).strip()

        self.assertEqual(observed(self.candidate), "False False True")
        patch = self.patch("limit.py", b"def valid(n): return n >= 0\n")
        self.assertEqual(observed(self.candidate), "False True True")
        self.assertEqual(observed(self.main), "False False True")
        self.git("apply", patch)
        self.assertEqual(observed(self.main), "False True True")
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("apply", "--check", patch)
        self.assert_local_edits()
        # A dirty source worktree is preserved by the existing rollback probe.
        self.assertEqual(_rollback(self.git, self.root, ["change"], self.base), ([], []))
        self.assertTrue(self.candidate.is_dir())

    def test_patch_applicability_cannot_decide_formatting_permission(self):
        path = self.main / "limit.py"
        original = path.read_bytes()
        for operator in (b">", b"<"):
            patch = self.patch("limit.py", b"def valid(n): return n " + operator + b" 0\n")
            self.git("diff", "--check", at="change")
            self.git("apply", "--check", patch)  # Both the newline and the changed expression pass.
            self.assertEqual(path.read_bytes(), original)
        patch = self.patch("limit.py", original + b"\n")
        self.git("apply", "--check", patch)
        path.write_bytes(b"def valid(n): return n >= 5\n")
        with self.assertRaises(subprocess.CalledProcessError):
            self.git("apply", patch)
        self.assertEqual(path.read_bytes(), b"def valid(n): return n >= 5\n")
        self.assert_local_edits()


if __name__ == "__main__":
    unittest.main(verbosity=2)
