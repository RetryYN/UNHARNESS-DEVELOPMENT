"""AT-15/39. A disposable stdio adapter for a single fixed export; no remote tools or user paths."""
import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve()
ROOT = HERE.parents[2]
sys.path[:0] = [str(HERE.parents[1] / "snapshot"), str(ROOT / "tools"), str(ROOT / "modules/design_cycle")]
from exchange import check, oracle, pair
from snapshot import snapshot
from worktree_probe import _runner


def export_revision(manifest, expected):
    # The launcher supplies a trusted export manifest. The three content walkers
    # intentionally ignore executable bits. Never use their content ID alone.
    return f"export/v1/{manifest}/{expected.split()[2]}"


def serve(root, binary, expected, manifest):
    from mcp.server.fastmcp import FastMCP

    server = FastMCP("offline-snapshot")
    pin = expected.split()

    @server.tool()
    def scan(request: str, revision: str, lookup: bool) -> dict[str, object]:
        if request != "trial" or revision != export_revision(manifest, expected):
            return {"state": "unavailable"}
        with closing(sqlite3.connect("trial.db")) as db:
            row = db.execute("SELECT report FROM receipts WHERE request=? AND rev=?",
                             (request, revision)).fetchone()
            if row:
                return json.loads(row[0])
            if lookup:
                return {"state": "unavailable"}
            reference, candidate = pair(root, binary, expected, request, 2)
            current = check(reference)
            shadow = check(candidate)
            report = {"request": request, "revision": revision,
                      "state": "verified-input" if current == "match" else "hold",
                      "reference": current, "candidate": shadow,
                      "logicalBytes": int(pin[1]), "files": int(pin[0]),
                      "unverified": ["product checks", "identity", "subscription", "model cost"]}
            with db:
                db.execute("INSERT INTO receipts VALUES(?,?,?)", (request, revision, json.dumps(report)))
            return report

    server.run(transport="stdio")


class Inspector(unittest.TestCase):
    def test_detached_export(self):
        with TemporaryDirectory() as tmp:
            workspace = Path(tmp).resolve()
            repo, root, executable = (workspace / name for name in ("main", "new", "executable"))
            repo.mkdir()
            git = _runner(workspace)
            git("init", "--template=", "--object-format=sha1", "-b", "main")
            (repo / "case.py").write_bytes(b"value = 1\n")

            def export(path, mode):
                git("add", "--chmod=" + mode, "case.py")
                git("commit", "-m", "fixture " + mode)
                return snapshot(repo, git("rev-parse", "HEAD").strip(), path)

            first, second = export(root, "-x"), export(executable, "+x")
            self.assertEqual([first["executable_files"], second["executable_files"]], [0, 1])
            self.assertNotEqual(first["manifest_sha256"], second["manifest_sha256"])
            expected = oracle(root)
            self.assertEqual(oracle(executable), expected)
            binary = str(Path(os.environ["SNAPSHOT_PROBE"]).resolve(strict=True))
            probes = pair(executable, binary, expected, "trial", 2)
            self.assertEqual([check(p) for p in probes], ["match", "match"])
            rev = export_revision(first["manifest_sha256"], expected)
            mode_rev = export_revision(second["manifest_sha256"], expected)
            self.assertNotEqual(rev, mode_rev)
            with closing(sqlite3.connect(Path(tmp) / "trial.db")) as db:
                db.execute("CREATE TABLE receipts(request,rev,report,PRIMARY KEY(request,rev))")

                def call(lookup, revision=rev, probe="absent", tree=root, manifest=first["manifest_sha256"]):
                    command = ["mcp-inspector", "--cli", "--method", "tools/call",
                               "--tool-name", "scan", "--tool-arg", "request=trial",
                               "revision=" + revision, "lookup=" + json.dumps(lookup),
                               "--", sys.executable, "-B", str(HERE), "serve", tree, probe, expected, manifest]
                    proc = subprocess.run(command, check=False, cwd=tmp, capture_output=True, timeout=25,
                                          env={"HOME": tmp, "PATH": os.environ["PATH"]})
                    self.assertEqual(proc.returncode, 0, proc.stderr.decode()[:1200])
                    response = json.loads(proc.stdout)
                    self.assertFalse(response["isError"])
                    self.assertIn("structuredContent", response)
                    return response["structuredContent"]

                self.assertEqual(call(True), {"state": "unavailable"})
                got = call(False, probe=binary)
                self.assertEqual(got["revision"], rev)
                self.assertEqual((got["state"], got["candidate"], got["files"], got["logicalBytes"]),
                                 ("verified-input", "match", 1, 10))
                # An independently launched server for the other mode sees the
                # same content and DB but cannot reuse the first receipt.
                self.assertEqual(call(True, mode_rev, tree=executable, manifest=second["manifest_sha256"]),
                                 {"state": "unavailable"})
                # Start a new server without a Rust binary or input tree. Only the pinned
                # result can be queried; the server did not silently rescan current files.
                (root / "case.py").write_bytes(b"value = 2\n")
                other = export_revision(first["manifest_sha256"], oracle(root))
                root.rename(Path(tmp) / "detached")
                self.assertEqual(call(True), got)
                self.assertEqual(call(True, other), {"state": "unavailable"})
                self.assertEqual(db.execute("SELECT count(*) FROM receipts").fetchone(), (1,))


if __name__ == "__main__":
    if sys.argv[1:2] == ["serve"]:
        serve(Path(sys.argv[2]), sys.argv[3], sys.argv[4], sys.argv[5])
    else:
        unittest.main(verbosity=2)
