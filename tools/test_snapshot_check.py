"""Damage exported files deliberately. The check must not rely on the exporter's own report."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest import main
from unittest.mock import patch

import snapshot_check
from snapshot import git_options, snapshot
from test_snapshot import Snapshot as Fixture


class SnapshotCheck(Fixture):
    # Reuse the synthetic repository, not the inherited cases.
    for _name in [n for n in dir(Fixture) if n.startswith("test_")]:
        locals()[_name] = None
    del _name

    def inspect(self):
        git, options = git_options(self.repo)
        return snapshot_check.inspect(self.out, snapshot_check.listing(git, options, self.sha))

    def damaged(self, change):
        def export(repo, sha, out):
            report = snapshot(repo, sha, out)
            change(out)
            return report
        work = self.root / "work"
        work.mkdir()
        with patch.object(snapshot_check, "snapshot", export):
            return snapshot_check.check(self.repo, self.sha, work)["problems"]

    def test_match_and_unverified_modes(self):
        report = snapshot(self.repo, self.sha, self.out)
        problems, unverified = self.inspect()
        self.assertEqual(problems, [])
        self.assertEqual(unverified, 0 if os.name == "posix" else report["tracked_files"])

    def test_detects_damage(self):
        def flip(out):
            path = out / "dir/a.bin"
            data = path.read_bytes()
            path.write_bytes(b"\xff" + data[1:])  # Same length.
        cases = {"content": flip,
                 "missing": lambda out: (out / "空.txt").unlink(),
                 "extra": lambda out: (out / "dir/new").write_bytes(b"")}
        for expected, change in cases.items():
            with self.subTest(expected=expected):
                snapshot(self.repo, self.sha, self.out)
                change(self.out)
                self.assertEqual(self.inspect()[0], [expected])
                self.out = self.out.with_name(self.out.name + "x")

    def test_detects_wrong_mode(self):
        snapshot(self.repo, self.sha, self.out)
        git, options = git_options(self.repo)
        files = snapshot_check.listing(git, options, self.sha)
        mode = (self.out / "go").stat().st_mode & 0o777
        files = {"go": ("100644" if mode & 0o100 else "100755", files["go"][1])}
        for rel in set(self.contents) - {"go"}:
            (self.out / rel).unlink()
        self.assertEqual(snapshot_check.inspect(self.out, files, posix=True)[0], ["mode"])

    def test_damage_reaches_the_verdict(self):
        self.assertEqual(self.damaged(lambda out: (out / "go").unlink()), ["missing", "missing"])

    def test_source_change_is_reported(self):
        self.assertEqual(self.damaged(lambda out: (self.repo / "stray").write_bytes(b"")), ["source-changed"])

    def test_command_compares_platforms(self):
        command = [sys.executable, "-B", str(Path(__file__).with_name("snapshot_check.py")),
                   "--repo", str(self.repo), "--sha", self.sha]
        first = subprocess.run(command, capture_output=True)
        self.assertEqual(first.returncode, 0)
        digest = json.loads(first.stdout)["manifest_sha256"]
        self.assertEqual(subprocess.run([*command, "--expect", digest], capture_output=True).returncode, 0)
        other = subprocess.run([*command, "--expect", "0" * 64], capture_output=True)
        self.assertEqual((other.returncode, json.loads(other.stdout)["problems"]), (1, ["platforms-differ"]))
        empty = subprocess.run([*command, "--expect", ""], capture_output=True)
        self.assertEqual(empty.returncode, 1)


del Fixture

if __name__ == "__main__":
    main()
