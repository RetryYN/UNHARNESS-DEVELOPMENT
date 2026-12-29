"""AT-31/32/33. Synthetic host reports, no GPU, WSL, privileges or external calls.

The four request names and original one-slot control come from slot_trial.
Here pc-1 and pc-2 are separate execution environments on the same laptop.
The host's association of those environments with a physical GPU is a fixture,
not a device discovery implementation. Each task consumes one full slot.
"""
from contextlib import closing
from itertools import permutations
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "modules/design_cycle"))
import slot_trial

JOBS = tuple(slot_trial.REQUESTS)


def claim(db, job, expected_generation=7):
    _, endpoint = slot_trial.REQUESTS[job]
    # Re-read the trusted binding and the current host observation in one write.
    # Generation invalidates a stale view. It must not create a new physical slot.
    return db.execute("""
        INSERT INTO claims(host, resource, job, generation)
        SELECT b.host, b.resource, ?, b.generation
        FROM bindings b JOIN inventory i USING(host, resource, generation)
        WHERE b.endpoint=? AND b.generation=? AND i.ready=1
        ON CONFLICT DO NOTHING
    """, (job, endpoint, expected_generation)).rowcount


class DeviceIdentity(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.executescript("""
            CREATE TABLE inventory(host, resource, generation, ready, PRIMARY KEY(host, resource));
            CREATE TABLE bindings(endpoint PRIMARY KEY, host, resource, generation);
            CREATE TABLE claims(host, resource, job UNIQUE, generation, PRIMARY KEY(host, resource));
            INSERT INTO inventory VALUES ('laptop','gpu-A',7,1), ('linux','cpu-slot',7,1);
            INSERT INTO bindings VALUES ('pc-1','laptop','gpu-A',7),
                                        ('pc-2','laptop','gpu-A',7),
                                        ('pc-3','linux','cpu-slot',7);
        """)

    def test_existing_control_under_two_aliases(self):
        # Original conditional write correctly excludes the second pc-1 job.
        # Now compare those durable claims against the host's physical inventory.
        with TemporaryDirectory() as tmp:
            for first, second in (("cli", "mcp"), ("mcp", "cli")):
                path = Path(tmp) / (first + ".db")
                result = slot_trial.replay(path, (first, second, "same_contract", "other_contract"), True)
                self.assertEqual(result["waiting"], [second])
                with closing(sqlite3.connect(path)) as observed:
                    held = observed.execute("SELECT pc FROM reservations ORDER BY pc").fetchall()
                self.assertEqual(held, [("pc-1",), ("pc-2",), ("pc-3",)])
                # The first two endpoints use the same full GPU in this fixture.
                self.assertEqual(sum(pc in {"pc-1", "pc-2"} for pc, in held), 2)

    def test_same_physical_slot_in_every_order(self):
        for order in permutations(JOBS):
            self.db.execute("DELETE FROM claims")
            for job in order:
                claim(self.db, job)
            expected_gpu = next(j for j in order if j != "other_contract")
            self.assertCountEqual(self.db.execute("SELECT resource, job FROM claims"),
                                  [("gpu-A", expected_gpu), ("cpu-slot", "other_contract")])

    def test_real_second_device_is_not_folded_into_first(self):
        self.db.execute("INSERT INTO inventory VALUES ('laptop','gpu-B',7,1)")
        self.db.execute("UPDATE bindings SET resource='gpu-B' WHERE endpoint='pc-2'")
        self.assertEqual([claim(self.db, j) for j in ("cli", "same_contract", "other_contract")],
                         [1, 1, 1])

    def test_missing_identity_unknown_readiness_and_stale_views_are_local(self):
        self.db.execute("DELETE FROM bindings WHERE endpoint='pc-2'")
        self.assertEqual(claim(self.db, "same_contract"), 0)
        self.db.execute("UPDATE inventory SET ready=NULL WHERE host='laptop'")
        self.assertEqual(claim(self.db, "cli"), 0)
        self.db.execute("UPDATE inventory SET ready=1, generation=8 WHERE host='laptop'")
        self.assertEqual(claim(self.db, "mcp"), 0)
        self.assertEqual(claim(self.db, "other_contract"), 1)

    def test_reconfiguration_does_not_erase_a_live_job(self):
        self.assertEqual(claim(self.db, "cli"), 1)
        self.db.execute("UPDATE inventory SET generation=8 WHERE host='laptop'")
        self.db.execute("UPDATE bindings SET generation=8 WHERE host='laptop'")
        self.assertEqual(claim(self.db, "same_contract", 7), 0)
        self.assertEqual(claim(self.db, "same_contract", 8), 0)
        # Simulate confirmed exit of the original worker and its children.
        release = "DELETE FROM claims WHERE job='cli' AND generation=7"
        self.assertEqual(self.db.execute(release).rowcount, 1)
        self.db.execute("UPDATE inventory SET ready=0 WHERE host='laptop'")
        self.assertEqual(claim(self.db, "same_contract", 8), 0)
        self.db.execute("UPDATE inventory SET ready=1 WHERE host='laptop'")
        self.assertEqual(claim(self.db, "same_contract", 8), 1)
        self.assertEqual(self.db.execute(release).rowcount, 0)
        self.assertEqual(self.db.execute("SELECT job FROM claims").fetchall(), [("same_contract",)])


if __name__ == "__main__":
    unittest.main()
