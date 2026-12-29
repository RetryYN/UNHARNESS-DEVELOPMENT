"""The synthetic source and altered copies. No other project is read."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import upstream as u


class Source(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        for part in u.PARTS:
            (self.folder / f"{part}.py").write_bytes((u.SAMPLE / f"{part}.py").read_bytes())

    def pins(self):
        return {part: dict(pin, sha256=hashlib.sha256((self.folder / pin["file"]).read_bytes()).hexdigest())
                for part, pin in u.PINS.items()}

    def edit(self, part, old, new):
        path = self.folder / f"{part}.py"
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count(old), 1, old)
        path.write_text(text.replace(old, new), encoding="utf-8")

    def failed(self):
        return [row["case"] for row in u.compare(self.folder, self.pins()) if not row["ok"]]

    def test_synthetic_source_passes(self):
        rows = u.compare()
        self.assertEqual(len(rows), 23)
        self.assertEqual([r for r in rows if not r["ok"]], [])

    def test_missing_evidence_is_never_unaffected(self):
        self.edit("meaning", "deltas and set(found) == set(deltas)", "found")
        self.assertEqual(self.failed(), ["impacts of 2"])
        self.edit("meaning", ' and e["scope"] == scope', "")
        self.assertEqual(self.failed(), ["impacts of 1", "impacts of 2"])

    def test_boundaries_are_detected(self):
        self.edit("operations", "left >= floor", "left > floor")
        self.edit("operations", "start <= now", "start < now")
        self.assertEqual(self.failed(), ["disk (40, 6, 4)", "week 2 11:00"])

    def test_module_body_is_not_run_and_unsafe_forms_are_rejected(self):
        path = self.folder / "operations.py"
        text = path.read_text(encoding="utf-8")
        path.write_text(text + '\nraise SystemExit("module body")\n', encoding="utf-8")
        self.assertEqual(self.failed(), [])
        old = self.pins()
        self.edit("operations", "left = free", "import os\n    left = free")
        with self.assertRaisesRegex(ValueError, "review this version"):
            u.compare(self.folder, old)
        with self.assertRaisesRegex(ValueError, "import inside"):
            u.compare(self.folder, self.pins())
        with self.assertRaisesRegex(ValueError, "source path"):
            u.load(self.folder, dict(u.PINS["meaning"], file="../meaning.py"), u.PARTS["meaning"])

    def test_command_requires_pins_and_isolation(self):
        pins = self.folder / "pins.json"
        pins.write_text(json.dumps(self.pins()), encoding="utf-8")

        def run(*flags, args=()):
            return subprocess.run([sys.executable, "-B", "-X", "utf8", *flags, u.__file__, *args], capture_output=True)

        given = ["--source", self.folder, "--pins", pins]
        self.assertEqual(run("-I", "-S").returncode, 0)
        self.assertEqual(run("-I", "-S", args=given).returncode, 0)
        self.assertEqual(run(args=given).returncode, 2)
        self.assertEqual(run("-I", "-S", args=given[:2]).returncode, 2)


if __name__ == "__main__":
    unittest.main()
