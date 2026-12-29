"""Synthetic #5 manifest staging. No product code, installation or network calls."""
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import identity_plan as identity
import stage_identity as staging
import test_identity_plan


class StageIdentity(unittest.TestCase):
    def setUp(self):
        # Reuse the preview suite's synthetic source and its independent expectations.
        fixture = test_identity_plan.ManifestPreview()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        self.root = fixture.root
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.out = self.base / "staged"
        self.preview = identity.plan(self.root)
        self.plan = self.base / "identity.json"
        self.plan.write_text(json.dumps(self.preview), encoding="utf-8")

    @staticmethod
    def contents(folder):
        return {p.relative_to(folder).as_posix(): p.read_bytes()
                for p in folder.rglob("*") if p.is_file()}

    def stage(self, out=None):
        return staging.stage(self.root, out or self.out, self.preview)

    def test_stages_exactly_four_files_twice_without_changing_source(self):
        before = self.contents(self.root)
        result = self.stage()
        self.assertTrue(result["verified"])
        self.assertFalse(result["published"])
        self.assertIsNone(result["pack_target"])
        self.assertEqual(result["counts"], {"files": 4, "edits": 16, "renames": 2})
        self.assertEqual(result["files"], self.preview["files"])
        files = self.contents(self.out)
        self.assertEqual(set(files), {"unharness.project.json", "unharness.product.json",
                                      "package.json", "package-lock.json"})
        for row in self.preview["files"]:
            self.assertEqual(hashlib.sha256(files[row["proposed_path"]]).hexdigest(), row["proposed_sha256"])
        package = json.loads(files["package.json"])
        self.assertEqual(package["unharness"]["artifactProfile"], "source")
        self.assertEqual(package["bin"], {"unharness": "./src/cli.ts"})
        self.assertEqual(json.loads(files["package-lock.json"])["packages"][""]["bin"],
                         {"unharness": "src/cli.ts"})
        again = self.base / "second"
        self.assertEqual(self.stage(again), result)
        self.assertEqual(self.contents(again), files)
        self.assertEqual(self.contents(self.root), before)

    def test_never_uses_preexisting_destination(self):
        self.out.mkdir()
        with self.assertRaises(ValueError):
            self.stage()
        sentinel = self.out / "other"
        sentinel.write_bytes(b"preserve")
        for dst in (self.out, self.base / "STAGED", sentinel):
            with self.subTest(dst=dst), self.assertRaises(ValueError):
                self.stage(dst)
        self.assertEqual(self.contents(self.out), {"other": b"preserve"})

    def test_rejects_input_and_checkout_destinations(self):
        checkout = self.base / "checkout"
        linked = self.base / "worktree"
        (checkout / ".git").mkdir(parents=True)
        (linked / "nested").mkdir(parents=True)
        (linked / ".git").write_text("gitdir: ../metadata", encoding="utf-8")
        for out in (self.root / "new", self.root / "src/new", checkout / "new", linked / "nested/new"):
            with self.subTest(out=out), self.assertRaises(ValueError):
                self.stage(out)
            self.assertFalse(out.exists())

    def test_links_to_input_plan_or_output_are_rejected(self):
        alias = self.base / "alias"
        try:
            alias.symlink_to(self.base, target_is_directory=True)
        except OSError:
            self.skipTest("no symlink support")
        with self.assertRaises(ValueError):
            self.stage(alias / "new")
        with self.assertRaises(ValueError):
            staging.load_plan(alias / self.plan.name)
        with self.assertRaises(ValueError):
            self.stage(alias)
        self.assertFalse((self.base / "new").exists())
        self.out.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.stage()
        self.assertTrue(self.out.is_symlink())

    def test_proposal_is_not_an_instruction_source(self):
        for field, value in (("applied", 0), ("edits", []), ("pack_target", "forbidden")):
            proposal = dict(self.preview, **{field: value})
            with self.subTest(field=field), self.assertRaises(ValueError):
                staging.stage(self.root, self.out, proposal)
        proposal = copy.deepcopy(self.preview)
        proposal["files"][0]["proposed_path"] = "../escaped"
        with self.assertRaises(ValueError):
            staging.stage(self.root, self.out, proposal)
        self.assertFalse(self.out.exists())
        self.assertFalse((self.base / "escaped").exists())

    def test_source_drift_even_when_still_a_valid_preview(self):
        for name in (identity.PACKAGE, identity.GENERATOR, identity.CONSTANTS, identity.IDENTITY, "src/cli.ts"):
            with self.subTest(name=name):
                path = self.root / name
                original = path.read_bytes()
                path.write_bytes(original + b"\n")
                self.assertEqual(identity.plan(self.root)["state"], "preview")
                with self.assertRaisesRegex(ValueError, "source-or-plan-mismatch"):
                    self.stage()
                self.assertFalse(self.out.exists())
                path.write_bytes(original)

    def test_partial_write_does_not_delete_other_files_or_retry_in_place(self):
        original = staging.write_new

        def interrupted(path, data, fd):
            original(path, data, fd)
            (self.out / "other").write_bytes(b"preserve")
            raise OSError("interrupted")

        with patch.object(staging, "write_new", interrupted), self.assertRaises(OSError):
            self.stage()
        with self.assertRaises(ValueError):
            self.stage()
        self.assertEqual((self.out / "other").read_bytes(), b"preserve")
        self.assertTrue(self.stage(self.base / "retry")["verified"])

    def test_readback_rejects_corruption_and_unexpected_files(self):
        original = staging.write_new

        def corrupt(path, data, fd):
            original(path, data + b"!", fd)

        def extra(path, data, fd):
            original(path, data, fd)
            (path.parent / "extra").touch()

        for fn, reason in ((corrupt, "output-mismatch"), (extra, "unexpected-output")):
            with self.subTest(reason=reason), patch.object(staging, "write_new", fn):
                with self.assertRaisesRegex(ValueError, reason):
                    self.stage(self.base / reason)

    def test_cli_verifies_a_saved_plan_and_rejects_duplicate_keys(self):
        def run():
            proc = subprocess.run([sys.executable, "-B", str(Path(staging.__file__).resolve()),
                                   "--root", str(self.root), "--out", str(self.out),
                                   "--plan", str(self.plan)], capture_output=True, text=True)
            return proc.returncode, json.loads(proc.stdout)
        self.plan.write_bytes(b'{"state":"preview","state":"preview"}')
        code, result = run()
        self.assertEqual((code, result["state"]), (1, "hold"))
        self.assertFalse(self.out.exists())
        self.plan.write_text(json.dumps(self.preview), encoding="utf-8")
        code, result = run()
        self.assertEqual((code, result["state"]), (0, "staged"))
        code, result = run()
        self.assertEqual((code, result["state"]), (1, "hold"))


if __name__ == "__main__":
    unittest.main()
