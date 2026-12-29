"""Observe only disposable worktrees. No connection to the development repository."""
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from work_scope import inspect_worktree, observe


class Scope(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, env=self.env).decode().strip()

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="test", GIT_AUTHOR_EMAIL="",
                        GIT_COMMITTER_NAME="test", GIT_COMMITTER_EMAIL="")
        self.git("init", "-q", "--template=", "--object-format=sha1")
        (self.root / "area").mkdir()
        for path in ("area/owned", "old", "deleted", "edited", "counter"):
            (self.root / path).write_bytes(b"original")
        self.base = self.commit()

    def commit(self):
        self.git("add", "-A")
        self.git("commit", "-qm", "fixture")
        return self.git("rev-parse", "HEAD")

    def test_diverged_base_renames_and_all_local_layers(self):
        (self.root / "base-only").touch()
        base = self.commit()
        self.git("checkout", "-q", "--detach", self.base)
        self.git("mv", "old", "area/new")
        (self.root / "deleted").unlink()
        (self.root / "edited").write_bytes(b"committed")
        head = self.commit()
        self.git("mv", "area/owned", "renamed")
        (self.root / "edited").write_bytes(b"original")
        (self.root / "counter").write_bytes(b"staged")
        self.git("add", "edited", "counter")
        (self.root / "counter").write_bytes(b"original")
        (self.root / "renamed").unlink()
        (self.root / "area-other").touch()
        (self.root / "area" / "extra").touch()
        (self.root / "日本 語").touch()
        before = (self.root / ".git/index").read_bytes()
        with patch.dict(os.environ, GIT_INDEX_FILE=str(self.root / "bogus")):
            self.assertEqual(observe(self.root, base, head, ["area/", "日本 語"]),
                             ["area-other", "counter", "deleted", "edited", "old", "renamed"])
        self.assertEqual(before, (self.root / ".git/index").read_bytes())
        self.assertEqual(observe(self.root, base, head, ["area", "old", "renamed", "counter",
                                                         "edited", "deleted", "area-other", "日本 語"]),
                         ["area/extra", "area/new", "area/owned"])

    def test_local_delete_and_untracked(self):
        self.assertEqual(observe(self.root, self.base, self.base, ["area/"]), [])
        (self.root / "old").unlink()
        (self.root / "new").touch()
        self.assertEqual(observe(self.root, self.base, self.base, ["area/"]), ["new", "old"])

    def test_unchanged_content_never_refreshes_index_on_disk(self):
        os.utime(self.root / "old", (1640000000, 1640000000))
        before = (self.root / ".git/index").read_bytes()
        self.assertEqual(inspect_worktree(self.root, self.base, self.base, ["area/"]), ([], False))
        self.assertEqual(before, (self.root / ".git/index").read_bytes())

    def test_untracked_nested_repository_is_not_an_empty_subtree(self):
        self.git("init", "-q", "--template=", "area/nested")
        with self.assertRaises(ValueError):
            inspect_worktree(self.root, self.base, self.base, ["area/"])

    def test_dirty_is_independent_of_scope_and_committed_changes(self):
        (self.root / "new").touch()
        head = self.commit()

        def check(outside, dirty):
            self.assertEqual(inspect_worktree(self.root, self.base, head, ["area/"]), (outside, dirty))

        check(["new"], False)
        path = self.root / "area/owned"
        path.write_bytes(b"unstaged")
        check(["new"], True)
        self.git("add", "area/owned")
        check(["new"], True)
        path.write_bytes(b"original")
        check(["new"], True)
        self.git("add", "area/owned")
        check(["new"], False)
        (self.root / "area/local").touch()
        self.assertEqual(inspect_worktree(self.root, head, head, ["area/"]), ([], True))

    def test_invalid_scope_or_commit(self):
        for invalid in ([], "area", [None], [""], ["."], ["../a"], ["area//"], ["/area"],
                        ["area/./x"], ["C:/x"], ["a\\x"], ["*.py"], [".git/"]):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                observe(self.root, self.base, self.base, invalid)
        tree = self.git("rev-parse", "HEAD^{tree}")
        for base in ("HEAD", self.base[:7], self.base.upper(), "0" * 40, tree, "--help", None):
            with self.subTest(base=base), self.assertRaises(ValueError):
                observe(self.root, base, self.base, ["area/"])
        (self.root / "new").touch()
        self.commit()
        with self.assertRaises(ValueError):
            observe(self.root, self.base, self.base, ["area/"])

    def test_missing_or_ambiguous_merge_base(self):
        tree = self.git("rev-parse", "HEAD^{tree}")
        orphan = self.git("commit-tree", tree, "-m", "orphan")
        with self.assertRaises(ValueError):
            observe(self.root, orphan, self.base, ["area/"])
        left = self.git("commit-tree", tree, "-p", self.base, "-p", orphan, "-m", "left")
        right = self.git("commit-tree", tree, "-p", orphan, "-p", self.base, "-m", "right")
        self.git("checkout", "-q", "--detach", left)
        with self.assertRaises(ValueError):
            observe(self.root, right, left, ["area/"])

    def test_hidden_index_and_shallow_history(self):
        for flag in ("assume-unchanged", "skip-worktree"):
            self.git("update-index", "--" + flag, "old")
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                observe(self.root, self.base, self.base, ["area/"])
            self.git("update-index", "--no-" + flag, "old")
        (self.root / ".git/shallow").write_text(self.base + "\n", encoding="ascii")
        with self.assertRaises(ValueError):
            observe(self.root, self.base, self.base, ["area/"])

    def test_candidate_cannot_invoke_configured_filter(self):
        self.git("config", "filter.probe.clean", "echo bad > invoked")
        (self.root / ".gitattributes").write_bytes(b"old filter=probe\n")
        (self.root / "old").write_bytes(b"modified")
        with self.assertRaises(ValueError):
            observe(self.root, self.base, self.base, ["area/"])
        self.assertFalse((self.root / "invoked").exists())
