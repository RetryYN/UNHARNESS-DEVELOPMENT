"""Negative controls for text scans, archives and the initial Git identity."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import check_public as check


class PublicCheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.file = self.root / "README.md"
        self.file.write_bytes(b"Example\n")
        self.address = "sample" + chr(64) + "example.invalid"

    def test_example_sources_are_scanned_and_stay_path_specific(self):
        expected = set()
        for name in check.EXAMPLES:
            sample = self.root / name
            sample.parent.mkdir(parents=True, exist_ok=True)
            sample.write_bytes(b"test")
            expected.add(name)
        files, issues = check.snapshot(self.root)
        self.assertFalse(issues)
        self.assertEqual(set(files), expected | {"README.md"})
        for name in expected:
            (self.root / name).write_bytes(self.address.encode())
        self.assertEqual(check.snapshot(self.root)[1]["address"], len(expected))
        for extension in (".sh", ".jsx", ".js", ".css"):
            (self.root / ("extra" + extension)).write_bytes(b"test")
        self.assertEqual(check.snapshot(self.root)[1]["unsupported"], 4)

    def test_csharp_text_is_supported_in_snapshot_and_history(self):
        (self.root / "Meter.cs").write_text("class Meter {}\n", encoding="utf-8-sig")
        self.commit()
        files, issues = check.snapshot(self.root)
        self.assertEqual(issues, {})
        self.assertIn("Meter.cs", files)
        self.assertEqual(check.history(self.root), {})

    def test_csharp_findings_survive_deletion(self):
        source = self.root / "Meter.cs"
        home = "/home/" + "local" + "/project"
        credential = "ghp" + "_" + "z" * 36
        source.write_text(f"// {self.address}\n// {home}\n// {credential}\n", encoding="utf-8")
        self.commit()
        expected = {"address": 1, "personal-path": 1, "credential": 1}
        self.assertEqual(check.snapshot(self.root)[1], expected)
        self.assertEqual(check.history(self.root), expected)
        self.git("rm", "-q", "Meter.cs")
        self.git("commit", "-qm", "Remove example")
        self.assertEqual(check.snapshot(self.root)[1], {})
        self.assertEqual(check.history(self.root), expected)

    def test_invalid_csharp_encoding_blocks_even_after_deletion(self):
        (self.root / "Meter.cs").write_bytes(b"// \xff\n")
        self.commit()
        output = io.StringIO()
        with patch.object(check, "ROOT", self.root), contextlib.redirect_stdout(output):
            self.assertEqual(check.main([]), 1)
            self.assertEqual(output.getvalue().strip(), "Blocked: encoding=1")
            self.assertEqual(check.main(["--history"]), 1)
            self.git("rm", "-q", "Meter.cs")
            self.git("commit", "-qm", "Remove example")
            self.assertEqual(check.main([]), 0)
            self.assertEqual(check.main(["--history"]), 1)
        self.assertEqual(output.getvalue().splitlines()[-1],
                         "Blocked: incomplete scan or invalid repository state")

    def test_similar_csharp_suffixes_are_unsupported(self):
        for filename in ("Upper.CS", "Script.csx", "Packed.cs.bin"):
            (self.root / filename).write_bytes(b"class Meter {}\n")
        self.commit()
        self.assertEqual(check.snapshot(self.root)[1], {"unsupported": 3})
        self.assertEqual(check.history(self.root), {"unsupported": 3})

    def test_address_encodings(self):
        for at in (chr(64), chr(0xff20), "%40", "%2540", "&#64;", "&commat;",
                   "\\u0040", "\\x40", " [at] ", " " + chr(64) + " ", "\u200b" + chr(64)):
            with self.subTest(kind=ord(at[0])):
                self.assertIn("address", check.inspect_text("user+tag" + at + "example.invalid"))
        self.assertIn("address", check.inspect_text("person" + chr(64) + "localhost"))

    def test_dependency_names_are_not_domain_exceptions(self):
        version = "npm" + chr(64) + "11"
        path = "tools/test_identity_plan.py"
        self.assertFalse(check.inspect_text(version, path))
        self.assertIn("address", check.inspect_text(version + ".invalid", path))
        self.assertIn("address", check.inspect_text(version, "notes.md"))
        action = "actions/checkout" + chr(64) + "c" * 40
        flow = ".github/workflows/design.yml"
        self.assertFalse(check.inspect_text(action, flow))
        self.assertIn("address", check.inspect_text(action + ".invalid", flow))

    def test_credentials_paths_and_data_formats(self):
        cases = [("ghp" + "_" + "z"*36, "credential"),
                 ("-----BEGIN " + "PRIVATE KEY-----", "credential"),
                 ("C:" + "/Users/" + "local" + "/project", "personal-path"),
                 ("/home/" + "local" + "/project", "personal-path")]
        for value, code in cases:
            self.assertIn(code, check.inspect_text(value))
        self.file.unlink()
        self.assertIn("empty", check.snapshot(self.root)[1])
        for name, raw, error in ((".env.local", b"example", "private-path"),
                                 ("db.zip", b"data", "unsupported"),
                                 ("opaque.txt", b"\xff", "encoding"),
                                 ("payload.md", b"before\0after", "binary-or-pointer"),
                                 ("payload.txt", b"version https://git-lfs.github.com/spec/v1\n", "binary-or-pointer")):
            p = self.root / name
            p.write_bytes(raw)
            self.assertIn(error, check.snapshot(self.root)[1])
            p.unlink()

    def test_neither_paths_nor_matches_appear_in_output(self):
        (self.root / (self.address + ".txt")).write_text(self.address, encoding="utf8")
        output = io.StringIO()
        with patch.object(check, "ROOT", self.root), contextlib.redirect_stdout(output):
            self.assertEqual(check.main([]), 1)
        self.assertIn("address", output.getvalue())
        self.assertNotIn("example.invalid", output.getvalue())

    def test_nested_metadata_and_links_are_blocked(self):
        (self.root / "demo" / ".git").mkdir(parents=True)
        self.assertIn("private-path", check.snapshot(self.root)[1])
        with patch.object(check, "regular", side_effect=lambda p: p != self.file):
            self.assertIn("link", check.snapshot(self.root)[1])

    def git(self, *args, **changes):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_AUTHOR_NAME="UNHARNESS", GIT_AUTHOR_EMAIL="",
                   GIT_COMMITTER_NAME="UNHARNESS", GIT_COMMITTER_EMAIL="")
        env.update(changes)
        return subprocess.check_output(["git", *args], cwd=self.root, env=env, stderr=subprocess.PIPE)

    def commit(self, **changes):
        self.git("init", "-q", "--template=", "-b", "main")
        self.git("add", ".")
        self.git("commit", "-qm", "Initial fixture", **changes)

    def test_initial_is_exact(self):
        self.commit()
        files, issues = check.snapshot(self.root)
        self.assertFalse(issues)
        check.initial(self.root, files)
        self.file.write_bytes(b"Modified\n")
        with self.assertRaises(ValueError):
            check.initial(self.root, check.snapshot(self.root)[0])
        self.git("add", ".")
        with self.assertRaises(ValueError):
            check.initial(self.root, files)
        self.git("commit", "-qm", "Another revision")
        with self.assertRaises(ValueError):
            check.initial(self.root, check.snapshot(self.root)[0])

    def test_rejects_extra_refs(self):
        self.commit()
        self.git("tag", "another")
        with self.assertRaises(ValueError):
            check.initial(self.root, check.snapshot(self.root)[0])

    def test_author_identity(self):
        self.commit(GIT_AUTHOR_EMAIL=self.address)
        with self.assertRaises(ValueError):
            check.initial(self.root, check.snapshot(self.root)[0])

    def test_committer_identity(self):
        self.commit(GIT_COMMITTER_EMAIL=self.address)
        with self.assertRaises(ValueError):
            check.initial(self.root, check.snapshot(self.root)[0])

    def test_deleted_history_and_detached_refs(self):
        self.commit()
        self.git("tag", "-a", "clean", "-m", "Example")
        self.assertFalse(check.history(self.root))
        self.git("checkout", "-qb", "other")
        private = self.root / "test.txt"
        private.write_text(self.address, encoding="utf8")
        self.git("add", ".")
        self.git("commit", "-qm", "Example")
        self.git("rm", "-q", "test.txt")
        self.git("commit", "-qm", "Remove example")
        self.git("checkout", "-q", "main")
        self.assertFalse(check.snapshot(self.root)[1])
        self.assertIn("address", check.history(self.root))

    def test_prior_identity_and_messages_are_independent(self):
        self.commit(GIT_AUTHOR_EMAIL=self.address)
        self.git("commit", "--allow-empty", "-qm", "Example")
        self.assertIn("identity", check.history(self.root))
        self.git("tag", "-a", "with-note", "-m", self.address)
        self.assertGreater(check.history(self.root)["address"], 1)

    def test_history_rejects_hidden_ancestry(self):
        self.commit()
        (self.root / ".git/shallow").write_bytes(self.git("rev-parse", "HEAD"))
        with self.assertRaises(ValueError):
            check.history(self.root)
