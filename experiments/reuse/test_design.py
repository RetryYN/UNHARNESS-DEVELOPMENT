"""Optional integration experiments. Assertions about gaps are not product acceptance."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "modules/design_cycle"), str(ROOT / "tools")]

import adoption
import cycle
import derived_tests
import engine
import flow
import slot_trial
from process_plan import compile_plan


class ReuseDesign(unittest.TestCase):
    def setUp(self):
        self.pack = engine.load_cartridge("unharness")

    def test_optional_forecast_keeps_the_same_reassignment_contract(self):
        # F-017 / AT-22. Exercise the planning interface only. No assignment or prediction.
        trials = []
        for name, forecast in (("resume", False), ("capacity", True)):
            plan = compile_plan(engine.read(ROOT / "docs/design/examples" / (name + ".json")))
            self.assertEqual("simulate" in plan["steps"], forecast)
            trial, refs = cycle.with_requirements(self.pack, plan)
            self.assertEqual("F-032/AT-41" in refs, forecast)
            self.assertTrue({"F-025/AT-32", "F-026/AT-33"} <= set(refs))
            self.assertTrue(any(c["label"].startswith("F-026/AT-33 ") for c in trial["cases"]))
            trials.append(derived_tests.specifications(trial))
        self.assertEqual(trials[0], trials[1])

    def test_bottleneck_moves_to_receiver(self):
        # AT-43. Replay from empty buffers, without carrying observations between candidates.
        def observe(link, receiver):
            return flow.simulate({"sink": "D", "buffer": 2, "seconds": 6, "service": receiver,
                                  "links": [{"id": "SD", "a": "S", "b": "D", "capacity": link}],
                                  "sources": {"S": [2, 2, 2, 2, 0, 0]}}, {})

        baseline, upstream, downstream, both = [observe(*pair) for pair in [(1, 1), (2, 1), (1, 2), (2, 2)]]
        self.assertEqual([c["dropped"] for c in (baseline, upstream, downstream, both)], [2, 2, 2, 0])
        for metric in ("peak", "dropped"):
            self.assertEqual([baseline["queues"][k][metric] for k in "SD"], [2, 0])
            self.assertEqual([upstream["queues"][k][metric] for k in "SD"], [0, 2])
        self.assertEqual(observe(1, 1), baseline)

    @unittest.skipUnless(sys.platform == "linux", "Linux child process observation required")
    def test_frozen_cases_and_os_probes_reject_partial_exit_rules(self):
        # F-034/035: replay both proposals against the unmodified specification.
        from probes import probe

        plan = engine.planning(self.pack)
        self.assertIn("integrate", plan["steps"])
        trial, _ = cycle.with_requirements(self.pack, plan)
        frozen = derived_tests.specifications(trial)
        self.assertEqual((frozen["matrix"], frozen["supplemental"]), (256, 8))
        baseline = adoption.replay(trial, frozen, {})
        self.assertFalse(adoption.failures(baseline))
        observed = probe(trial)
        self.assertEqual(observed["status"], "matched", observed)
        self.assertEqual(observed["observed"]["observed_allow"], [0, 0, 1])
        self.assertEqual(observed["observed"]["slot_owners"], [["cli"], ["mcp"]])
        for key, unsafe in (("parent", 3), ("child", 7)):
            with self.subTest(only=key):
                delta = {"rules": {"exit": {"keys": [key], "minimum": 1}}}
                row = adoption.replay(trial, frozen, delta)
                adoption.contrast(baseline, row, frozen)
                self.assertEqual(len(row["errorsByType"]["unsafe"]), unsafe)
                self.assertEqual(row["state"], "revise")
                self.assertIn("design", {item["step"] for item in row["feedback"]})
                result = probe(adoption.changed(trial, row["delta"]))
                self.assertEqual(result["status"], "mismatch", result)
                actual = result["observed"]
                if key == "parent":
                    self.assertTrue(actual["engine_allow"][1])
                    self.assertFalse(actual["observed_allow"][1])
                else:
                    self.assertTrue(actual["child_exited_before_parent"])
                    self.assertTrue(actual["allow_without_parent_exit"])

    def test_gap_sqlite_withdrawal_and_fresh_trial(self):
        # AT-32/33. SQLite stores the job and PC. Revision and exit facts are test inputs.
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "slots.db"
            order = ("cli", "mcp", "same_contract", "other_contract")
            allocation = slot_trial.replay(path, order, guarded=True)
            owner, = allocation["last_slot"]
            self.assertEqual(allocation["waiting"], ["mcp"])
            revision = self.pack["revision"]
            exits = [f for f in engine.facts(self.pack, owner, revision) if f["kind"] == "exit"]

            def read_snapshot():
                with closing(sqlite3.connect(path)) as db:
                    jobs = db.execute("SELECT job FROM reservations WHERE pc='pc-1'")
                    return exits + [dict(target=job, revision=revision, kind="slot", key="reserved")
                                    for job, in jobs]

            snapshot = read_snapshot()
            current = engine.Trial(self.pack, owner, revision)
            args = self.pack, owner, revision, snapshot
            self.assertEqual(engine.decide(self.pack, "mcp", revision, snapshot)["status"], "hold")
            self.assertEqual(current.attempt(*args), "recorded")
            self.assertEqual(current.attempt(*args), "replay")
            # A new instance has no durable receipt for the same job.
            self.assertEqual(engine.Trial(self.pack, owner, revision).attempt(*args), "recorded")

            with closing(sqlite3.connect(path, isolation_level=None)) as db:
                removed = db.execute("DELETE FROM reservations WHERE job=?", (owner,))
                self.assertEqual(removed.rowcount, 1)
            # decide() consumes its supplied snapshot. It cannot see the DB change itself.
            fresh = read_snapshot()
            self.assertEqual(fresh, exits)
            self.assertEqual(engine.decide(*args)["status"], "ready")
            self.assertEqual(engine.decide(self.pack, owner, revision, fresh)["status"], "hold")


if __name__ == "__main__":
    unittest.main(verbosity=2)
