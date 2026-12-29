"""AT-13/45. An exit code alone cannot attest to a planned case, shard or attempt."""
import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import run_regression

# Synthetic observation only. A real adapter must obtain these from the runner's
# per-case records, not from a candidate's files, stdout or self-assessment.
PLANNED = ["rev1", "r1", "linux", "1/2", "required"]


def verdict(exit_code, expected, observations):
    if not any(row[:-1] == expected for row in observations):
        return "pending"
    results = {row[-1] for row in observations if row[:-1] == expected}
    if "fail" in results:
        return "fail"
    return "pass" if results == {"pass"} and exit_code == 0 else "pending"


class Receipts(unittest.TestCase):
    def observe(self, suite, body):
        with TemporaryDirectory() as tmp, patch.object(run_regression, "ROOT", Path(tmp)):
            root = Path(tmp)
            target = root / ("tools/test_case.py" if suite == "tools" else "unharness/case.test.ts")
            target.parent.mkdir()
            target.write_text(body, encoding="utf-8")
            _, code, _, log = run_regression.run(suite)
            receipt = root / "results.json"
            rows = json.loads(receipt.read_text()) if receipt.exists() else []
            return code, log, rows

    def test_python_missing_and_skipped(self):
        code, log, rows = self.observe("tools", "")
        self.assertNotEqual(code, 0)
        self.assertIn(b"Ran 0 tests", log)
        self.assertEqual(verdict(code, PLANNED, rows), "pending")
        body = """import unittest
class Example(unittest.TestCase):
    @unittest.skip("unavailable")
    def test_required(self):
        raise AssertionError
"""
        code, log, rows = self.observe("tools", body)
        self.assertEqual(code, 0)
        self.assertIn(b"skipped=1", log)
        self.assertEqual(verdict(code, PLANNED, rows), "pending")

    def node(self, body):
        return self.observe("unharness", 'import {test} from "node:test";\n'
                            'import {writeFileSync} from "node:fs";\n' + body)

    def test_node_no_case_skip_and_todo(self):
        for mode in ("", "skip", "todo"):
            with self.subTest(mode=mode):
                code, log, rows = self.node(f'test.{mode}("required", () => {{}});' if mode else "")
                self.assertEqual(code, 0, log)
                self.assertIn(b"# " + mode.upper().encode() if mode else b"case.test.ts", log)
                self.assertEqual(verdict(code, PLANNED, rows), "pending")

    def test_same_count_wrong_scope_and_optional_skip(self):
        for index, replacement in enumerate(("rev0", "r0", "other", "2/2", "other", "pass")):
            row = [*PLANNED, "pass"]
            row[index] = replacement
            body = (f'test("{row[4]}", () => writeFileSync("results.json", '
                    f'JSON.stringify({json.dumps([row])}))); test.skip("optional");')
            code, log, rows = self.node(body)
            self.assertEqual(code, 0, log)
            self.assertEqual(rows, [row])
            self.assertEqual(verdict(code, PLANNED, rows), "pass" if index == 5 else "pending")

    def test_retry_does_not_replace_a_failed_attempt(self):
        old = [*PLANNED, "fail"]
        new = [PLANNED[0], "r2", *PLANNED[2:], "pass"]
        for rows in ([old, new], [new, old]):
            self.assertEqual(verdict(1, PLANNED, rows), "fail")
            self.assertEqual(verdict(0, new[:-1], rows), "pass")
            self.assertEqual(verdict(0, [PLANNED[0], "r3", *PLANNED[2:]], rows), "pending")


if __name__ == "__main__":
    unittest.main(verbosity=2)
