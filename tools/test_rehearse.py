"""Negative controls for the two-run static rehearsal."""
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import rehearse

SHA = "1" * 40


class StaticRehearsal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        check = {"before": 3, "after": 3, "missing": [], "added": []}
        self.layout = {"moved": 2, "files": 3, "inventory_lines": check, "destination_lines": check,
                       "identity_plan_unchanged": True, "unsupported": [], "collisions": []}
        self.write()

    def write(self):
        hashes = {}
        for key in rehearse.PARTS:
            path = self.root / (key + ".json")
            data = self.layout if key == "layout" else {"state": "hold"}
            path.write_bytes(json.dumps(data).encode())
            hashes[key] = hashlib.sha256(path.read_bytes()).hexdigest()
        summary = {"snapshot": {"source_sha": SHA, "tracked_files": 3}, "sha256": hashes}
        (self.root / "summary.json").write_bytes(json.dumps(summary).encode())

    def test_no_empty_or_mismatched_run(self):
        with self.assertRaisesRegex(ValueError, "wrong-source"):
            rehearse.verify_run(self.root, "2"*40)
        (self.root / "plan.json").write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "part-changed"):
            rehearse.verify_run(self.root, SHA)
        (self.root / "plan.json").unlink()
        with self.assertRaisesRegex(ValueError, "incomplete-run"):
            rehearse.verify_run(self.root, SHA)

    def test_renamed_paths_cannot_hide_drift(self):
        self.layout["inventory_lines"]["added"] = ["unexpected"]
        self.write()
        with self.assertRaisesRegex(ValueError, "layout-drift"):
            rehearse.verify_run(self.root, SHA)

    def test_held_identity_cannot_count_as_preview(self):
        with self.assertRaisesRegex(ValueError, "identity-not-ready"):
            rehearse.verify_run(self.root, SHA)

    def test_requires_coverage_of_the_source_destinations(self):
        self.layout["destination_lines"] = {"before": 0, "after": 0, "missing": [], "added": []}
        self.write()
        with self.assertRaisesRegex(ValueError, "no-destinations-in-source"):
            rehearse.verify_run(self.root, SHA)

    def test_rejects_different_output_between_attempts(self):
        runs = [({"summary": v}, {}, {}) for v in ("a", "b")]
        with (patch("rehearse.prepare"), patch("rehearse.git_options"),
              patch("rehearse.verify_run", side_effect=runs)):
            with self.assertRaisesRegex(ValueError, "runs-differ"):
                rehearse.repeat(self.root, SHA, "moves.json")
