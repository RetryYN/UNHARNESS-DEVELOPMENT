"""Route actual Git observations and normalized receipts. No accounts or editor settings."""
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import subprocess
import sys
import unittest

import development as dev
import test_work_scope


def case(key, root, head, profile="Micro"):
    task = dict(id=key, title=key, state="open", priority=0, registered="2026-12-28T00:00:00Z",
                owners=["ag"], sources={"issue-1": "v1"})
    order = dict(config=dict(project=key, reason="local change", profile=profile, risks=[]),
                 base=head, head=head, paths=["area/"], root=str(root), reference="issue-1",
                 target="feedback", run=key+"-run")
    current = dev.identity(task, order)
    snap = dict(plan=current["plan"], run=current["run"], as_of=30, target="feedback",
                attempts=[], covered=current["steps"])
    live = dict(snapshot=snap, enabled=True, expires=500, grants={
        step: dict(operation=key+"-"+step, workers=["ag"], question="q1") for step in current["steps"]})
    return task, order, live


def batch(key, root, head, profile="Micro"):
    task, order, live = case(key, root, head, profile)
    return dict(board=dict(workers=["ag"], tasks=[task], observed={"issue-1": dict(version="v1", reviewed=True)}),
                orders={key: order}, live={key: live}, free=["ag"], proposals={})


def receipts(data, *steps, key="A"):
    snap = data["live"][key]["snapshot"]
    for step in steps:
        start = len(snap["attempts"]) * 3
        snap["attempts"].append(dict(plan=snap["plan"], run=snap["run"], id=str(start), step=step,
                                     start=start, delivered=start+1, received=start+2,
                                     delivered_version="v1", received_version="v1"))
        snap["as_of"] = max(snap["as_of"], start+2)


class Cycle(unittest.TestCase):
    def setUp(self):
        repo = test_work_scope.Scope()
        self.addCleanup(repo.doCleanups)
        repo.setUp()
        self.root, self.head = repo.root, repo.base
        self.data = batch("A", self.root, self.head)
        self.live = self.data["live"]["A"]

    def poll(self):
        return dev.choose(self.data, 100)

    def test_parallel_late_receipt_reopens_after_correction(self):
        receipts(self.data, "scope", "spec", "red", "build", "test", "observe")
        rows = self.live["snapshot"]["attempts"]
        rows[-2]["cause"] = "実装差"
        rows[-1].update(start=12, delivered=15, received=16)
        receipts(self.data, "build", "test")
        self.assertEqual(self.poll()["assigned"]["ag"]["step"], "observe")
        rows[-3].pop("received")
        self.assertFalse(self.poll()["assigned"])

    def test_same_second_import_cannot_reuse_returned_input(self):
        receipts(self.data, "scope", "spec")
        rows = self.live["snapshot"]["attempts"]
        for row in rows:
            row.update(start=0, delivered=0, received=0)
        rows[-1]["cause"] = "目的と期待が不一致"
        self.assertEqual(self.poll()["assigned"]["ag"]["step"], "scope")

    def test_unauthorized_jump_and_tampered_instruction(self):
        self.data["proposals"] = {"ag": "A-release"}
        result = self.poll()
        self.assertEqual(result["assigned"]["ag"]["operation"], "A-scope")
        self.assertIn("ag", result["corrected"])
        self.data["orders"]["A"]["paths"].append("outside/")
        self.assertFalse(self.poll()["assigned"])

    def test_real_scope_drift_is_non_destructive_and_sibling_continues(self):
        (self.root / "outside").write_bytes(b"keep")
        other = test_work_scope.Scope()
        self.addCleanup(other.doCleanups)
        other.setUp()
        task, order, live = case("B", other.root, other.base)
        task["priority"] = 1
        self.data["board"]["tasks"].append(task)
        self.data["orders"]["B"], self.data["live"]["B"] = order, live
        self.assertEqual(self.poll()["assigned"]["ag"]["operation"], "B-scope")
        self.assertEqual((self.root / "outside").read_bytes(), b"keep")
        (self.root / "outside").unlink()
        self.assertEqual(self.poll()["assigned"]["ag"]["operation"], "A-scope")

    def test_real_return_reopens_build_and_preserves_unrelated_input(self):
        receipts(self.data, "scope", "spec", "red", "build", "test", "observe", "judge")
        self.live["snapshot"]["attempts"][-1]["cause"] = "実装差"
        self.assertEqual(self.poll()["assigned"]["ag"]["step"], "build")
        receipts(self.data, "build")
        self.assertEqual(self.poll()["assigned"]["ag"]["step"], "test")
        receipts(self.data, "test", "observe")
        self.assertEqual(self.poll()["assigned"]["ag"]["step"], "judge")
        receipts(self.data, "judge")
        self.assertEqual(self.poll()["assigned"]["ag"]["step"], "feedback")

    def test_full_catalog_parallel_and_no_automatic_release(self):
        self.data = batch("A", self.root, self.head, "Full")
        snap = self.data["live"]["A"]["snapshot"]
        self.assertEqual(len(snap["covered"]), 18)
        receipts(self.data, *snap["covered"][:9])
        snap["holds"] = {"test": "unavailable"}
        self.assertIn(self.poll()["assigned"]["ag"]["step"], ("integrate", "observe", "recovery"))
        snap.pop("holds")
        receipts(self.data, "test", "integrate", "observe", "audit", "recovery", "judge")
        self.assertNotIn("release", [a["step"] for a in self.poll()["assigned"].values()])

    def test_stale_revoked_or_incomplete_never_authorizes(self):
        for key, bad in [("enabled", False), ("expires", 99), ("enabled", 1)]:
            with self.subTest(key=key):
                original = self.live[key]
                self.live[key] = bad
                self.assertFalse(self.poll()["assigned"])
                self.live[key] = original
        receipts(self.data, "scope")
        snap = self.live["snapshot"]
        snap["attempts"][0].pop("received_version")
        self.assertFalse(self.poll()["assigned"])
        snap["attempts"][0]["received_version"] = "v1"
        self.assertEqual(self.poll()["assigned"]["ag"]["step"], "spec")
        self.data["board"]["observed"]["issue-1"]["version"] = "v2"
        self.assertFalse(self.poll()["assigned"])

    def test_held_and_unknown_do_not_invent_work(self):
        snap = self.live["snapshot"]
        for changes in ({"target": "scope"}, {"plan": "old"}, {"covered": []},
                        {"holds": {"scope": "human stop"}}):
            with self.subTest(changes=changes):
                self.live["snapshot"] = dict(snap, **changes)
                self.assertFalse(self.poll()["assigned"])


    def test_cli_stream_reports_assignment_without_changing_host_input(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "host.json"
            self.live["expires"] = 10**15
            raw = json.dumps(self.data).encode()
            path.write_bytes(raw)
            before = subprocess.check_output([sys.executable, "-B", dev.__file__, path, "--identity"])
            self.assertEqual(json.loads(before)["A"]["run"], self.live["snapshot"]["run"])
            result = subprocess.check_output([sys.executable, "-B", dev.__file__, path])
            self.assertEqual(json.loads(result)["mode"], "preview")
            self.assertEqual(json.loads(result)["assigned"]["ag"]["operation"], "A-scope")
            self.assertEqual(raw, path.read_bytes())
