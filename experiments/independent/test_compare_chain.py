"""Run both comparisons on a disposable copy. A Python stand-in checks the protocol, not Rust or its speed."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import compare_chain as chain

ORACLE = """import hashlib, sys
from pathlib import Path
sys.path.insert(0, {snapshot!r})
from compare import oracle
_, version, run, token, root, workers = sys.argv
assert version == "--v1" and workers in ("1", "4")
print("snapshot/v1", run, token, "complete", {reply})
"""
DIGEST = """import hashlib, sys
from pathlib import Path
names = sys.stdin.buffer.read().decode().split("\\0")[:-1]
h = hashlib.sha256()
for name in names:
    h.update(name.encode() + b"\\0" + hashlib.sha256(Path(name).read_bytes()).digest())
print(len(names), {reply})
"""


class Comparison(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.root = self.folder / "export"
        for name in ("docs", "modules", "tools", "unharness", "experiments/process_review", "experiments/research_quality"):
            shutil.copytree(chain.PROJECT / name, self.root / name, ignore=shutil.ignore_patterns("__pycache__"))
        for path in chain.PROJECT.glob("*.md"):
            shutil.copy(path, self.root)

    def candidate(self, text, reply):
        path = self.folder / "candidate.py"
        path.write_text(text.format(snapshot=str(chain.PROJECT / "experiments/snapshot"), reply=reply), encoding="utf-8")
        return path

    def run_script(self, name, *args):
        return subprocess.run([sys.executable, "-B", "-X", "utf8", chain.HERE / name, "--root", self.root, *args],
                              capture_output=True, text=True, encoding="utf-8")

    def test_chain_binds_every_reply_and_launches_once(self):
        path = self.candidate(ORACLE, "oracle(Path(root))")
        r = self.run_script("compare_chain.py", "--candidate", path, "--rounds", "4")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual((data["launches"], data["replays"]), (20, 20))
        self.assertEqual({k: len(v) for k, v in data["samples"].items()},
                         dict(node=4, candidate1=4, candidate4=4, no_scan=4))
        self.assertEqual({k for k, ok in data["accepted"].items() if ok},
                         {"valid_node", "valid_candidate1", "valid_candidate4", "restored"})

    def test_swap_checks_twice_and_restores_the_reader(self):
        r = self.run_script("direct_swap.py", "--candidate", self.candidate(DIGEST, "h.hexdigest()"), "--rounds", "3")
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        self.assertEqual(data["launches"], 12)
        self.assertEqual({k: len(v) for k, v in data["samples"].items()}, dict(python=3, candidate1=3, candidate4=3))

    def test_wrong_candidates_and_incomplete_rotation(self):
        path = self.candidate(ORACLE, "oracle(Path(root)) + '0'")
        self.assertIn("ValueError", self.run_script("compare_chain.py", "--candidate", path, "--rounds", "4").stderr)
        path = self.candidate(DIGEST, "'0' * 64")
        self.assertIn("wrong digest", self.run_script("direct_swap.py", "--candidate", path, "--rounds", "3").stderr)
        self.assertIn("complete rotations", self.run_script("compare_chain.py", "--rounds", "3").stderr)


if __name__ == "__main__":
    unittest.main()
