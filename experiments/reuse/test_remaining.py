"""Six isolated scenarios. SQLite and Git are real. Times, permissions and loads are fixtures."""
import json
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "modules/design_cycle")]
import engine
import template_check
from worktree_probe import _runner


def inventory(version):
    return [{"key": "tool", "origin": "file", "sha256": str(version) * 64}]


class Remaining(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "trial.db"
        self.db = sqlite3.connect(self.path, isolation_level=None)
        self.addCleanup(self.db.close)

    def test_25_partial_rollout(self):
        # Deployment targets are local refs, not live services.
        git = _runner(self.root)
        main = self.root / "main"
        main.mkdir()
        git("init", "--template=", "-b", "main")
        users = {"a": "shared", "b": "shared", "c": "private"}

        def release(version, accepts):
            manifest = {"accepts": accepts, "files": {p: inventory(version) for p in users}}
            if version == 2:
                manifest["files"]["b"][0]["origin"] = "builtin"
            (main / "manifest").write_text(json.dumps(manifest))
            git("add", "manifest")
            git("commit", "-m", str(version))
            return git("rev-parse", "HEAD").strip()

        old, new, bad = release(1, [1]), release(2, [1, 2]), release(3, [3])
        refs = {p: "refs/trial/" + p for p in users}
        for ref in refs.values():
            git("update-ref", ref, old)
        changes = []
        self.db.execute("CREATE TABLE restored(operation,product,target,PRIMARY KEY(operation,product))")

        def rollout(candidate, operation="roll-1", *, records=True):
            if 1 not in json.loads(git("show", candidate + ":manifest"))["accepts"]:
                return
            for p, ref in refs.items():
                if records and self.db.execute("SELECT target FROM restored WHERE operation=? AND product=?",
                                               (operation, p)).fetchone():
                    continue
                if users[p] == "shared" and git("rev-parse", ref).strip() == old:
                    git("update-ref", ref, candidate, old)
                    changes.append(p)

        rollout(bad)
        self.assertFalse(changes)
        rollout(new)
        rollout(new)  # lost acknowledgments: observe targets before retrying
        self.assertEqual(changes, ["a", "b"])

        def check(p, version):
            actual = json.loads(git("show", refs[p] + ":manifest"))["files"][p]
            return template_check.compare(inventory(version), actual)

        self.assertEqual(check("a", 2)["state"], "equal")
        self.assertEqual(check("b", 2)["origin_changed"], 1)
        git("update-ref", refs["b"], old, new)
        self.db.execute("INSERT INTO restored VALUES ('roll-1','b',?)", (new,))
        self.assertEqual([git("rev-parse", r).strip() for r in refs.values()], [new, old, old])
        self.assertEqual(check("b", 1)["state"], "equal")
        # A replay keyed only on the old ref would now redeploy the failed version.
        rollout(new, records=False)
        self.assertEqual(changes, ["a", "b", "b"])
        git("update-ref", refs["b"], old, new)
        rollout(new)
        self.assertEqual(git("rev-parse", refs["b"]).strip(), old)
        fixed = release(4, [1, 2, 4])
        rollout(fixed, "roll-2")
        self.assertEqual(check("b", 4)["state"], "equal")

    def test_28_late_usage(self):
        # Single provider/contract. The reservation identifiers covered by an update
        # are evidence from a mock provider, not inferred from its remaining balance.
        self.db.executescript("""
          CREATE TABLE sample(period,seq,remaining,PRIMARY KEY(period,seq));
          CREATE TABLE hold(id PRIMARY KEY,period,n);
          CREATE TABLE covered(period,seq,id,PRIMARY KEY(period,seq,id));
          INSERT INTO sample VALUES('W1',1,12),('short',2,50),('W1',3,NULL);
          INSERT INTO hold VALUES('one','W1',4);
        """)

        def available(period):
            return self.db.execute("""
              SELECT s.remaining - coalesce((SELECT sum(n) FROM hold h
                WHERE h.period=s.period AND NOT EXISTS
                (SELECT 1 FROM covered WHERE period=s.period AND seq=s.seq AND id=h.id)),0)
              FROM sample s WHERE s.period=? ORDER BY seq DESC LIMIT 1
            """, (period,)).fetchone()

        self.assertEqual([available(p) for p in ("short", "W1", "W2")], [(50,), (None,), None])
        with closing(sqlite3.connect(self.path, isolation_level=None)) as second:
            second.executescript("""
              INSERT INTO hold VALUES('two','W2',4),('three','W2',2);
              INSERT INTO sample VALUES('W2',4,20),('W1',5,1);
            """)
            self.assertEqual(available("W2"), (14,))
            second.execute("INSERT INTO covered VALUES('W2',4,'two')")
            self.assertEqual(available("W2"), (18,))
        self.assertEqual(self.db.execute("SELECT remaining FROM sample ORDER BY seq DESC LIMIT 1")
                         .fetchone(), (1,))  # blindly using newest arrival

    def test_31_machine_choice_and_capacity(self):
        self.db.executescript("""
          CREATE TABLE host(name PRIMARY KEY,os,expires,wait,transfer,service,bytes);
          INSERT INTO host VALUES('a','win',5,8,3,1,90),('b','linux',9,0,2,6,50);
        """)

        def pick(now=1, fixed=None, os=None):
            return self.db.execute("""
              SELECT name FROM host WHERE expires>? AND (? IS NULL OR name=?)
                AND (? IS NULL OR os=?) ORDER BY wait+transfer+service,bytes,name LIMIT 1
            """, (now, fixed, fixed, os, os)).fetchone()

        self.assertEqual((pick(), pick(fixed="a"), pick(os="win")), (("b",), ("a",), ("a",)))
        self.db.execute("UPDATE host SET wait=4 WHERE name='a'")
        self.assertEqual(pick(), ("b",))
        self.db.execute("UPDATE host SET bytes=50 WHERE name='a'")
        self.assertEqual((pick(), pick(5), pick(5, fixed="a")), (("a",), ("b",), None))

        def capacity(n, high=130, supply=300):
            if supply is None:
                return None
            return (n * 20 * high <= supply * 100, n * 20 * 85 <= supply * 100)

        self.assertEqual([capacity(n) for n in (11, 12, 17, 18)],
                         [(True, True), (False, True), (False, True), (False, False)])
        self.assertEqual([capacity(12, h) for h in (124, 125, 126)],
                         [(True, True), (True, True), (False, True)])
        self.assertIsNone(capacity(12, supply=None))

    def test_41_order_uncertainty(self):
        pack = engine.load_cartridge("unharness")
        rev = pack["revision"]

        def predict(order, trust_parent, stale_slot):
            facts = engine.facts(pack, "task", rev)
            child_exited, reserved = False, True
            for event in order:
                if event == "exit":
                    child_exited = True
                elif event == "revoke":
                    reserved = False
                else:
                    snapshot = [f for f in facts
                                if (f["key"] != "child" or child_exited or trust_parent)
                                and (f["kind"] != "slot" or reserved or stale_slot)]
                    return engine.decide(pack, "task", rev, snapshot)["status"]

        orders = list(permutations(["exit", "retry", "revoke"]))
        for parent, stale, count in [(True, True, 6), (True, False, 3),
                                     (False, True, 3), (False, False, 1)]:
            allowed = [order for order in orders if predict(order, parent, stale) == "ready"]
            self.assertEqual(len(allowed), count)
        self.assertEqual(allowed, [("exit", "retry", "revoke")])

    def test_46_resume_after_child_commit(self):
        self.db.executescript("""
          CREATE TABLE result(job, revision, state, PRIMARY KEY(job,revision));
          CREATE TABLE acknowledged(job, revision, PRIMARY KEY(job,revision));
        """)
        cases = {"normal": inventory(1), "defect": inventory(2)}
        expected = {k: template_check.compare(inventory(1), v)["state"] for k, v in cases.items()}
        self.assertEqual(expected, {"normal": "equal", "defect": "different"})
        child = """
import json, os, sqlite3, sys
sys.path.insert(0, sys.argv[1])
from template_check import compare
job, before, after, stop = sys.argv[2:]
state = compare(json.loads(before), json.loads(after))["state"]
with sqlite3.connect("trial.db") as db:
    db.execute("INSERT INTO result VALUES(?,1,?)", (job, state))
if stop == "yes":
    os._exit(17)
"""
        launches = []

        def resume(exit_confirmed):
            if not exit_confirmed:
                return
            for job, after in cases.items():
                if not self.db.execute("SELECT 1 FROM result WHERE job=? AND revision=1", (job,)).fetchone():
                    launches.append(job)
                    run = subprocess.run([sys.executable, "-I", "-B", "-c", child, ROOT / "tools", job,
                                          json.dumps(inventory(1)), json.dumps(after),
                                          "yes" if len(launches) == 1 else "no"],
                                         cwd=self.root, timeout=5, check=False)
                    if run.returncode:
                        self.assertEqual(run.returncode, 17)
                        return
                self.db.execute("INSERT OR IGNORE INTO acknowledged VALUES(?,1)", (job,))

        resume(True)
        self.assertEqual(self.db.execute("SELECT count(*) FROM acknowledged").fetchone(), (0,))
        resume(False)  # withhold process exit observation
        self.assertEqual(launches, ["normal"])
        resume(True)
        resume(True)
        self.assertEqual(launches, ["normal", "defect"])
        self.assertEqual(dict(self.db.execute("SELECT job,state FROM result")), expected)
        self.assertEqual(self.db.execute("SELECT count(*) FROM acknowledged").fetchone(), (2,))
        self.assertEqual(self.db.execute("SELECT count(*) FROM result WHERE revision=2").fetchone(), (0,))

    def test_47_poll_and_acceptance(self):
        self.db.executescript("""
          CREATE TABLE plan(job PRIMARY KEY,needs,due);
          INSERT INTO plan VALUES('a',NULL,0),('b','a',0),('c',NULL,5);
          CREATE VIEW observed AS SELECT * FROM plan;
          CREATE TABLE started(job,attempt,PRIMARY KEY(job,attempt));
          CREATE TABLE delivered(job,attempt,PRIMARY KEY(job,attempt));
          CREATE TABLE received(job,attempt,assisted,PRIMARY KEY(job,attempt));
        """)

        def poll(now, attempt):
            return self.db.execute("""
              INSERT INTO started SELECT job,:attempt FROM observed p
                WHERE due<=:now AND (needs IS NULL OR EXISTS (
                  SELECT 1 FROM received r WHERE r.job=p.needs AND r.attempt=:attempt))
                ON CONFLICT DO NOTHING RETURNING job
            """, {"attempt": attempt, "now": now}).fetchall()

        def report(attempt):
            return self.db.execute("""
              SELECT count(*),count(s.job),count(d.job),count(r.job),count(r.job) FILTER (WHERE NOT assisted)
              FROM plan p LEFT JOIN started s ON s.job=p.job AND s.attempt=?
              LEFT JOIN delivered d ON d.job=s.job AND d.attempt=s.attempt
              LEFT JOIN received r ON r.job=d.job AND r.attempt=d.attempt
            """, (attempt,)).fetchone()

        self.assertEqual(poll(1, 1), [("a",)])
        self.assertFalse(poll(1, 1))
        self.db.execute("DROP VIEW observed")
        with self.assertRaisesRegex(sqlite3.OperationalError, "no such table"):
            poll(1, 1)
        self.db.execute("CREATE VIEW observed AS SELECT * FROM plan")
        self.db.execute("INSERT INTO delivered VALUES ('a',1)")
        self.assertEqual(poll(5, 1), [("c",)])  # deadline, independent of missing receipt
        self.assertEqual(report(1), (3, 2, 1, 0, 0))
        self.db.execute("INSERT INTO received VALUES ('a',1,1)")
        self.assertEqual(poll(5, 1), [("b",)])
        self.assertEqual(report(1), (3, 3, 1, 1, 0))
        self.assertEqual(poll(1, 2), [("a",)])
        self.db.execute("INSERT INTO delivered VALUES ('a',2)")
        self.db.execute("INSERT INTO received VALUES ('a',2,0)")
        self.assertEqual(report(2), (3, 1, 1, 1, 1))
        # A job ID by itself would attach the second receipt to both attempts.
        self.assertEqual(self.db.execute("""SELECT count(*) FROM delivered
                           JOIN received USING(job) WHERE assisted=0""").fetchone(), (2,))


if __name__ == "__main__":
    unittest.main(verbosity=2)
