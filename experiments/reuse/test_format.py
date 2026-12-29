"""AT-58. Recompute in a disposable checkout. Never format an arbitrary submitted patch."""
import ast
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from test_edit import _runner


class FormatTrial(unittest.TestCase):
    def test_generated_only(self):
        with TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            main = root / "main"
            main.mkdir()
            git = _runner(root)
            git("init", "--template=", "-b", "main")
            (main / "draft").write_bytes(b"local")
            for name, src, tool, lint in [
                ("f.py", b"def valid(n): return n >= 0",
                 ["ruff", "format", "--isolated", "--no-cache", "-"],
                 ["ruff", "check", "--isolated", "--no-cache", "-"]),
                ("f.ts", b"const valid = (n: number) => n >= 0;",
                 ["biome", "format", "--stdin-file-path=f.ts"],
                 ["biome", "lint", "--only=correctness/noUndeclaredVariables", "--error-on-warnings", "lint.ts"]),
            ]:
                with self.subTest(name=name):
                    self.compare(main, git, name, src, tool, lint)

    def compare(self, main, git, name, src, tool, lint):
        path = main / name
        path.write_bytes(src)
        git("add", "--", name)
        git("commit", "-m", name)
        revision = git("rev-parse", "HEAD")

        def run(cmd, data):
            return subprocess.run(cmd, check=False, input=data, cwd=main, capture_output=True, timeout=10)

        def formatted(data):
            result = run(tool, data)
            self.assertEqual(result.returncode, 0, result.stderr)
            return result.stdout

        def gate(original, proposed, delegated, version=revision):
            if not delegated:
                return "preview"
            if git("rev-parse", "HEAD") != version or path.read_bytes() != original:
                return "conflict"
            if proposed != formatted(original):
                return "different"
            if name.endswith(".py"):
                if ast.dump(ast.parse(original)) != ast.dump(ast.parse(proposed)):
                    return "different"
            elif proposed != original.rstrip(b"\n") + b"\n":
                return "outside-newline-scope"
            if name.endswith(".ts"):
                (main / "lint.ts").write_bytes(proposed)
            if run(lint, proposed).returncode or formatted(proposed) != proposed:
                return "diagnostic"
            return "candidate"

        clean = formatted(src)
        inverted = clean.replace(b">=", b"<")
        self.assertNotEqual(inverted, clean)
        self.assertEqual(formatted(inverted), inverted)  # idempotence alone misses this
        self.assertEqual(gate(src, clean, False), "preview")
        self.assertEqual(gate(src, inverted, True), "different")
        self.assertEqual(gate(src, clean, True, "old"), "conflict")
        self.assertEqual(gate(src, clean, True), "candidate")
        self.assertEqual(path.read_bytes(), src)
        path.write_bytes(clean)
        self.assertEqual(formatted(path.read_bytes()), clean)
        # Simulate interruption after replacement. Restore only our own bytes.
        def restore():
            if path.read_bytes() != clean:
                return False
            path.write_bytes(src)
            return True
        self.assertTrue(restore())
        self.assertEqual(path.read_bytes(), src)
        path.write_bytes(clean + b"\n")
        self.assertFalse(restore())
        self.assertEqual(gate(src, clean, True), "conflict")
        self.assertEqual(path.read_bytes(), clean + b"\n")
        defect = src.replace(b">= 0", b">= missing")
        path.write_bytes(defect)
        self.assertEqual(gate(defect, formatted(defect), True), "diagnostic")
        self.assertEqual(path.read_bytes(), defect)
        self.assertEqual((main / "draft").read_bytes(), b"local")
        self.assertEqual(git("diff", "--cached", "--name-only"), "")
        self.assertEqual(git("rev-parse", "HEAD"), revision)


if __name__ == "__main__":
    unittest.main(verbosity=2)
