"""Offline checks on synthetic totals and on the current worker. results.jsonl holds no measured cost."""
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
RECORD = HERE / "results.jsonl"


def summarize(path):
    return subprocess.run([sys.executable, "-B", HERE / "summarize.py", path],
                          text=True, capture_output=True, timeout=15)


class SyntheticTrials(unittest.TestCase):
    def test_recompute_synthetic_totals(self):
        self.assertTrue(all(json.loads(line)["synthetic"] is True for line in RECORD.read_text("utf8").splitlines()))
        result = summarize(RECORD)
        self.assertEqual(result.returncode, 0, result.stderr)
        # Both modes, in report order. Exclude pause, revocation and reassignment.
        totals = [line for line in result.stdout.splitlines() if " wall s " in line]
        self.assertEqual(totals, [
            "restart wall s 1.08 median ms 135.0 CPU s 0.4 peak MiB 96.0",
            "crash + restart wall s 2.96 median ms 370.0 CPU s 0.88 peak MiB 96.0",
            "including other wall s 5.36 median ms 670.0 CPU s 1.44 peak MiB 112.0",
            "restart wall s 3.48 median ms 435.0 CPU s 1.2 peak MiB 128.0",
            "crash + restart wall s 7.76 median ms 970.0 CPU s 2.48 peak MiB 128.0",
            "including other wall s 12.56 median ms 1570.0 CPU s 3.84 peak MiB 144.0",
        ])

    def test_missing_duplicate_and_false_receipt_are_rejected(self):
        rows = RECORD.read_text("utf-8-sig").splitlines()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "invalid.jsonl"
            for invalid in (rows[:-1], rows + rows[:1]):
                path.write_text("\n".join(invalid), encoding="utf8")
                self.assertIn("incomplete or duplicate trials", summarize(path).stderr)
            records = [json.loads(line) for line in rows]
            revoked = next(r for r in records if r["mode"] == "base" and r["case"] == "revoked")
            revoked["steps"]["resume"]["state"] = "received"
            path.write_text("\n".join(map(json.dumps, records)), encoding="utf8")
            result = summarize(path)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("ValueError: ('base', 'revoked')", result.stderr)


@unittest.skipUnless(sys.platform == "win32" and struct.calcsize("P") == 8,
                     "meter.py uses Windows x64 Job Objects")
class CurrentWorker(unittest.TestCase):
    def test_commit_then_crash_replays_without_a_second_receipt(self):
        # compare.trial checks the receipt ID, counts and capacity in a fresh DB.
        # Keep its fixture imports out of the discovery process. No graph deps.
        script = """
import compare, json
print(json.dumps(compare.trial("committed", None)))
"""
        result = subprocess.run([sys.executable, "-B", "-S", "-c", script], cwd=HERE,
                                capture_output=True, text=True, timeout=165)
        self.assertEqual(result.returncode, 0, result.stderr)
        steps = json.loads(result.stdout)
        self.assertEqual({name: step["state"] for name, step in steps.items()},
                         {"first": "exit71", "other": "received", "resume": "replay"})
        for step in steps.values():
            self.assertEqual(step["calls"], ["issue", "reserve", "recover", "prepare", "check", "receive"])
            for counter in ("wall_ms", "cpu_ms", "peak_commit_bytes"):
                self.assertGreater(step[counter], 0)


class PlainWorker(unittest.TestCase):
    def test_every_crash_leaves_one_receipt(self):
        # The same trials without the Windows counters. compare.trial holds the assertions for each case.
        script = """
import compare, json, subprocess, sys

def plain(request):
    done = subprocess.run([sys.executable, "-I", "-S", "-B", "worker.py"], input=json.dumps(request).encode(),
                          stdout=subprocess.PIPE, timeout=45)
    if done.returncode != (71 if request["crash"] else 0):
        raise RuntimeError((done.returncode, request["crash"]))
    return (json.loads(done.stdout) if done.stdout else None), {}

steps = compare.trial(sys.argv[1], None, plain)
print(json.dumps({name: step["state"] for name, step in steps.items()}))
"""
        jobs = {case: subprocess.Popen([sys.executable, "-B", "-S", "-c", script, case], cwd=HERE, text=True,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                for case in ("publish", "precommit", "committed", "revoked", "reassigned")}
        last = {"committed": {"resume": "replay"}, "revoked": {"resume": "held"},
                "reassigned": {"resume": "held", "successor": "received"}}
        for case, job in jobs.items():
            with self.subTest(case=case), job:
                out, err = job.communicate(timeout=165)
                self.assertEqual(job.returncode, 0, err)
                self.assertEqual(json.loads(out), {"first": "exit71", "other": "received"}
                                 | last.get(case, {"resume": "received"}))


if __name__ == "__main__":
    unittest.main()
