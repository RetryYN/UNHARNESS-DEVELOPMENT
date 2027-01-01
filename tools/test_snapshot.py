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

from snapshot import (
    OutputOverlap,
    audit_tree_entries,
    git_options,
    is_symlink_outside,
    portable,
    snapshot,
    snapshot_with_manifest,
    verify_exported_attributes,
)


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

    def test_hooks_and_local_config_not_executed(self):
        marker = self.root / "executed"
        hooks = self.root / "hooks"
        hooks.mkdir()
        for name in ("pre-commit", "post-checkout", "post-merge", "reference-transaction"):
            hook = hooks / name
            hook.write_text(f"#!/bin/sh\necho x > '{marker}'\n", encoding="utf-8")
            hook.chmod(0o755)
        self.git("config", "core.hooksPath", str(hooks))
        self.git("config", "core.fsmonitor", f"{sys.executable} -c \"open({str(marker)!r},'w').write('x')\"")
        fake_cfg = self.root / "global.gitconfig"
        fake_cfg.write_text("[core]\n\thooksPath = " + str(hooks) + "\n", encoding="utf-8")
        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(fake_cfg), "GIT_CONFIG_SYSTEM": str(fake_cfg)}):
            first = snapshot(self.repo, self.sha, self.out)
            second = snapshot(self.repo, self.sha, self.root / "second")
        self.assertEqual(first, second)
        self.assertFalse(marker.exists())

    def test_output_parent_rejected(self):
        with self.assertRaisesRegex(ValueError, "既存の出力先"):
            snapshot(self.repo, self.sha, self.repo.parent)
        with self.assertRaises(OutputOverlap):
            git_options(self.repo, self.repo.parent)

    def test_is_symlink_outside(self):
        for safe in (("link", "a.txt"), ("dir/link", "../go"), ("a/b/link", "./c.txt"), ("a/b/link", "../c/d")):
            with self.subTest(case=safe):
                self.assertFalse(is_symlink_outside(*safe))
        for unsafe in (
            ("link", "/etc/passwd"),
            ("link", "\\\\server\\share\\x"),
            ("link", "C:\\Windows\\System32"),
            ("link", "C:relative"),
            ("link", "../outside"),
            ("dir/link", "../../outside"),
            ("a/b/link", "x/../../../../outside"),
            ("link", ""),
            ("link", "bad\x00target"),
        ):
            with self.subTest(case=unsafe):
                self.assertTrue(is_symlink_outside(*unsafe))

    def test_snapshot_with_manifest_and_unverified_reasons(self):
        result = snapshot_with_manifest(self.repo, self.sha, self.out)
        other = self.root / "other"
        self.assertEqual(result["summary"], snapshot(self.repo, self.sha, other))
        manifest = result["manifest"]
        self.assertEqual(manifest["schema"], "snapshot-manifest/v1")
        self.assertEqual(manifest["source_sha"], self.sha)
        self.assertEqual(manifest["tree_sha"], self.tree)
        self.assertEqual(manifest["manifest_sha256"], result["summary"]["manifest_sha256"])
        self.assertEqual(manifest["problems"], [])
        self.assertEqual(len(manifest["files"]), len(self.contents))
        self.assertNotIn(str(self.repo), json.dumps(manifest))
        if os.name == "posix":
            self.assertTrue(manifest["posix_modes_verified"])
            self.assertEqual(manifest["unverified"], [])
        else:
            self.assertFalse(manifest["posix_modes_verified"])
            self.assertEqual(len(manifest["unverified"]), len(self.contents))
            self.assertTrue(any(d["kind"] == "posix_mode_unsupported" and d["executable_count"] == 1
                                for d in manifest["environment_differences"]))

        # Verify non-POSIX + missing-symlink reporting deterministically on every OS.
        entries = [(f["path"], f["git_mode"], f["sha256"]) for f in manifest["files"]]
        sim = verify_exported_attributes(
            entries, self.out, posix=False,
            symlink_probe={"supported": False, "reason": "PermissionError (1314)"},
        )
        self.assertFalse(sim["posix_modes_verified"])
        self.assertEqual(sim["problems"], [])
        self.assertEqual(len(sim["unverified"]), len(self.contents))
        self.assertEqual({d["kind"] for d in sim["environment_differences"]},
                         {"posix_mode_unsupported", "symlink_unsupported"})

    def test_cli_manifest_flag_and_overwrite_refusal(self):
        manifest_path = self.root / "manifest.json"
        script = str(Path(__file__).with_name("snapshot.py"))
        cmd = [sys.executable, "-B", "-X", "utf8", script,
               "--repo", str(self.repo), "--sha", self.sha,
               "--out", str(self.out), "--manifest", str(manifest_path)]
        run = subprocess.run(cmd, capture_output=True)
        self.assertEqual(run.returncode, 0, run.stderr.decode("utf-8", errors="replace"))
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema"], "snapshot-manifest/v1")
        self.assertEqual(manifest["problems"], [])
        # Existing manifest path must be refused.
        again = subprocess.run([sys.executable, "-B", "-X", "utf8", script,
                                "--repo", str(self.repo), "--sha", self.sha,
                                "--out", str(self.root / "out2"), "--manifest", str(manifest_path)],
                               capture_output=True)
        self.assertNotEqual(again.returncode, 0)
        self.assertFalse((self.root / "out2").exists())
        # Manifest path inside repo must be refused.
        inside = subprocess.run([sys.executable, "-B", "-X", "utf8", script,
                                 "--repo", str(self.repo), "--sha", self.sha,
                                 "--out", str(self.root / "out3"),
                                 "--manifest", str(self.repo / "manifest.json")],
                                capture_output=True)
        self.assertNotEqual(inside.returncode, 0)
        self.assertFalse((self.repo / "manifest.json").exists())

    def test_audit_tree_entries_symlinks_submodules_and_case_collisions(self):
        self.git("config", "core.ignorecase", "false")
        esc_oid = self.git("hash-object", "-w", "--stdin", data=b"../../outside")
        int_oid = self.git("hash-object", "-w", "--stdin", data=b"dir/a.bin")
        go_oid = self.git("rev-parse", "HEAD:go")
        self.git("update-index", "--add", "--cacheinfo", "120000", esc_oid, "escape")
        self.git("update-index", "--add", "--cacheinfo", "120000", int_oid, "safe_link")
        self.git("update-index", "--add", "--cacheinfo", "160000", self.sha, "nested")
        self.git("update-index", "--add", "--cacheinfo", "100644", go_oid, "GO")
        sha = self.git("commit-tree", self.git("write-tree"), "-m", "audit-fixture")
        audit = audit_tree_entries(
            self.repo, sha,
            symlink_probe={"supported": False, "reason": "PermissionError (1314)"},
        )
        self.assertEqual(audit["schema"], "snapshot-audit/v1")
        symlinks = {s["path"]: s for s in audit["symlinks"]}
        self.assertTrue(symlinks["escape"]["escapes_root"])
        self.assertFalse(symlinks["safe_link"]["escapes_root"])
        self.assertEqual([s["path"] for s in audit["submodules"]], ["nested"])
        self.assertTrue(any(c["path"] in ("go", "GO") for c in audit["case_collisions"]))
        symlink_unverified = [u for u in audit["unverified"] if u["attribute"] == "symlink"]
        self.assertEqual(len(symlink_unverified), 2)
        self.assertTrue(all(u["reason"] == "PermissionError (1314)" for u in symlink_unverified))
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
