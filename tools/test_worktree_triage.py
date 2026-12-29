import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import worktree_triage
from worktree_triage import git, inspect


class Triage(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.repo = self.root / "repo"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        for key, value in (("user.name", "t"), ("user.email", ""), ("commit.gpgsign", "false")):
            git(self.repo, "config", key, value)
        self.commit(self.repo, ".gitignore", "*.log\n")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")

    def commit(self, tree, name, text):
        (tree / name).write_text(text, encoding="utf-8")
        git(tree, "add", "-A")
        git(tree, "commit", "-q", "-m", name)

    def tree(self, name):
        path = self.root / name
        git(self.repo, "worktree", "add", "-q", "-b", name, str(path))
        return path

    def classes(self, pulls=()):
        report = inspect(self.repo, "origin/main", list(pulls))
        trees = {Path(row["path"]).name: row for row in report["worktrees"]}
        branches = {row["name"]: row for row in report["branches"]}
        return trees, branches

    def test_only_clean_merged_work_is_a_candidate(self):
        self.tree("clean")
        (self.tree("dirty") / "new.txt").write_text("x", encoding="utf-8")
        (self.tree("evidence") / "trial.log").write_text("x", encoding="utf-8")
        self.commit(self.tree("ahead"), "a.txt", "a")
        git(self.repo, "worktree", "lock", str(self.tree("locked")))
        git(self.repo, "branch", "merged")
        trees, branches = self.classes()
        self.assertEqual({name: row["class"] for name, row in trees.items()},
                         {"repo": "in_use", "clean": "candidate", "dirty": "keep", "evidence": "keep",
                          "ahead": "keep", "locked": "in_use"})
        self.assertEqual(branches["merged"]["class"], "candidate")
        self.assertEqual(branches["clean"]["class"], "in_use")
        self.assertEqual(branches["origin/main"]["class"], "keep")
        self.assertEqual(trees["ahead"]["unique_files"], ["a.txt"])
        self.assertEqual(trees["ahead"]["unpublished_commits"], 1)

    def test_open_pull_requests_keep_both_their_branches(self):
        for name in ("head", "stack-base", "closed"):
            git(self.repo, "branch", name)
        row = dict(headRefOid="0" * 40)
        _, branches = self.classes([
            row | dict(number=1, state="OPEN", headRefName="head", baseRefName="stack-base"),
            row | dict(number=2, state="CLOSED", headRefName="closed", baseRefName="main")])
        self.assertEqual([branches[n]["class"] for n in ("head", "stack-base", "closed")],
                         ["in_use", "in_use", "candidate"])
        self.assertEqual(branches["closed"]["pulls"][0]["number"], 2)

    def test_detached_and_unfinished_work_is_never_a_candidate(self):
        git(self.tree("detached"), "switch", "-q", "--detach")
        lone = self.tree("lone")
        git(lone, "switch", "-q", "--detach")
        self.commit(lone, "only-here.txt", "x")
        self.commit(self.repo, "second.txt", "2")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        git(self.tree("bisected"), "bisect", "start")
        git(self.tree("merging"), "merge", "--no-commit", "--no-ff", "-s", "ours", "HEAD")
        for name, state in (("picking", "CHERRY_PICK_HEAD"), ("reverting", "REVERT_HEAD"), ("joining", "MERGE_HEAD")):
            path = self.tree(name)
            Path(git(path, "rev-parse", "--absolute-git-dir").strip(), state).write_text(
                git(path, "rev-parse", "HEAD"), encoding="utf-8")
        rebasing = self.tree("rebasing")
        subprocess.run(["git", "-C", str(rebasing), "rebase", "-q", "-x", "false", "HEAD~1"], capture_output=True)
        trees, branches = self.classes()
        for name in ("detached", "lone", "bisected", "picking", "reverting", "joining", "rebasing"):
            with self.subTest(name):
                self.assertEqual(trees[name]["class"], "keep")
        for name in ("bisected", "rebasing"):
            self.assertEqual(branches[name]["class"], "in_use")

    def test_pull_request_data_that_says_nothing_is_not_taken_as_none(self):
        git(self.repo, "branch", "work")
        row = dict(number=1, headRefName="work", headRefOid="0" * 40, baseRefName="main")
        for state in ("open", "Open", "OPEN", "unheard-of", None):
            with self.subTest(state=state):
                self.assertEqual(self.classes([row | dict(state=state)])[1]["work"]["class"], "in_use")
        for pulls, unchecked in (([], True), (None, True), ([row | dict(state="MERGED")], False),
                                 ([row | dict(state="CLOSED")] * 1000, True)):
            with self.subTest(count=pulls and len(pulls)):
                self.assertEqual("関連PR" in inspect(self.repo, "origin/main", pulls)["unchecked"], unchecked)
        head = git(self.repo, "rev-parse", "work").strip()
        for oid, same in ((head, True), ("0" * 40, False)):
            _, branches = self.classes([row | dict(state="MERGED", headRefOid=oid)])
            self.assertIs(branches["work"]["pulls"][0]["same_head"], same)

    def test_stash_and_missing_worktree_are_kept(self):
        git(self.repo, "switch", "-q", "-c", "parked")
        (self.repo / ".gitignore").write_text("changed\n", encoding="utf-8")
        git(self.repo, "stash", "push", "-q", "-m", "later")
        git(self.repo, "switch", "-q", "main")
        gone = self.tree("gone")
        gone.rename(self.root / "moved")
        trees, branches = self.classes()
        self.assertEqual(branches["parked"]["class"], "keep")
        self.assertEqual(trees["gone"]["class"], "keep")

    def test_base_on_another_remote_protects_the_local_branch(self):
        git(self.repo, "update-ref", "refs/remotes/upstream/port/next", "HEAD")
        git(self.repo, "branch", "port/next")
        names = {row["name"]: row["class"] for row in inspect(self.repo, "upstream/port/next", [])["branches"]}
        self.assertEqual((names["port/next"], names["upstream/port/next"]), ("keep", "keep"))

    def test_stash_made_while_detached_is_reported_as_unchecked(self):
        git(self.repo, "switch", "-q", "--detach")
        (self.repo / ".gitignore").write_text("changed\n", encoding="utf-8")
        git(self.repo, "stash", "push", "-q")
        unchecked = inspect(self.repo, "origin/main", [])["unchecked"]
        self.assertTrue(any(row.startswith("detached で作った退避 1件") for row in unchecked), unchecked)

    def test_command_reads_without_changing_anything(self):
        self.tree("clean")
        state = lambda: (git(self.repo, "for-each-ref"), git(self.repo, "worktree", "list"))
        before = state()
        done = subprocess.run([sys.executable, "-B", worktree_triage.__file__, "--repo", str(self.repo),
                               "--base", "origin/main"], capture_output=True, encoding="utf-8", check=True)
        self.assertIn("関連PR", json.loads(done.stdout)["unchecked"])
        self.assertEqual(state(), before)


if __name__ == "__main__":
    unittest.main()
