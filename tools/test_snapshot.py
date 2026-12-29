"""Exercise snapshot.py against local, synthetic Git objects only."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from snapshot import portable, snapshot


class Snapshot(unittest.TestCase):
    def git(self, *args, data=b""):
        return subprocess.check_output(["git", "-C", str(self.repo), *args], env=self.env,
                                       input=data).decode("utf-8").strip()

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.repo = self.root / "fixture"
        self.repo.mkdir()
        self.out = self.root / "out"
        self.env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="test", GIT_AUTHOR_EMAIL="",
                        GIT_COMMITTER_NAME="test", GIT_COMMITTER_EMAIL="")
        self.git("init", "-q", "--object-format=sha1", "--template=")
        self.git("config", "core.autocrlf", "false")
        self.contents = {"dir/a.bin": bytes(range(256)) * 4200, "空.txt": b"",
                         ".gitattributes": b"go filter=trigger export-ignore\n", "go": b"test\n"}
        for rel, payload in self.contents.items():
            path = self.repo / rel
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(payload)
        self.git("add", ".")
        self.git("update-index", "--chmod=+x", "go")
        self.git("commit", "-qm", "synthetic")
        self.sha = self.git("rev-parse", "HEAD")
        self.tree = self.git("rev-parse", "HEAD^{tree}")

    def stage(self, mode, oid, path):
        self.git("update-index", "--add", "--cacheinfo", mode, oid, path)
        return self.git("commit-tree", self.git("write-tree"), "-m", "fixture")

    def test_reproducible_binary_and_dirty_input(self):
        self.git("config", "filter.trigger.smudge", "touch unwanted")
        (self.repo / "go").write_bytes(b"dirty")
        (self.repo / "untracked").write_bytes(b"local only")
        before = self.git("status", "--porcelain")
        cmd = [sys.executable, "-B", str(Path(__file__).with_name("snapshot.py")),
               "--repo", str(self.repo), "--sha", self.sha, "--out", str(self.out)]
        report = json.loads(subprocess.check_output(cmd))
        other = self.root / "other"
        self.assertEqual(report, snapshot(self.repo, self.sha, other))
        self.assertEqual(self.tree, report["tree_sha"])
        self.assertEqual(report["source_sha"], self.sha)
        self.assertEqual(report["tracked_files"], len(self.contents))
        self.assertEqual(report["executable_files"], 1)
        self.assertEqual(report["bytes"], sum(map(len, self.contents.values())))
        self.assertNotIn(str(self.repo), json.dumps(report))
        expected = hashlib.sha256()
        for rel, raw in sorted(self.contents.items()):
            mode = "100755" if rel == "go" else "100644"
            line = f'["{rel}","{mode}","{hashlib.sha256(raw).hexdigest()}"]\n'
            expected.update(line.encode())
            for dest in [self.out, other]:
                f = dest / rel
                self.assertEqual(f.read_bytes(), raw)
                if os.name == "posix":
                    self.assertEqual(stat.S_IMODE(f.stat().st_mode), int(mode, 8) & 0o777)
        self.assertEqual(report["manifest_sha256"], expected.hexdigest())
        self.assertEqual({f.relative_to(self.out).as_posix() for f in self.out.rglob("*") if f.is_file()},
                         set(self.contents))
        self.assertEqual(self.git("status", "--porcelain"), before)
        self.assertEqual((self.repo / "go").read_bytes(), b"dirty")

    def test_explicit_commit_ignores_replace_and_environment(self):
        (self.repo / "go").write_bytes(b"latest")
        self.git("commit", "-qam", "second")
        self.git("replace", self.sha, "HEAD")
        with patch.dict(os.environ, {"GIT_DIR": str(self.root / "wrong")}):
            result = snapshot(self.repo, self.sha, self.out)
        self.assertEqual(result["tree_sha"], self.tree)
        self.assertEqual((self.out / "go").read_bytes(), self.contents["go"])

    def test_bare_repository(self):
        bare = self.root / "mirror.git"
        self.git("clone", "-q", "--bare", "--template=", str(self.repo), str(bare))
        self.assertEqual(snapshot(bare, self.sha, self.out)["tree_sha"], self.tree)

    def test_root_is_read_exactly(self):
        """A path may hold a line break, except on Windows."""
        self.repo = self.repo.rename(self.root / ("a\nb" if os.name == "posix" else "a b"))
        with self.assertRaisesRegex(ValueError, "ルート"):
            snapshot(self.repo / "dir", self.sha, self.out)
        self.assertEqual(snapshot(self.repo, self.sha, self.out)["tree_sha"], self.tree)

    def test_existing_and_overlapping_output(self):
        self.out.mkdir()
        (self.out / "keep").write_bytes(b"keep")
        for path in (self.out, self.repo, self.repo / "child", self.repo / ".git" / "out"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                snapshot(self.repo, self.sha, path)
        self.assertEqual((self.out / "keep").read_bytes(), b"keep")
        self.assertFalse((self.repo / "child").exists())

    def test_commands_name_overlapping_output(self):
        inside = str(self.repo / "child")
        temp = dict(os.environ, TMPDIR=str(self.repo), TEMP=str(self.repo), TMP=str(self.repo))
        for script, extra, env in (("snapshot.py", ["--out", inside], None),
                                   ("prepare.py", ["--out", inside], None),
                                   ("rehearse.py", ["--table", "table.tsv"], temp)):
            with self.subTest(script=script):
                run = subprocess.run([sys.executable, "-B", "-X", "utf8",
                                      str(Path(__file__).with_name(script)), "--repo", str(self.repo),
                                      "--sha", self.sha, *extra], capture_output=True, env=env, timeout=60)
                output = (run.stdout + run.stderr).decode("utf-8")
                if run.stdout:
                    output = json.loads(run.stdout)["reason"]
                self.assertNotEqual(run.returncode, 0)
                self.assertIn("入力と出力が重なっています", output)

    def test_linked_worktrees_are_protected(self):
        linked = self.root / "linked"
        self.git("worktree", "add", "-q", "--detach", str(linked), self.sha)
        for source, destination in [(self.repo, linked), (linked, self.repo)]:
            with self.subTest(source=source), self.assertRaises(ValueError):
                snapshot(source, self.sha, destination / "child")
            self.assertFalse((destination / "child").exists())

    def test_invalid_sha_and_wrong_object_type(self):
        for ref in ("HEAD", self.sha[:8], "0" * 40, self.tree):
            with self.subTest(ref=ref), self.assertRaises(ValueError):
                snapshot(self.repo, ref, self.out)
            self.assertFalse(self.out.exists())

    def test_block_symlink(self):
        oid = self.git("hash-object", "-w", "--stdin", data=b"../../outside")
        with self.assertRaises(ValueError):
            snapshot(self.repo, self.stage("120000", oid, "link"), self.out)
        self.assertFalse(self.out.exists())

    def test_block_submodule(self):
        with self.assertRaises(ValueError):
            snapshot(self.repo, self.stage("160000", self.sha, "nested"), self.out)
        self.assertFalse(self.out.exists())

    def test_portability(self):
        for name in ("", "..", ".", ".Git", "NUL.txt", "com1", "a:b", "git~1", "/x", "a\\b", "x."):
            with self.subTest(name=name), self.assertRaises(ValueError):
                portable(name)
        self.assertEqual(portable("e\u0301"), portable("É"))
        self.git("config", "core.ignorecase", "false")
        with self.assertRaises(ValueError):
            snapshot(self.repo, self.stage("100644", self.git("rev-parse", "HEAD:go"), "DIR/b"), self.out)
        self.assertFalse(self.out.exists())

    def test_missing_blob_cleans_only_new_output(self):
        oid = self.git("rev-parse", "HEAD:go")
        blob = self.repo / ".git" / "objects" / oid[:2] / oid[2:]
        blob.chmod(stat.S_IREAD | stat.S_IWRITE)  # Windows refuses to delete read-only files
        blob.unlink()
        with self.assertRaises(ValueError):
            snapshot(self.repo, self.sha, self.out)
        self.assertFalse(self.out.exists())
        self.assertTrue((self.repo / "go").exists())


if __name__ == "__main__":
    unittest.main()
