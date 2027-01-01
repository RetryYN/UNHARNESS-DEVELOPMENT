"""Damage exported files, reports and the source deliberately. Each fault must reach the verdict."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest import main, skipUnless
from unittest.mock import patch

import snapshot_check
from snapshot import git_options, snapshot
from test_snapshot import Snapshot as Fixture


def link(path, target):
    """A directory junction needs no privilege on Windows."""
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(path))
    else:
        path.symlink_to(target, target_is_directory=True)


class SnapshotCheck(Fixture):
    # Reuse the synthetic repository, not the inherited cases.
    for _name in [n for n in dir(Fixture) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def files(self):
        return snapshot_check.listing(*git_options(self.repo), self.sha)

    def verdict(self, change=lambda out: None, report=lambda claim: claim, repo=None):
        """Run the command with a faulty exporter. Return its exit code and problems."""
        def export(source, sha, out):
            claim = snapshot(source, sha, out)
            change(out)
            return report(claim)
        output = StringIO()
        with patch.object(snapshot_check, "snapshot", export), redirect_stdout(output):
            code = snapshot_check.main(["--repo", str(repo or self.repo), "--sha", self.sha])
        return code, json.loads(output.getvalue())["problems"]

    def test_clean_export_measures_the_same_facts(self):
        self.assertEqual(self.verdict(), (0, []))
        claim = snapshot(self.repo, self.sha, self.out)
        problems, facts = snapshot_check.inspect(self.out, self.files(), os.name == "posix")
        self.assertEqual(problems, [])
        self.assertEqual(facts, {key: claim[key] for key in facts})

    def test_bare_repository(self):
        bare = self.root / "mirror.git"
        self.git("clone", "-q", "--bare", "--template=", str(self.repo), str(bare))
        self.assertEqual(self.verdict(repo=bare), (0, []))

    def test_damage_in_either_export(self):
        def flip(out):
            data = (out / "dir/a.bin").read_bytes()
            (out / "dir/a.bin").write_bytes(b"\xff" + data[1:])  # Same length.

        def replace(out):
            (out / "go").unlink()
            (out / "go").mkdir()

        def relink(out):
            (out / "go").unlink()
            link(out / "go", self.repo)
        cases = [("content", flip, ["content", "not-reproducible", "report"]),
                 ("missing", lambda out: (out / "空.txt").unlink(), ["missing", "not-reproducible", "report"]),
                 ("file", lambda out: (out / "dir/new").write_bytes(b""), ["extra"]),
                 ("folder", lambda out: (out / "dir/empty").mkdir(), ["extra"]),
                 ("type", replace, ["extra", "missing", "not-reproducible", "report"]),
                 ("relink", relink, ["missing", "not-reproducible", "report", "type"]),
                 ("link", lambda out: link(out / "linked", self.repo), ["extra"])]
        for name, change, expected in cases:
            for target in ("first", "second"):
                with self.subTest(name=name, target=target):
                    self.assertEqual(self.verdict(lambda out: change(out) if out.name == target else None),
                                     (1, expected))

    def test_linked_directory_with_the_right_files(self):
        snapshot(self.repo, self.sha, self.out)
        (self.out / "dir").rename(self.root / "moved")
        link(self.out / "dir", self.root / "moved")
        self.assertEqual(sorted(snapshot_check.inspect(self.out, self.files(), posix=False)[0]), ["extra", "missing"])

    def test_reports_are_compared_with_the_disk(self):
        for key, value in (("manifest_sha256", "0" * 64), ("tree_sha", "f" * 40), ("source_sha", "f" * 40),
                           ("bytes", 0), ("tracked_files", 999), ("executable_files", 0),
                           ("schema", "snapshot/v0")):
            with self.subTest(key=key):
                self.assertEqual(self.verdict(report=lambda claim: {**claim, key: value}), (1, ["report"] * 2))

    def test_modes(self):
        snapshot(self.repo, self.sha, self.out)
        path = self.out / "go"
        actual = path.stat().st_mode & 0o777
        oid = self.files()["go"][1]
        for rel in set(self.contents) - {"go"}:
            (self.out / rel).unlink()
        (self.out / "dir").rmdir()
        for mode, problems in ((actual, []), (actual ^ 0o100, ["mode"]), (actual ^ 0o001, ["mode"])):
            files = {"go": (f"100{mode:o}", oid)}
            with self.subTest(mode=mode):
                self.assertEqual(snapshot_check.inspect(self.out, files, posix=True)[0], problems)
                self.assertEqual(snapshot_check.inspect(self.out, files, posix=False)[0], [])
        for name, unverified in (("posix", 0), ("nt", len(self.contents))):
            work = self.root / name
            work.mkdir()
            with patch.object(snapshot_check, "os", type("Named", (), {"name": name, "fsdecode": os.fsdecode})):
                checked = snapshot_check.check(self.repo, self.sha, work)
                self.assertEqual(checked["modes_unverified"], unverified)
                self.assertEqual(
                    checked["environment"]["posix_modes_verified"],
                    name == "posix" and "mode" not in checked["problems"],
                )
                if name == "nt":
                    self.assertEqual(len(checked["unverified"]), 1)
                    entry = checked["unverified"][0]
                    self.assertTrue(entry["reason"])
                    self.assertEqual(entry["count"], len(self.contents))
                    self.assertEqual(entry["paths"], sorted(self.contents))
                    self.assertEqual(checked["environment_differences"][0]["kind"], "posix_mode_unsupported")
                    self.assertEqual(checked["environment_differences"][0]["count"], len(self.contents))
                    self.assertEqual(checked["environment_differences"][0]["executable_count"], 1)
                else:
                    self.assertEqual(checked["unverified"], [])
                    self.assertEqual(checked["environment_differences"], [])
                # The command checks modes only where the platform holds them. Windows keeps 0o666.
                code, problems = self.verdict(lambda out: (out / "go").chmod(0o744))
            self.assertEqual((code, "mode" in problems), (1, True) if name == "posix" else (0, False))

        # POSIX check with all exported files removed must not report posix_modes_verified as True.
        def wiping_export(source, sha, out):
            claim = snapshot(source, sha, out)
            for rel in self.contents:
                (out / rel).unlink()
            return claim

        wiped_work = self.root / "posix_wiped"
        wiped_work.mkdir()
        with patch.object(snapshot_check, "os", type("Named", (), {"name": "posix", "fsdecode": os.fsdecode})), \
                patch.object(snapshot_check, "snapshot", wiping_export):
            wiped = snapshot_check.check(self.repo, self.sha, wiped_work)
        self.assertEqual(wiped["tracked_files"], 0)
        self.assertFalse(wiped["environment"]["posix_modes_verified"])
        self.assertEqual(wiped["modes_unverified"], len(self.contents))
        self.assertEqual(len(wiped["unverified"]), 1)
        self.assertEqual(wiped["unverified"][0]["count"], len(self.contents))
        self.assertEqual(wiped["unverified"][0]["paths"], sorted(self.contents))
        self.assertTrue(wiped["unverified"][0]["reason"])

    def test_unsupported_mode_stops(self):
        oid = self.git("hash-object", "-w", "--stdin", data=b"target")
        self.sha = self.stage("120000", oid, "link")
        with self.assertRaises(ValueError):
            self.files()
        for sha in (self.sha, "0" * 40):
            with self.subTest(sha=sha), redirect_stdout(StringIO()) as output, redirect_stderr(StringIO()):
                self.assertEqual(snapshot_check.main(["--repo", str(self.repo), "--sha", sha]), 1)
                self.assertEqual(output.getvalue(), "")

    @skipUnless(hasattr(os, "geteuid") and os.geteuid(), "an unprivileged POSIX user is required")
    def test_unreadable_directory_stops(self):
        snapshot(self.repo, self.sha, self.out)
        closed = self.out / "dir/closed"
        closed.mkdir(mode=0)
        self.addCleanup(closed.chmod, 0o700)
        with self.assertRaises(PermissionError):
            snapshot_check.inspect(self.out, self.files(), posix=True)

    def test_source_changes(self):
        (self.repo / ".git/info").mkdir(exist_ok=True)
        (self.repo / ".git/info/exclude").write_text("*.ignored\n")
        (self.repo / "notes").write_bytes(b"mine")
        (self.repo / "go").write_bytes(b"edited")
        cases = {"untracked": lambda: (self.repo / "notes").write_bytes(b"lost"),
                 "edited": lambda: (self.repo / "go").write_bytes(b"broken"),
                 "ignored": lambda: (self.repo / "new.ignored").write_bytes(b""),
                 "tag": lambda: self.git("tag", "new"),
                 "config": lambda: self.git("config", "core.autocrlf", "true"),
                 "index": lambda: self.git("add", "go")}
        for name, change in cases.items():
            with self.subTest(name=name):
                self.assertEqual(self.verdict(), (0, []))
                self.assertEqual(self.verdict(lambda out: change() if out.name == "first" else None),
                                 (1, ["source-changed"]))

    def test_linked_worktree_watches_the_shared_storage(self):
        linked = self.root / "worktree"
        self.git("worktree", "add", "-q", "--detach", str(linked), self.sha)
        self.assertEqual(self.verdict(repo=linked), (0, []))
        self.assertEqual(self.verdict(lambda out: self.git("tag", "-f", "new"), repo=linked), (1, ["source-changed"]))

    def test_command_compares_platforms(self):
        command = [sys.executable, "-B", str(Path(__file__).with_name("snapshot_check.py")),
                   "--repo", str(self.repo), "--sha", self.sha]
        first = subprocess.run(command, capture_output=True)
        self.assertEqual(first.returncode, 0)
        digest = json.loads(first.stdout)["manifest_sha256"]
        for expected, code, problems in ((digest, 0, []), ("0" * 64, 1, ["platforms-differ"]),
                                         ("", 1, ["platforms-differ"])):
            with self.subTest(expected=expected):
                run = subprocess.run([*command, "--expect", expected], capture_output=True)
                self.assertEqual((run.returncode, json.loads(run.stdout)["problems"]), (code, problems))


del Fixture

if __name__ == "__main__":
    main()
