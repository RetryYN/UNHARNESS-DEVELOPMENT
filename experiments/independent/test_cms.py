"""Only synthetic trees and sentinel bodies. No package, network or application code is used."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import cms


class Selection(unittest.TestCase):
    def setUp(self):
        self.old, self.new = cms.sample()
        self.script = cms.SELECTOR.read_bytes()

    def test_real_starts_swap_and_review(self):
        r = cms.compare(self.old, self.new, self.script)
        self.assertEqual((r["selected"], r["groups"]), (7, dict(pipeline=3, plugin=2, installed=2)))
        self.assertEqual((r["lost"], r["added"]), (1, 1))
        self.assertEqual(list(r["missing_required_exit"].values()), [2])
        self.assertEqual(r["review"], dict(stale_passes_unbound=5, stale_passes_bound=0,
                         same_count_swap="invalid-check", review_missing="independent-evidence-missing"))

    def test_selector_that_drops_or_accepts_a_gap_is_rejected(self):
        dropped = self.script.replace(b"kind(p) === group)", b"kind(p) === group && !p.includes('score'))")
        lenient = self.script.replace(b"!installed.every(p=>existsSync(p))", b"false")
        for script, reason in ((dropped, "selection mismatch"), (lenient, "missing required dependency")):
            self.assertNotEqual(script, self.script)
            with self.assertRaisesRegex(ValueError, reason):
                cms.compare(self.old, self.new, script)

    def test_changed_partial_or_unsafe_listing(self):
        changed = deepcopy(self.new)
        changed["tree"].pop(0)
        with self.assertRaisesRegex(ValueError, "review selection"):
            cms.compare(self.old, changed, self.script)
        for bad in (dict(self.old, truncated=True), dict(self.old, tree=[])):
            with self.assertRaises(ValueError):
                cms.inventory(bad)
        for path in ("../x.test.ts", "/x.test.ts", "a//x.test.ts", "a\\x.test.ts", "c:x.test.ts"):
            with self.assertRaises(ValueError):
                cms.inventory(dict(self.old, tree=[dict(path=path, mode="100644")]))

    def test_unreviewed_selector_is_not_started(self):
        with tempfile.TemporaryDirectory() as folder:
            files = [Path(folder) / n for n in ("old.json", "new.json")]
            for file, data in zip(files, (self.old, self.new)):
                file.write_text(json.dumps(data), encoding="utf-8")
            r = subprocess.run([sys.executable, "-B", cms.__file__, *files, "--selector", cms.SELECTOR,
                                "--sha256", "0" * 64, "--group", "pipeline"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("differs from the reviewed version", r.stderr)


if __name__ == "__main__":
    unittest.main()
