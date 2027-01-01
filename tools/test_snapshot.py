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

import snapshot as snapshot_mod
from snapshot import (
    OutputOverlap,
    git_options,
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
        fsmonitor_cmd = (
            f"'{Path(sys.executable).as_posix()}' -c "
            f"\"open('{marker.as_posix()}','w').write('x')\""
        )
        self.git("config", "core.hooksPath", str(hooks))
        self.git("config", "core.fsmonitor", fsmonitor_cmd)
        fake_cfg = self.root / "global.gitconfig"
        fake_cfg.write_text("[core]\n\thooksPath = " + str(hooks) + "\n", encoding="utf-8")
        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(fake_cfg), "GIT_CONFIG_SYSTEM": str(fake_cfg)}):
            first = snapshot(self.repo, self.sha, self.out)
            second = snapshot(self.repo, self.sha, self.root / "second")
        self.assertEqual(first, second)
        self.assertFalse(marker.exists())
        # Counterexample: without isolation flags, git actually runs fsmonitor and creates the marker.
        subprocess.run(["git", "-C", str(self.repo), "status"], check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, env=self.env)
        self.assertTrue(marker.exists())

    def test_block_case_collision(self):
        self.git("config", "core.ignorecase", "false")
        go_oid = self.git("rev-parse", "HEAD:go")
        with self.assertRaisesRegex(ValueError, "衝突"):
            snapshot(self.repo, self.stage("100644", go_oid, "GO"), self.out)
        self.assertFalse(self.out.exists())

    def test_git_options_isolates_hooks_fsmonitor_and_config(self):
        with patch.dict(os.environ, {"GIT_DIR": "bad", "GIT_CONFIG_GLOBAL": "bad", "GIT_CONFIG_SYSTEM": "bad"}):
            git, options = git_options(self.repo)
        self.assertIn("core.fsmonitor=false", git)
        self.assertIn("core.hooksPath=" + os.devnull, git)
        env = options["env"]
        self.assertEqual(env.get("GIT_CONFIG_NOSYSTEM"), "1")
        self.assertEqual(env.get("GIT_CONFIG_GLOBAL"), os.devnull)
        self.assertNotIn("GIT_DIR", env)
        self.assertNotIn("GIT_CONFIG_SYSTEM", env)

    def test_output_parent_rejected(self):
        with self.assertRaisesRegex(ValueError, "既存の出力先"):
            snapshot(self.repo, self.sha, self.repo.parent)
        with self.assertRaises(OutputOverlap):
            git_options(self.repo, self.repo.parent)

    def test_snapshot_with_manifest_and_unverified_reasons(self):
        summary, manifest = snapshot_with_manifest(self.repo, self.sha, self.out)
        other = self.root / "other"
        self.assertEqual(summary, snapshot(self.repo, self.sha, other))
        self.assertEqual(manifest["schema"], "snapshot-manifest/v1")
        self.assertEqual(manifest["source_sha"], self.sha)
        self.assertEqual(manifest["tree_sha"], self.tree)
        self.assertEqual(manifest["manifest_sha256"], summary["manifest_sha256"])
        self.assertEqual(manifest["problems"], [])
        self.assertEqual(len(manifest["files"]), len(self.contents))
        self.assertNotIn(str(self.repo), json.dumps(manifest))
        for entry in manifest["files"]:
            self.assertEqual(entry["size"], len(self.contents[entry["path"]]))
        if os.name == "posix":
            self.assertTrue(manifest["posix_modes_verified"])
            self.assertEqual(manifest["unverified"], [])
            for entry in manifest["files"]:
                self.assertEqual(entry["mode_status"], "verified")
        else:
            self.assertFalse(manifest["posix_modes_verified"])
            self.assertEqual(len(manifest["unverified"]), 1)
            group = manifest["unverified"][0]
            self.assertEqual(set(group.keys()), {"reason", "count", "paths"})
            self.assertTrue(group["reason"])
            self.assertEqual(group["count"], len(self.contents))
            self.assertEqual(group["paths"], sorted(self.contents))
            for entry in manifest["files"]:
                self.assertEqual(entry["mode_status"], "unverified")
            self.assertEqual(len(manifest["environment_differences"]), 1)
            diff = manifest["environment_differences"][0]
            self.assertEqual(diff["kind"], "posix_mode_unsupported")
            self.assertEqual(diff["count"], len(self.contents))
            self.assertEqual(diff["executable_count"], 1)
            self.assertTrue(diff["reason"])

        entries = [(f["path"], f["git_mode"], f["sha256"]) for f in manifest["files"]]
        sim = verify_exported_attributes(entries, self.out, posix=False)
        self.assertFalse(sim["posix_modes_verified"])
        self.assertEqual(sim["problems"], [])
        self.assertEqual(len(sim["unverified"]), 1)
        self.assertEqual(set(sim["unverified"][0].keys()), {"reason", "count", "paths"})
        self.assertEqual(sim["unverified"][0]["count"], len(self.contents))
        self.assertEqual(sim["unverified"][0]["paths"], sorted(self.contents))
        for entry in sim["files"]:
            self.assertEqual(entry["mode_status"], "unverified")
        self.assertEqual({d["kind"] for d in sim["environment_differences"]}, {"posix_mode_unsupported"})
        self.assertEqual(sim["environment_differences"][0]["count"], len(self.contents))

    def test_verify_exported_attributes_rejects_faults(self):
        def make_export(name):
            out = self.root / name
            _, manifest = snapshot_with_manifest(self.repo, self.sha, out)
            entries = [(f["path"], f["git_mode"], f["sha256"]) for f in manifest["files"]]
            return out, entries

        def make_link(path, target):
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(target), str(path))
            else:
                path.symlink_to(target, target_is_directory=True)

        # content
        out, entries = make_export("fault_content")
        data = (out / "dir/a.bin").read_bytes()
        (out / "dir/a.bin").write_bytes(b"\xff" + data[1:])
        checked = verify_exported_attributes(entries, out, posix=False)
        self.assertEqual(checked["problems"], ["content"])
        by_path = {f["path"]: f for f in checked["files"]}
        self.assertFalse(by_path["dir/a.bin"]["content_verified"])
        self.assertEqual(by_path["dir/a.bin"]["size"], len(data))

        # missing (partial)
        out, entries = make_export("fault_missing")
        (out / "空.txt").unlink()
        checked = verify_exported_attributes(entries, out, posix=False)
        self.assertEqual(checked["problems"], ["missing"])
        by_path = {f["path"]: f for f in checked["files"]}
        self.assertEqual(by_path["空.txt"]["observed_kind"], "missing")
        self.assertEqual(by_path["空.txt"]["mode_status"], "unverified")

        # missing under posix=True: partial missing -> posix_modes_verified is False, missing file is unverified
        actual_entries = [
            (p, f"100{(out / p).stat().st_mode & 0o777:03o}", s) if (out / p).exists() else (p, m, s)
            for p, m, s in entries
        ]
        checked = verify_exported_attributes(actual_entries, out, posix=True)
        self.assertEqual(checked["problems"], ["missing"])
        self.assertFalse(checked["posix_modes_verified"])
        by_path = {f["path"]: f for f in checked["files"]}
        self.assertEqual(by_path["空.txt"]["mode_status"], "unverified")
        self.assertEqual(by_path["go"]["mode_status"], "verified")
        self.assertEqual(len(checked["unverified"]), 1)
        self.assertEqual(checked["unverified"][0]["paths"], ["空.txt"])
        self.assertEqual(checked["unverified"][0]["count"], 1)
        self.assertTrue(checked["unverified"][0]["reason"])

        # missing output root under posix=True -> all files unverified, posix_modes_verified is False
        missing_root = self.root / "does_not_exist"
        checked = verify_exported_attributes(entries, missing_root, posix=True)
        self.assertEqual(checked["problems"], ["missing"] * len(entries))
        self.assertFalse(checked["posix_modes_verified"])
        self.assertTrue(all(f["mode_status"] == "unverified" for f in checked["files"]))
        self.assertEqual(len(checked["unverified"]), 1)
        self.assertEqual(checked["unverified"][0]["count"], len(entries))
        self.assertEqual(checked["unverified"][0]["paths"], sorted(p for p, _, _ in entries))
        self.assertTrue(checked["unverified"][0]["reason"])

        # all files deleted under posix=True -> all files unverified, posix_modes_verified is False
        empty_out = self.root / "fault_all_missing"
        empty_out.mkdir()
        checked = verify_exported_attributes(entries, empty_out, posix=True)
        self.assertEqual(checked["problems"], ["missing"] * len(entries))
        self.assertFalse(checked["posix_modes_verified"])
        self.assertTrue(all(f["mode_status"] == "unverified" for f in checked["files"]))
        self.assertEqual(len(checked["unverified"]), 1)
        self.assertEqual(checked["unverified"][0]["count"], len(entries))
        self.assertEqual(checked["unverified"][0]["paths"], sorted(p for p, _, _ in entries))

        # type
        out, entries = make_export("fault_type")
        (out / "go").unlink()
        (out / "go").mkdir()
        checked = verify_exported_attributes(entries, out, posix=False)
        self.assertEqual(checked["problems"], ["type"])
        by_path = {f["path"]: f for f in checked["files"]}
        self.assertEqual(by_path["go"]["observed_kind"], "dir")
        self.assertEqual(by_path["go"]["mode_status"], "unverified")

        # mode mismatch -> posix_modes_verified must be False; full mode bits compared (not just exec bit)
        out, entries = make_export("fault_mode")
        actual_entries = [(p, f"100{(out / p).stat().st_mode & 0o777:03o}", s) for p, _, s in entries]
        ok_checked = verify_exported_attributes(actual_entries, out, posix=True)
        self.assertEqual(ok_checked["problems"], [])
        self.assertTrue(ok_checked["posix_modes_verified"])
        # Non-mode problem (extra file) must NOT flip posix_modes_verified to False when all modes matched.
        (out / "extra_top.txt").write_bytes(b"extra")
        extra_ok = verify_exported_attributes(actual_entries, out, posix=True)
        self.assertEqual(extra_ok["problems"], ["extra"])
        self.assertTrue(extra_ok["posix_modes_verified"])
        (out / "extra_top.txt").unlink()
        # Non-exec bit difference must still be caught as mode mismatch.
        go_actual = (out / "go").stat().st_mode & 0o777
        for bit in (0o100, 0o020, 0o004):
            wrong_mode = f"100{go_actual ^ bit:03o}"
            wrong_entries = [(p, wrong_mode if p == "go" else m, s) for p, m, s in actual_entries]
            checked = verify_exported_attributes(wrong_entries, out, posix=True)
            self.assertEqual(checked["problems"], ["mode"])
            self.assertFalse(checked["posix_modes_verified"])
            by_path = {f["path"]: f for f in checked["files"]}
            self.assertEqual(by_path["go"]["mode_status"], "mismatch")

        # extra deep file and extra deep directory (plus sibling file in expected dir)
        out, entries = make_export("fault_extra")
        (out / "dir/sub/extra.txt").parent.mkdir(parents=True)
        (out / "dir/sub/extra.txt").write_bytes(b"extra")
        checked = verify_exported_attributes(entries, out, posix=False)
        self.assertEqual(checked["problems"], ["extra"])
        (out / "dir/extra_sibling.txt").write_bytes(b"extra")
        checked = verify_exported_attributes(entries, out, posix=False)
        self.assertEqual(checked["problems"], ["extra", "extra"])
        out2, entries2 = make_export("fault_extra_dir")
        (out2 / "dir/sub/empty_dir").mkdir(parents=True)
        checked = verify_exported_attributes(entries2, out2, posix=False)
        self.assertEqual(checked["problems"], ["extra"])

        # parent folder replaced by link/junction with matching content behind it (posix=True)
        out, entries = make_export("fault_parent")
        actual_entries = [(p, f"100{(out / p).stat().st_mode & 0o777:03o}", s) for p, _, s in entries]
        moved = self.root / "moved_dir"
        (out / "dir").rename(moved)
        make_link(out / "dir", moved)
        checked = verify_exported_attributes(actual_entries, out, posix=True)
        self.assertEqual(checked["problems"], ["type"])
        self.assertFalse(checked["posix_modes_verified"])
        by_path = {f["path"]: f for f in checked["files"]}
        self.assertFalse(by_path["dir/a.bin"]["content_verified"])
        self.assertEqual(by_path["dir/a.bin"]["mode_status"], "unverified")
        self.assertEqual(checked["unverified"][0]["paths"], ["dir/a.bin"])
        self.assertIn("parent directory replaced", checked["unverified"][0]["reason"])

        # deep ancestor (non-immediate parent) replaced by link/junction
        deep_out = self.root / "fault_deep_parent"
        deep_leaf = deep_out / "deep/mid/leaf.txt"
        deep_leaf.parent.mkdir(parents=True)
        payload = b"deep"
        deep_leaf.write_bytes(payload)
        deep_mode = f"100{deep_leaf.stat().st_mode & 0o777:03o}"
        deep_entries = [("deep/mid/leaf.txt", deep_mode, hashlib.sha256(payload).hexdigest())]
        moved_deep = self.root / "moved_deep"
        (deep_out / "deep").rename(moved_deep)
        make_link(deep_out / "deep", moved_deep)
        checked = verify_exported_attributes(deep_entries, deep_out, posix=True)
        self.assertEqual(checked["problems"], ["type"])
        self.assertFalse(checked["posix_modes_verified"])
        self.assertEqual(checked["files"][0]["mode_status"], "unverified")
        self.assertEqual(checked["unverified"][0]["paths"], ["deep/mid/leaf.txt"])

    def test_cli_manifest_flag_and_overwrite_refusal(self):
        manifest_path = self.root / "manifest.json"
        script = str(Path(__file__).with_name("snapshot.py"))
        cmd = [sys.executable, "-B", "-X", "utf8", script,
               "--repo", str(self.repo), "--sha", self.sha,
               "--out", str(self.out), "--manifest", str(manifest_path)]
        run = subprocess.run(cmd, capture_output=True)
        self.assertEqual(run.returncode, 0, run.stderr.decode("utf-8", errors="replace"))
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        summary = json.loads(run.stdout.decode("utf-8"))
        self.assertEqual(manifest["schema"], "snapshot-manifest/v1")
        self.assertEqual(manifest["source_sha"], self.sha)
        self.assertEqual(manifest["tree_sha"], self.tree)
        self.assertEqual(manifest["manifest_sha256"], summary["manifest_sha256"])
        self.assertEqual(manifest["problems"], [])
        self.assertEqual(len(manifest["files"]), len(self.contents))
        self.assertIn("environment", manifest)
        self.assertIn("posix_modes_verified", manifest)
        self.assertIn("unverified", manifest)
        self.assertIn("environment_differences", manifest)
        if os.name == "nt":
            self.assertFalse(manifest["posix_modes_verified"])
            self.assertEqual(len(manifest["unverified"]), 1)
            self.assertEqual(manifest["unverified"][0]["count"], len(self.contents))
            self.assertTrue(manifest["unverified"][0]["reason"])
        # Existing manifest path must be refused.
        again = subprocess.run([sys.executable, "-B", "-X", "utf8", script,
                                "--repo", str(self.repo), "--sha", self.sha,
                                "--out", str(self.root / "out2"), "--manifest", str(manifest_path)],
                               capture_output=True)
        self.assertNotEqual(again.returncode, 0)
        self.assertFalse((self.root / "out2").exists())
        # Non-portable manifest filename must be refused before export.
        bad_name = subprocess.run([sys.executable, "-B", "-X", "utf8", script,
                                   "--repo", str(self.repo), "--sha", self.sha,
                                   "--out", str(self.root / "out_bad_name"),
                                   "--manifest", str(self.root / "NUL.txt")],
                                  capture_output=True)
        self.assertNotEqual(bad_name.returncode, 0)
        self.assertFalse((self.root / "out_bad_name").exists())
        # Unwritable long manifest filename (>300 chars) must fail without leaving --out behind.
        long_out = self.root / "out_long_manifest"
        long_man = self.root / ("m" * 300 + ".json")
        long_res = subprocess.run([sys.executable, "-B", "-X", "utf8", script,
                                   "--repo", str(self.repo), "--sha", self.sha,
                                   "--out", str(long_out), "--manifest", str(long_man)],
                                  capture_output=True)
        self.assertNotEqual(long_res.returncode, 0)
        self.assertNotIn(long_man.name, os.listdir(self.root))
        self.assertFalse(long_out.exists())
        # Manifest path inside repo must be refused.
        inside = subprocess.run([sys.executable, "-B", "-X", "utf8", script,
                                 "--repo", str(self.repo), "--sha", self.sha,
                                 "--out", str(self.root / "out3"),
                                 "--manifest", str(self.repo / "manifest.json")],
                                capture_output=True)
        self.assertNotEqual(inside.returncode, 0)
        self.assertFalse((self.repo / "manifest.json").exists())
        # Manifest path resolving into --out through a link/junction must be refused.
        link_out = self.root / "overlap_link_out"
        link_out.mkdir()
        link_alias = self.root / "overlap_link_alias"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(link_out), str(link_alias))
        else:
            link_alias.symlink_to(link_out, target_is_directory=True)
        via_link = subprocess.run([sys.executable, "-B", "-X", "utf8", script,
                                   "--repo", str(self.repo), "--sha", self.sha,
                                   "--out", str(link_out),
                                   "--manifest", str(link_alias / "m.json")],
                                  capture_output=True)
        self.assertNotEqual(via_link.returncode, 0)
        self.assertIn("重なっています", via_link.stderr.decode("utf-8", errors="replace"))
        self.assertFalse((link_out / "m.json").exists())
        # Overlapping --out and --manifest must be refused before export leaves anything behind.
        for label, out_rel, man_rel in (
            ("same", "overlap_same", "overlap_same"),
            ("child", "overlap_child", "overlap_child/m.json"),
            ("parent", "overlap_parent/sub", "overlap_parent"),
        ):
            with self.subTest(label=label):
                out_p = self.root / out_rel
                man_p = self.root / man_rel
                res = subprocess.run([sys.executable, "-B", "-X", "utf8", script,
                                      "--repo", str(self.repo), "--sha", self.sha,
                                      "--out", str(out_p), "--manifest", str(man_p)],
                                     capture_output=True)
                self.assertNotEqual(res.returncode, 0)
                self.assertIn("重なっています", res.stderr.decode("utf-8", errors="replace"))
                self.assertFalse(out_p.exists())

    def test_cli_manifest_problems_returns_nonzero(self):
        out_p = self.root / "out_problem"
        man_p = self.root / "man_problem.json"
        fake_result = (
            {"schema": "snapshot/v1", "manifest_sha256": "0" * 64},
            {"schema": "snapshot-manifest/v1", "problems": ["content"]},
        )
        from contextlib import redirect_stdout
        from io import StringIO
        buf = StringIO()
        argv = ["snapshot.py", "--repo", str(self.repo), "--sha", self.sha,
                "--out", str(out_p), "--manifest", str(man_p)]
        with patch.object(snapshot_mod, "snapshot_with_manifest", return_value=fake_result), \
                patch.object(sys, "argv", argv), redirect_stdout(buf):
            code = snapshot_mod.main()
        self.assertEqual(code, 1)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["problems"], ["content"])
        self.assertTrue(man_p.exists())


if __name__ == "__main__":
    unittest.main()
