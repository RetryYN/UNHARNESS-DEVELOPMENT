from dataclasses import replace
from itertools import combinations
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from drill import Drill, Health, fixtures, transaction


class Rollback(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.trials = fixtures()

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def exercise(self, faults):
        path = self.root / ("-".join(faults) or "normal")
        path.mkdir()
        host = Drill(path, self.trials)
        baseline = host.layout
        host.prefetch()
        self.assertNotEqual(host.layout, baseline)
        # A is removed permanently. Recovery must review B on its new base.
        health = Health(parent="drop" not in faults, quota=int("limit" not in faults),
                        authorized="revoked" not in faults, slots=0 if "load" in faults else 4)
        holds = host.cycle(health)
        self.assertEqual({h.reason for h in holds}, set(faults))
        self.assertTrue(all(h.owner and h.resume and h.task == "B" for h in holds))
        expected = ["C"] if faults else ["B", "C"]
        before = host.records()
        self.assertEqual([row[0] for row in before], expected)
        self.assertTrue(all(row[-1] is not None for row in before))
        # Discard the speculative plan, reopen both ledgers and compare persisted facts.
        host = Drill(path, self.trials)
        self.assertEqual(host.layout, self.trials["ahead"]["layout"])
        host.rollback(health)
        host = Drill(path, self.trials)
        self.assertEqual(host.layout, baseline)
        self.assertEqual(host.records(), before)
        if "drop" in faults:
            self.assertNotEqual(host.target["B"]["base"], self.trials["ahead"]["base"])
            self.assertFalse(host.accepts(self.trials["ahead"]))
        self.assertTrue(host.accepts(host.target["B"]))
        # Repair external conditions individually. A plan switch alone cannot regrant authority.
        for reason, repair in [("load", dict(slots=3)), ("limit", dict(quota=1)),
                               ("revoked", dict(authorized=True))]:
            if reason not in faults:
                continue
            pending = host.cycle(health)
            outstanding = {key for key, blocked in (("limit", not health.quota),
                                                     ("revoked", not health.authorized),
                                                     ("load", not health.slots)) if blocked}
            self.assertEqual({h.reason for h in pending}, outstanding)
            self.assertEqual(host.records(), before)
            health = replace(health, **repair)
        self.assertEqual(host.cycle(health), [])
        final = host.records()
        self.assertEqual([r[0] for r in final], ["B", "C"])
        self.assertEqual(final[-1], before[-1])
        self.assertEqual(final[0][1], self.trials["rebased" if "drop" in faults else
                                                  "fixed" if faults else "ahead"]["revision"])
        self.assertEqual(host.cycle(health), [])
        self.assertEqual(host.records(), final)
        with transaction(host.db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM merges").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT count(*) FROM facts WHERE kind='received'").fetchone()[0], 2)

    def test_normal(self):
        self.exercise(())

    def test_prefetch_needs_spare_lane(self):
        host = Drill(self.root, self.trials)
        host.prefetch()
        for slots in (1, 2, 3):
            self.assertEqual([h.reason for h in host.cycle(Health(slots=slots))], ["load"])
            self.assertEqual([r[0] for r in host.records()], ["C"])
        host.rollback(Health())
        self.assertEqual([h.reason for h in host.cycle(Health(slots=2))], ["load"])
        self.assertEqual(host.cycle(Health(slots=3)), [])

    def test_dropped_parent_cannot_return(self):
        stale = Drill(self.root, self.trials)
        host = Drill(self.root, self.trials)
        host.prefetch()
        for health in (Health(parent=False), Health()):
            self.assertEqual([h.reason for h in host.cycle(health)], ["drop"])
        stale.rollback(Health())
        host.prefetch()
        stale.rollback(Health())
        self.assertEqual(host.cycle(Health()), [])
        self.assertEqual(host.records()[0][1], self.trials["rebased"]["revision"])

    def test_issued_before_switch(self):
        import json
        import subprocess
        for parent in (True, False):
            path = self.root / str(parent)
            path.mkdir()
            host = Drill(path, self.trials)
            host.prefetch()
            cmd = ["node", str(Path(__file__).with_name("review.ts")), str(host.issuer)]
            def issue():
                return subprocess.check_output(cmd, text=True, input=json.dumps(host.target["B"])).strip()
            previous = issue()
            self.assertEqual(issue(), previous)
            host.rollback(Health(parent=parent))
            self.assertEqual(host.cycle(Health(parent=parent)), [])
            self.assertNotEqual(host.records()[0][3], previous)
            self.assertEqual(issue(), host.records()[0][3])

    def test_bad_trial_is_local(self):
        for i, change in enumerate((dict(verdict="fail"), dict(reviewer=None), dict(checks=None))):
            path = self.root / str(i)
            path.mkdir()
            bad = dict(self.trials["fixed"], **change)
            host = Drill(path, dict(self.trials, fixed=bad))
            self.assertEqual([(h.task, h.reason) for h in host.cycle(Health())], [("B", "trial")])
            self.assertEqual([r[0] for r in host.records()], ["C"])
            self.assertEqual(Drill(path, self.trials).cycle(Health()), [])

    def test_ineligible_reviewer_only_blocks_the_affected_path(self):
        fixed = self.trials["fixed"]
        bad = dict(fixed, reviewer=fixed["writers"][0])
        host = Drill(self.root, dict(self.trials, fixed=bad))
        holds = host.cycle(Health())
        self.assertEqual([(h.task, h.reason) for h in holds], [("B", "review")])
        self.assertEqual([r[0] for r in host.records()], ["C"])
        host = Drill(self.root, self.trials)
        self.assertEqual(host.cycle(Health()), [])
        self.assertEqual([r[0] for r in host.records()], ["B", "C"])

    def test_fault_matrix(self):
        for size in range(1, 5):
            for faults in combinations(("drop", "limit", "revoked", "load"), size):
                with self.subTest(faults=faults):
                    self.exercise(faults)

    def test_lost_merge_response_then_revocation(self):
        host = Drill(self.root, self.trials)
        host.cycle(Health(), lose_reply="B")
        before = host.records()
        self.assertIsNone(before[0][-1])
        host = Drill(self.root, self.trials)
        host.cycle(Health(authorized=False))
        with transaction(host.db) as db:
            self.assertEqual([r[0] for r in db.execute(
                "SELECT kind FROM facts WHERE operation='B' ORDER BY id")],
                ["started", "revoked", "received"])
        after = host.records()
        self.assertEqual(after[0][:-1], before[0][:-1])
        self.assertIsNotNone(after[0][-1])
        self.assertEqual(after[1], before[1])


if __name__ == "__main__":
    unittest.main()
