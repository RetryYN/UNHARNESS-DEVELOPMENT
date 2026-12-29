"""Optional scheduling and failure replay. No real dispatch or production admission."""
import itertools
import json
import re
import sqlite3
import statistics
import sys
import unittest
from collections import Counter
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "modules/design_cycle"))

import engine

sys.path.insert(0, str(ROOT / "experiments/pyramid"))
from observe import submit

# Previous parent and child have exited. The selected worker has not yet started.
# A and B deliver the same command. R loses volatile state before any reply.
# X is one authoritative change after the candidate snapshot was taken.
CHANGES = {
    "no_change": "SELECT 1",
    "controller": "UPDATE live SET control=control+1",
    "new_assignment": "UPDATE live SET assignment=assignment+1",
    "other_worker": "UPDATE live SET worker='other'",
    "slot_reacquired": "UPDATE live SET reservation='new'",
    "revocation": "UPDATE live SET permitted=0",
    "new_target": "UPDATE live SET revision='changed'",
}


def run_orders():
    pack = engine.load_cartridge("unharness")
    snapshot = engine.facts(pack, "job", 1)
    summary = {}
    for mode in ("snapshot", "persistent", "recheck"):
        totals = Counter()
        with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
            # A single recipient models the local point of acceptance. Authority
            # update and receipt are linearizable here, not on multiple hosts.
            db.executescript("""
                CREATE TABLE live(control, assignment, worker, reservation, permitted, revision);
                CREATE TABLE receipt(operation PRIMARY KEY);
                CREATE TABLE effects(operation);
                CREATE TRIGGER launch AFTER INSERT ON receipt
                BEGIN INSERT INTO effects VALUES(new.operation); END;
            """)
            for (change, update), order in itertools.product(CHANGES.items(), itertools.permutations("ABRX")):
                db.executescript("""
                    DELETE FROM receipt;
                    DELETE FROM effects;
                    DELETE FROM live;
                    INSERT INTO live VALUES(1,2,'pc','next',1,'fixed');
                """)
                trial = engine.Trial(pack, "job", 1)
                for event in order:
                    if event == "X":
                        db.execute(update)
                    elif event == "R":
                        trial = engine.Trial(pack, "job", 1)
                    elif trial.attempt(pack, "job", 1, snapshot) == "recorded":
                        # Simulate the receiver losing its reply, not rolling back its effect.
                        if mode == "snapshot":
                            db.execute("INSERT INTO effects VALUES('op')")
                        else:
                            where = "" if mode == "persistent" else """
                                WHERE control=1 AND assignment=2 AND worker='pc'
                                AND reservation='next' AND permitted=1 AND revision='fixed'"""
                            db.execute("INSERT OR IGNORE INTO receipt SELECT 'op' FROM live " + where)
                # Independent expected result from the event sequence. Invalidation
                # after the first acceptance cannot retrospectively undo it.
                first = min(order.index("A"), order.index("B"))
                expected = int(change == "no_change" or first < order.index("X"))
                count, = db.execute("SELECT count(*) FROM effects").fetchone()
                totals.update(cases=1, expected_starts=expected, disallowed=int(not expected and count > 0),
                              repeated=int(count > 1), missed=int(expected and not count),
                              incorrect=int(count != expected))
        summary[mode] = dict(totals)
    return summary


def forecast():
    # Three waves of three scans. Each recorded batch is simultaneous and
    # internally includes launch overhead. Rotate the starting sample.
    # Synthetic wall/CPU millisecond pairs exercise only the scheduling arithmetic.
    samples = {mode: {"samples": [(ms, ms * workers), (ms+2, (ms+1)*workers),
                                   (ms+1, ms*workers), (ms+4, (ms+3)*workers)]}
               for mode, ms, workers in (("node_reuse", 9, 1), ("rust1", 8, 1),
                                         ("rust2", 6, 2), ("rust4", 5, 4))}
    timing = {}
    size = len(samples["node_reuse"]["samples"])
    for mode in ("node_reuse", "rust1", "rust2", "rust4", "serial_comparison", "rollback"):
        observations = []
        for i in range(size):
            node, rust = samples["node_reuse"]["samples"], samples["rust2"]["samples"]
            idx = [(i + j) % size for j in range(3)]
            if mode == "serial_comparison":
                rows = [row for j in idx for row in (node[j], rust[j])]
            elif mode == "rollback":  # wave two fails at the end, repeat it and wave three on Node
                a, b, c = idx
                rows = [rust[a], rust[b], node[b], node[c]]
            else:
                rows = [samples[mode]["samples"][j] for j in idx]
            observations.append(tuple(sum(row[k] for row in rows) for k in (0, 1)))
        timing[mode] = [round(statistics.median(v), 3) for v in zip(*observations)]
    return timing


class Assembly(unittest.TestCase):
    def test_order_covers_the_design(self):
        docs = [json.loads(p.read_text(encoding="utf-8"))
                for p in sorted((ROOT / "docs/design/features").glob("F-*.json"))]
        lines = (ROOT / "ROADMAP.md").read_text(encoding="utf-8").splitlines()
        start = lines.index("## 再編した機能を試す順序") + 1
        end = lines.index("## 部品ごとの比較計画", start)
        order = [name for line in lines[start:end] if re.match(r"^\| [0-9]+ \|", line)
                 for name in re.findall(r"F-[0-9]{3}", line.split("|")[3])]
        self.assertCountEqual(order, [doc["id"] for doc in docs])
        for doc in docs:
            for dep in doc["depends_on"]:
                self.assertLess(order.index(dep), order.index(doc["id"]))
        cases = [case["id"] for doc in docs for case in doc["cases"]]
        self.assertEqual(len(cases), len(set(cases)))
        table = (ROOT / "docs/design/reuse.md").read_text(encoding="utf-8")
        coverage = {row[2:7]: row.split(" | ")[1].split("・") for row in table.splitlines()
                    if row.startswith("| F-")}
        self.assertEqual(coverage, {doc["id"]: [case["id"][3:] for case in doc["cases"]]
                                    for doc in docs})
        print("design features, dependencies, cases", len(order),
              sum(len(doc["depends_on"]) for doc in docs), len(cases))

    def test_recipient_replay(self):
        result = run_orders()
        print("dispatch", json.dumps(result))
        self.assertGreater(result["snapshot"]["repeated"], 0)
        self.assertEqual(result["persistent"]["repeated"], 0)
        self.assertGreater(result["persistent"]["disallowed"], 0)
        self.assertEqual(result["recheck"]["incorrect"], 0)
        self.assertEqual(result["recheck"]["cases"], 168)
        self.assertEqual(result["recheck"]["expected_starts"], 120)

    def test_receiver_survives_missing_reports(self):
        # Two independent stores, no cross-store transaction. The aggregate report
        # can lag, disappear or contain a record missing its target revision.
        with TemporaryDirectory() as root:
            source = Path(root) / "recipient.db"
            reports = Path(root) / "observer.db"
            key = json.dumps(["tenant", "project", "contract", "user", "id"])
            with closing(sqlite3.connect(source)) as db, db:
                db.executescript("""
                    CREATE TABLE receipt(k TEXT UNIQUE, payload TEXT);
                    CREATE TABLE commands(id INTEGER PRIMARY KEY, revision TEXT NOT NULL);
                """)
                self.assertEqual(submit(db, key, "rev1", "reject"), [201, 1])
                db.execute("INSERT INTO commands VALUES(1, 'rev1')")
            # The commit above has no corresponding acknowledgement in the observer.
            with self.assertRaises(sqlite3.OperationalError):
                sqlite3.connect(reports.as_uri() + "?mode=ro", uri=True)
            with closing(sqlite3.connect(reports)) as view, view:
                view.execute("CREATE TABLE reports(id INTEGER PRIMARY KEY, revision TEXT)")
                view.execute("INSERT INTO reports VALUES(1, NULL)")
                self.assertIsNone(view.execute("SELECT revision FROM reports").fetchone()[0])
                with closing(sqlite3.connect(source)) as db, db:
                    self.assertEqual(submit(db, key, "rev1", "reject"), [200, 1])
                    self.assertEqual(submit(db, key, "rev2", "reject"), [409, None])
                    # Compare a naive resend based on a missing report with a direct lookup.
                    db.execute("SAVEPOINT before_resend")
                    db.execute("INSERT INTO commands(revision) VALUES('rev1')")
                    self.assertEqual(db.execute("SELECT count(*) FROM commands").fetchone(), (2,))
                    db.execute("ROLLBACK TO before_resend")
                    rows = db.execute("""SELECT c.id, c.revision FROM receipt r
                        JOIN commands c ON c.id=r.rowid AND c.revision=r.payload WHERE k=?""",
                                      (key,)).fetchall()
                    self.assertEqual(rows, [(1, "rev1")])
                    self.assertEqual(db.execute("SELECT count(*) FROM commands").fetchone(), (1,))
                view.executemany("INSERT OR REPLACE INTO reports VALUES(?,?)", rows)
                self.assertEqual(view.execute("SELECT * FROM reports").fetchall(), [(1, "rev1")])

    def test_late_release(self):
        # Same job, new attempt, same physical slot. A late release must not free it.
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE slots(resource PRIMARY KEY, job, epoch, reservation)")
            db.execute("INSERT INTO slots VALUES('CPU','job',2,'new')")
            db.execute("SAVEPOINT initial")
            self.assertEqual(db.execute("DELETE FROM slots WHERE job='job'").rowcount, 1)
            db.execute("ROLLBACK TO initial")
            for epoch, token, expected in [(1, "old", 0), (2, "old", 0), (2, "new", 1), (2, "new", 0)]:
                self.assertEqual(db.execute(
                    "DELETE FROM slots WHERE job='job' AND epoch=? AND reservation=?",
                    (epoch, token)).rowcount, expected)

    def test_three_waves(self):
        rows = forecast()
        print("synthetic wave wall_ms,cpu_ms", json.dumps(rows))
        self.assertTrue(all(a > 0 and b > 0 for a, b in rows.values()))
        self.assertGreater(rows["serial_comparison"][0], rows["node_reuse"][0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
