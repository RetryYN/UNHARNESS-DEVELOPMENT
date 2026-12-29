"""Optional, disposable SQLite trials. All identities, measurements and charges are fixtures."""
import json
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from time import monotonic_ns

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "experiments/pyramid"))
from observe import submit


def parallel(n, call):
    barrier = Barrier(n, timeout=10)

    def attempt(i):
        barrier.wait()
        return call(i)

    with ThreadPoolExecutor(n) as pool:
        return list(pool.map(attempt, range(n)))


def record(**properties):
    return Draft202012Validator({"type": "object", "properties": properties,
                                    "required": list(properties), "additionalProperties": False})


class Ledger(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "state.db"
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(self.db.close)
        self.db.execute("CREATE TABLE receipt(k TEXT UNIQUE, payload TEXT)")

    def test_contract_replay(self):
        # AT-09,20. Entitlements are simulated, re-read on every request. No network.
        self.db.executescript("""
            CREATE TABLE rights(contract, product, expires, PRIMARY KEY(contract, product));
            INSERT INTO rights VALUES ('A','MCP',20),('A','UNCODE',10),('B','MCP',30),('B','UNCODE',30);
            CREATE TABLE queue(job PRIMARY KEY);
        """)

        def send(contract="A", product="MCP", tick=1, data="x", lookup=None, project="P", actor="u"):
            key = json.dumps([actor, contract, project, "K"])
            with closing(sqlite3.connect(self.path)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                valid = db.execute("SELECT 1 FROM rights WHERE contract=? AND product=? AND expires>?",
                                   (contract, product, tick)).fetchone()
                if not valid:
                    return [403, None]
                if lookup is not None:
                    found = db.execute("SELECT 1 FROM receipt WHERE k=? AND rowid=?", (key, lookup)).fetchone()
                    return [200, lookup] if found else [404, None]
                status, job = submit(db, key, data, "reject")
                if status == 201:
                    db.execute("INSERT INTO queue VALUES (?)", (job,))
                return [status, job]

        self.assertCountEqual(parallel(2, lambda _: send()), [[201, 1], [200, 1]])
        self.db.execute("DELETE FROM queue")
        self.assertEqual(send(), [200, 1])
        self.assertEqual(send(data="y"), [409, None])
        self.assertEqual(send("B"), [201, 2])
        self.assertEqual(send(project="P2"), [201, 3])
        self.assertEqual(send(actor="v"), [201, 4])
        self.assertEqual(send("B", lookup=1), send("B", lookup=100))
        self.assertEqual(send("A", "UNCODE", 10), [403, None])
        self.assertEqual(send("A", tick=10, lookup=1), [200, 1])
        self.assertEqual(send("A", tick=20, lookup=1), [403, None])
        self.assertEqual(send("A", tick=20), [403, None])
        self.assertEqual(send("B", tick=20, lookup=2), [200, 2])
        # Negative control: pruning the highest receipt lets a different key reuse its rowid.
        self.db.execute("DELETE FROM receipt WHERE rowid=4")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "queue.job"):
            send(actor="w")
        self.db.execute("DELETE FROM queue")
        self.assertEqual(send(actor="w"), [201, 4])
        self.assertEqual(send(actor="v"), [201, 5])

    def test_sequence_and_retained_key(self):
        # AT-09. Compare a non-reused sequence with retention of the scoped key.
        self.db.execute("CREATE TABLE pinned(id INTEGER PRIMARY KEY AUTOINCREMENT,k UNIQUE,payload)")

        def register(key):
            return self.db.execute(
                "INSERT INTO pinned(k,payload) VALUES(?,'x') ON CONFLICT(k) DO NOTHING RETURNING id",
                (key,)).fetchone()

        self.assertEqual(register("A/P/K"), (1,))
        self.db.execute("DELETE FROM pinned")
        self.assertEqual(register("B/P/K"), (2,))  # no numeric collision
        self.assertEqual(register("A/P/K"), (3,))  # but accepts a delayed duplicate
        self.db.execute("UPDATE pinned SET payload=NULL WHERE id=3")
        self.assertIsNone(register("A/P/K"))
        self.assertEqual(self.db.execute("SELECT id,payload FROM pinned WHERE k='A/P/K'").fetchone(),
                         (3, None))  # no evidence of input equivalence: hold, do not run

    def test_declared_fields_and_meter(self):
        # AT-21,23. Simulated token deltas. No actual offers, models or customer data.
        survey = record(yen={"type": ["integer", "null"], "minimum": 0})
        answers = [{"yen": v} for v in (200, 0, None)]
        for answer in answers:
            survey.validate(answer)
        self.assertEqual(len({v["yen"] for v in answers}), 3)
        for field in ("code", "key", "message"):
            self.assertFalse(survey.is_valid(dict(answers[0], **{field: "fixture"})))
        self.assertFalse(survey.is_valid({}))
        self.db.execute("CREATE TABLE usage(id PRIMARY KEY, parent, origin, verdict, retry, amount)")
        rows = [("x", "p", "A", "accepted", 0, 7), ("y", "p", "B", "rejected", 1, 4),
                ("z", None, "A", "unknown", 0, 2), ("u", None, "B", "unknown", 0, None)]
        self.db.executemany("INSERT INTO usage VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
                            [*rows, rows[1]])
        self.assertEqual(self.db.execute("""
            SELECT parent, sum(amount), count(*) - count(amount)
            FROM usage GROUP BY parent ORDER BY parent""").fetchall(), [(None, 2, 1), ("p", 11, 0)])
        self.assertEqual(self.db.execute("SELECT sum(amount) FROM usage WHERE retry=1").fetchone(), (4,))
        # Passing parent total 11 as a new event overcounts despite UNIQUE.
        self.db.execute("INSERT INTO usage VALUES('total','p','summary','unknown',0,11)")
        self.assertEqual(self.db.execute("SELECT sum(amount) FROM usage").fetchone(), (24,))

    def test_local_measurements(self):
        # AT-21,23. Meter actual CLI input bytes and elapsed time, not model tokens or price.
        self.db.execute("CREATE TABLE runs(id PRIMARY KEY, origin, bytes, duration, cost)")
        inputs = []
        for job, name in enumerate(("resume", "capacity", "resume")):
            data = (ROOT / f"docs/design/examples/{name}.json").read_bytes()
            inputs.append(len(data))
            start = monotonic_ns()
            output = subprocess.check_output([sys.executable, "-B", str(ROOT / "tools/process_plan.py"),
                                              "-", "--json"], input=data, cwd=self.root, timeout=15)
            elapsed = monotonic_ns() - start
            self.assertEqual(json.loads(output)["mode"], "plan-only")
            for _ in range(2):  # duplicate report, distinct from the third run
                self.db.execute("INSERT INTO runs VALUES(?,?,?,?,NULL) ON CONFLICT(id) DO NOTHING",
                                (job, name, len(data), elapsed))
        stats = self.db.execute("SELECT count(*),sum(bytes),sum(cost),min(duration) FROM runs").fetchone()
        self.assertEqual(stats[:3], (3, sum(inputs), None))
        self.assertGreater(stats[3], 0)
        print(f"input bytes {inputs}, sum {stats[1]}, cost unobserved")

    def test_quota(self):
        # AT-27. Nine independent connections, one shared period. No live provider.
        self.db.execute("CREATE TABLE hold(job PRIMARY KEY, amount)")

        def reserve(job, protected):
            with closing(sqlite3.connect(self.path)) as db, db:
                return db.execute("""
                    INSERT INTO hold SELECT ?,3 WHERE
                    3 + (SELECT coalesce(sum(amount),0) FROM hold) <= 35-7-?
                    ON CONFLICT(job) DO NOTHING""", (job, protected)).rowcount

        self.assertEqual([reserve(0, 10), reserve(0, 10), reserve(1, 10)], [1, 0, 1])
        self.db.execute("DELETE FROM hold")
        self.assertEqual(sum(parallel(9, lambda i: reserve(i, 10))), 6)
        self.assertEqual(sum(reserve(i, 10) for i in range(9)), 0)
        self.assertEqual(self.db.execute("SELECT sum(amount) FROM hold").fetchone(), (18,))
        self.db.execute("DELETE FROM hold")
        self.assertEqual(sum(parallel(9, lambda i: reserve(i, 0))), 9)

    def test_backup_and_late_commands(self):
        # AT-35. Compare using only the local copy vs checking an external generation.
        self.db.executescript("""
            CREATE TABLE manager(epoch INTEGER);
            INSERT INTO manager VALUES(1);
            CREATE TABLE reports(id PRIMARY KEY, state);
            INSERT INTO reports VALUES(1,'done'), (2,'waiting'), (3,'unsent');
        """)

        def authorize(db, token, external):
            return db.execute("SELECT 1 FROM manager WHERE epoch=? AND epoch=?", (token, external)).fetchone()

        with closing(sqlite3.connect(self.root / "standby.db", isolation_level=None)) as standby:
            self.db.backup(standby)
            standby.execute("UPDATE manager SET epoch=2")
            self.assertIsNotNone(authorize(self.db, 1, 1))  # stale copy still trusts itself
            self.assertIsNone(authorize(self.db, 1, 2))
            self.assertIsNone(authorize(standby, 1, 2))
            self.assertIsNotNone(authorize(standby, 2, 2))
            standby.execute("INSERT INTO reports VALUES(4,'done')")
            standby.backup(self.db)
            self.db.execute("UPDATE manager SET epoch=3")
            self.assertIsNone(authorize(standby, 2, 3))
            self.assertIsNotNone(authorize(self.db, 3, 3))
        self.assertEqual(self.db.execute("SELECT * FROM reports ORDER BY id").fetchall(),
                         [(1, "done"), (2, "waiting"), (3, "unsent"), (4, "done")])

    def test_abrupt_stop(self):
        # AT-36. Exit after acceptance in a separate file, before local commit.
        with closing(sqlite3.connect(self.root / "restore.db")) as backup:
            self.db.backup(backup)
            worker = """
import os, sqlite3
local = sqlite3.connect("state.db")
local.execute("INSERT INTO receipt VALUES('r','unresolved')")
local.commit()
local.execute("UPDATE receipt SET payload='done'")
external = sqlite3.connect("remote.db", isolation_level=None)
external.execute("CREATE TABLE outcome AS SELECT 'r' AS id")
os._exit(7)
"""
            result = subprocess.run([sys.executable, "-I", "-B", "-c", worker], check=False, cwd=self.root, timeout=10)
            self.assertEqual(result.returncode, 7)
            self.assertEqual(backup.execute("SELECT * FROM receipt").fetchall(), [])
        self.assertEqual(self.db.execute("SELECT * FROM receipt").fetchall(), [("r", "unresolved")])
        with closing(sqlite3.connect(self.root / "remote.db")) as remote:
            self.assertEqual(remote.execute("SELECT * FROM outcome").fetchall(), [("r",)])
        self.db.execute("CREATE TABLE assignments(job)")
        self.db.execute("INSERT INTO assignments SELECT k FROM receipt WHERE ?=1 AND payload='unresolved'",
                        (None,))  # old controller revocation not confirmed
        self.assertEqual(self.db.execute("SELECT * FROM assignments").fetchall(), [])

    @unittest.skipUnless(sys.platform == "linux", "requires the Linux child_trial probe")
    def test_start_reconcile_and_bill(self):
        # AT-10,32,33,37. Distinct control, worker and mock provider files.
        self.db.executescript("""
            CREATE TABLE slots(resource PRIMARY KEY, job, epoch);
            INSERT INTO slots VALUES('CPU','other',1);
            CREATE TABLE steps(job, stage, PRIMARY KEY(job,stage));
            CREATE TABLE agreement(job PRIMARY KEY, target, scope, cap);
            INSERT INTO agreement VALUES(1,'fixture','plan',4);
        """)
        with self.assertRaises(sqlite3.IntegrityError), self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.executemany("INSERT INTO slots VALUES(?,1,2)", [("AI",), ("CPU",)])
        self.assertEqual(self.db.execute("SELECT * FROM slots").fetchall(), [("CPU", "other", 1)])
        self.db.execute("DELETE FROM slots")
        self.db.executemany("INSERT INTO slots VALUES(?,1,2)", [("CPU",), ("AI",), ("cost",)])

        def claim(job=1, epoch=2, target="fixture", scope="plan", estimate=3):
            with closing(sqlite3.connect(self.path)) as db, db:
                return db.execute("""
                    INSERT INTO steps SELECT job,'start' FROM agreement
                    WHERE job=:job AND target=:target AND scope=:scope AND :estimate BETWEEN 0 AND cap
                    AND (SELECT count(*) FROM slots WHERE job=:job AND epoch=:epoch
                         AND resource IN ('CPU','AI','cost'))=3
                    ON CONFLICT DO NOTHING""", {"job": job, "epoch": epoch, "target": target, "scope": scope,
                                                   "estimate": estimate}).rowcount

        for change in ({"job": 2}, {"epoch": 1}, {"estimate": None}, {"estimate": 5},
                       {"scope": "plan+source"}, {"target": "another"}):
            self.assertEqual(claim(**change), 0)
        self.db.execute("DELETE FROM slots WHERE resource='AI'")
        self.assertEqual(claim(), 0)
        self.db.execute("INSERT INTO slots VALUES('AI',1,2)")
        self.assertEqual(sum(parallel(9, lambda _: claim())), 1)
        # Simulate losing the start response. Worker records survive independently.
        probe = ROOT / "modules/design_cycle/child_trial.py"
        worker = """
import sqlite3, subprocess, sys
db = sqlite3.connect("terminal.db", isolation_level=None)
db.execute("CREATE TABLE starts(job, result)")
db.execute("INSERT INTO starts VALUES(1,NULL)")
data = subprocess.check_output([sys.executable, "-I", "-B", sys.argv[1]], timeout=30)
db.execute("UPDATE starts SET result=? WHERE job=1", (data,))
"""
        subprocess.run([sys.executable, "-I", "-B", "-c", worker, str(probe)], cwd=self.root,
                       check=True, stdout=subprocess.DEVNULL, timeout=35)
        self.assertEqual(claim(), 0)
        with closing(sqlite3.connect(self.root / "terminal.db")) as worker_db:
            (job, data), = worker_db.execute("SELECT job, result FROM starts").fetchall()
            facts = json.loads(data)
        self.assertEqual(job, 1)
        # Replay observations after the process exits. No live task is reassigned.
        for key in ("allowed_after_request", "allowed_while_child_alive",
                    "allowed_after_both_exited", "allowed_after_both_exited"):
            with closing(sqlite3.connect(self.path)) as db, db:
                done = db.execute("INSERT INTO steps SELECT ?, 'done' WHERE ?=1 ON CONFLICT DO NOTHING",
                                  (job, facts[key])).rowcount
                if done:
                    self.assertEqual(db.execute("DELETE FROM slots WHERE job=?", (job,)).rowcount, 3)
                    db.execute("INSERT INTO steps VALUES(?,'release')", (job,))
                self.assertEqual(db.execute("SELECT count(*) FROM slots").fetchone(),
                                 (0 if key == "allowed_after_both_exited" else 3,))
        # A non-idempotent mock: a second write would be visible. Lose the first response.
        provider = self.root / "provider.db"
        with closing(sqlite3.connect(provider, isolation_level=None)) as remote:
            remote.execute("CREATE TABLE charges(job, actual)")
            remote.execute("INSERT INTO charges VALUES(?,3)", (job,))
        with closing(sqlite3.connect(provider)) as remote:
            charge, = remote.execute("SELECT job,actual FROM charges").fetchall()
        for actual in (5, charge[1], charge[1]):
            with closing(sqlite3.connect(self.path)) as db, db:
                count = db.execute("""
                    INSERT INTO steps SELECT job,'settled' FROM agreement
                    WHERE job=? AND ? BETWEEN 0 AND cap
                    AND EXISTS (SELECT 1 FROM steps WHERE job=agreement.job AND stage='done')
                    ON CONFLICT DO NOTHING""", (charge[0], actual)).rowcount
                if actual == 5:
                    self.assertEqual(count, 0)
        self.assertCountEqual(self.db.execute("SELECT * FROM steps").fetchall(),
                              [(1, s) for s in ("start", "done", "release", "settled")])

    def test_scratch_reuse(self):
        # AT-38. Directory lifecycle only. Both workloads share a test UID.
        evidence = record(job={"const": 1}, erased={"const": True})
        with TemporaryDirectory(dir=self.root) as one:
            path = Path(one)
            for item in ("work", "credential", "cache"):
                (path / item).write_text("fake-A")
            with TemporaryDirectory(dir=self.root) as two:
                (Path(two) / "work").write_text("fake-B")
                self.assertEqual((path / "work").read_text(), "fake-A")
                # A distinct directory and a valid document do not prove isolation or erasure.
                self.assertTrue(evidence.is_valid({"job": 1, "erased": True}))
                self.assertTrue((Path(two).parent / path.name / "cache").exists())

        def available(receipt):
            return evidence.is_valid(receipt) and not path.exists()

        self.assertFalse(available({}))
        self.assertFalse(available({"job": 2, "erased": True}))
        self.assertTrue(available({"job": 1, "erased": True}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
