"""Synthetic paths, sources and a temporary repository. No recorded PR or version is included."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import audit


class Audit(unittest.TestCase):
    def test_actual_collector_and_design(self):
        common = ["uncode/v.test.mjs", "modules/x.test.ts", "experiments/y.test.ts",
                  "unharness/test_u.py", "modules/test_x.py", "experiments/test_y.py"]
        design = ["tools/test_d.py", "unharness/d.test.ts"]
        absent = ["other/test_missed.py", "experiments/r_test.rego", "experiments/reuse/test_mcp.py"]
        hits, sizes = audit.counts(common + design + absent)
        self.assertEqual(sizes, (3, 3))
        self.assertEqual(dict(hits), dict.fromkeys(common + design, 1))
        for path in absent:
            self.assertTrue(audit.candidate(path, ""))
            self.assertEqual(hits[path], 0)

    def test_nonstandard(self):
        self.assertTrue(audit.candidate("probe.py", "def test_case(): pass"))
        self.assertTrue(audit.candidate("experiments/exec_guard/mutations.py", ""))
        self.assertFalse(audit.candidate("doc.md", "test_case()"))

    def test_skip_fixture_and_literal(self):
        example = "skip = lambda ids: {}\nskip(ids)\ntext = \"self.skipTest('x')\""
        self.assertFalse(audit.skips("test_x.py", example))
        path = "experiments/resume/test_resume.py"
        self.assertTrue(audit.skips(path, "self.skipTest('meter.py uses Windows x64 Job Objects')")[0][2])
        self.assertFalse(audit.skips(path, "self.skipTest('unexpected')")[0][2])

    def test_pinned_merges_in_a_temporary_repository(self):
        workflows = (".github/workflows/design.yml", ".github/workflows/pr-regression.yml")
        # Only the pinned collector knows this reason, so using any other version changes the result.
        pinned = '\nOPTIONAL["experiments/b/test_b.py"] = ("pinned reason", 1)\n'
        files = {"tools/pr_regression.py": (audit.ROOT / "tools/pr_regression.py").read_text("utf8") + pinned,
                 "unharness/test_u.py": "", "modules/test_x.py": "", "experiments/a/test_a.py": "ONE = 1\n",
                 "uncode/v.test.mjs": "", "modules/x.test.ts": "", "experiments/y.test.ts": "",
                 **dict.fromkeys(workflows, "name: synthetic\n")}
        with TemporaryDirectory() as folder:
            root = Path(folder)

            def git(*args):
                return subprocess.check_output(["git", "-c", "user.name=trial", "-c", "user.email=",
                                                "-c", "commit.gpgsign=false", "-c", "core.autocrlf=false", *args],
                                               cwd=root, text=True, stderr=subprocess.DEVNULL).strip()

            def commit(start, changes):
                if start:
                    git("checkout", "-q", "--detach", start)
                for name, text in changes.items():
                    (root / name).parent.mkdir(parents=True, exist_ok=True)
                    (root / name).write_text(text, "utf8")
                git("add", "-A")
                git("commit", "-q", "-m", "synthetic")
                return git("rev-parse", "HEAD")

            git("init", "-q", "--template=")
            fork = commit(None, files)
            skipped = "def test_b(self):\n    self.skipTest('pinned reason')\n"
            first = commit(fork, {"experiments/b/test_b.py": skipped, "experiments/b/r_test.rego": "package r\n"})
            child = commit(first, {"experiments/c/test_c.py": "def test_c(): pass\n",
                                   "experiments/pack/test_revisit.py": f'REFS = "{fork}", "{"0" * 40}"\n'})
            clash = commit(fork, {"experiments/a/test_a.py": "ONE = 2\n"})
            # The collector of a reviewed version must never run.
            hostile = commit(fork, {"tools/pr_regression.py": "raise SystemExit('executed')\n"})
            base = commit(fork, {"experiments/a/test_a.py": "ONE = 3\n"})

            def run(*rows):
                heads = root / ".git/heads.json"
                heads.write_text(json.dumps(rows), "utf8")
                output = io.StringIO()
                argv = ["audit.py", str(heads), "--base", base, "--target", fork]
                with patch.object(audit, "ROOT", root), patch.object(audit, "ci", audit.ci), \
                        patch.object(audit, "ENV", None), patch.object(sys, "argv", argv), \
                        contextlib.redirect_stdout(output):
                    audit.main()
                return [json.loads(line) for line in output.getvalue().splitlines()]

            versions = {"direct": first, "stacked": child, "conflict": clash}
            sample = json.loads(Path(__file__).with_name("heads.json").read_text("utf8"))
            rows = [[number, versions[name], parent] for number, name, parent in sample]
            self.assertEqual(rows, [[1, first, 0], [2, child, 1], [3, clash, 0]])
            one, two, three = run(*rows)
            self.assertEqual(one["sizes"], [4, 3])
            self.assertEqual(one["tests"], {"experiments/b/r_test.rego": {"own": True, "collected": 0},
                                            "experiments/b/test_b.py": {"own": True, "collected": 1}})
            self.assertEqual(one["skips"], {"experiments/b/test_b.py": [[2, "pinned reason", True]]})
            self.assertEqual({path: row["own"] for path, row in two["tests"].items()},
                             {"experiments/b/r_test.rego": False, "experiments/b/test_b.py": False,
                              "experiments/c/test_c.py": True, "experiments/pack/test_revisit.py": True})
            self.assertEqual(two["ancestors"], {fork: True, "0" * 40: False})
            self.assertEqual(three.keys(), {"pr", "conflict"})
            self.assertIn("experiments/a/test_a.py", three["conflict"])
            with self.assertRaisesRegex(ValueError, "CI changed: tools/pr_regression.py"):
                run([4, hostile, 0])


if __name__ == "__main__":
    unittest.main()
