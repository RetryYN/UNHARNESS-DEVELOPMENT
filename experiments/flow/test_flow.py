"""Single serialized fixture host. No production RPC, delivery or merge."""
from contextlib import closing
from dataclasses import asdict
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "experiments/recover"), str(ROOT / "experiments/reserve")]
import next_work
from recover import Assignment, Ledger, current
from runtime import now_ms, transaction

from reserve import Desk

TARGET = "a" * 40


class Flow(unittest.TestCase):
    bridge = HERE / "bridge.ts"

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "host.db"
        self.desk = Desk(self.db, next_work)
        self.recovery = Ledger(self.db)
        self.until = now_ms() + 120000
        self.orders, self.required = {}, {}
        self.grants = {op: dict(target=TARGET, paths=[op], until=self.until) for op in ("main", "other")}
        self.board_update(11)
        self.a = self.start("main", "a", 1, 31)

    def board_update(self, version):
        workers = ["a", "c"]
        board = dict(workers=workers, observed={}, tasks=[
            dict(id=op, title=op, owners=workers, state="open", priority=1,
                 registered="2026-12-01T00:00:00Z") for op in ("main", "other")])
        self.assertEqual(self.desk.publish(board, self.grants, workers, 2, version), "published")
        self.board_version = version
        for a, (_, recovery, execution) in self.required.items():
            self.required[a] = (version, recovery, execution)

    def node(self, a, action, drop=False, **args):
        request = dict(file=str(self.db.with_name(a.operation+".db")), assignment=asdict(a),
                       expires=self.until, action=action, **args)
        raw = subprocess.run(["node", "--disable-warning=ExperimentalWarning", self.bridge],
                             input=json.dumps(request).encode(), check=True, timeout=20,
                             stdout=subprocess.DEVNULL if drop else subprocess.PIPE)
        if not drop:
            return json.loads(raw.stdout)

    def publish(self, a, evidence, version):
        self.assertEqual(self.node(a, "publish", evidence=evidence, version=version), "published")
        self.required[a] = (self.board_version, 21, version)

    def start(self, op, worker, generation, version):
        reply, actual = self.desk.reserve(op+str(generation), op, worker, TARGET, self.until, generation-1)
        self.assertEqual((reply, actual), ("reserved_once", generation))
        a = Assignment(op, TARGET, worker, actual)
        if generation == 1:
            self.recovery.register(a, self.until)
        self.assertEqual(self.recovery.check(op).assignment, a)
        self.assertTrue(self.recovery.publish(a, "ready", revision=21))
        data = self.node(a, "prepare")
        self.orders[a] = data["order"]
        self.evidence = data["evidence"]
        self.publish(a, self.evidence, version)
        return a

    def deliver(self, a, drop=False):
        op = a.operation
        with transaction(self.db) as db:
            live, row, facts = current(db, op)
            if live != a or row["gate"] != "ready":
                return {"state":"assignment"}
            board = db.execute("SELECT version FROM board").fetchone()[0]
            with closing(sqlite3.connect(self.db.with_name(op+".db"))) as receiver:
                execution = receiver.execute("SELECT version FROM authority").fetchone()[0]
            if (board, row["revision"], execution) != self.required[a]:
                return {"state":"version"}
        if "started" in facts and self.receipt_id(op) is None:
            return {"state":"unknown"}
        if "started" not in facts:
            if self.desk.write(op, a.generation, a.worker, a.target, op, "dispatch") != "written":
                return {"state":"lease"}
            if not self.recovery.record(a, "started"):
                return {"state":"blocked"}
        result = self.node(a, "receive", drop=drop, order=self.orders[a])
        if result and result["state"] in ("received", "replay") and "received" not in facts:
            self.assertTrue(self.recovery.record(a, "received"))
        return result

    def receipt_id(self, op):
        with closing(sqlite3.connect(self.db.with_name(op+".db"))) as db:
            rows = db.execute("SELECT operation,id FROM receipts").fetchall()
            self.assertIn(len(rows), (0, 1))
            if rows:
                self.assertEqual(rows[0][0], op)
                return rows[0][1]

    def counts(self, op):
        with transaction(self.db) as db:
            n = db.execute("SELECT count(*) FROM facts WHERE operation=? AND kind='received'", (op,)).fetchone()[0]
        return int(self.receipt_id(op) is not None), n

    def other_continues(self, expected=0, worker="c"):
        other = self.start("other", worker, 1, 31)
        self.assertEqual(self.deliver(other)["state"], "received")
        self.assertEqual(self.counts("other"), (1, 1))
        self.assertEqual(self.counts("main"), (expected, expected))
        with transaction(self.db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM writes WHERE task='other'").fetchone()[0], 1)
            self.assertLessEqual(db.execute("SELECT count(*) FROM writes WHERE task='main'").fetchone()[0], 1)

    def test_once(self):
        self.assertEqual(self.deliver(self.a)["state"], "received")
        self.assertEqual(self.recovery.check("main").state, "received")
        self.assertEqual(self.deliver(self.a)["state"], "replay")
        self.assertEqual(self.counts("main"), (1, 1))

    def test_reservation_withdrawn(self):
        del self.grants["main"]
        self.board_update(12)
        self.assertEqual(self.deliver(self.a)["state"], "lease")
        self.other_continues()

    def test_execution_withdrawn(self):
        self.evidence["grant"]["revoked"] = True
        self.publish(self.a, self.evidence, 32)
        self.assertEqual(self.deliver(self.a)["reason"], "authority")
        self.assertEqual(self.deliver(self.a)["state"], "unknown")
        self.other_continues()

    def test_target_changed_before_receipt(self):
        self.evidence["input"]["current"]["repositories"][0]["head"] = "d"*40
        self.publish(self.a, self.evidence, 32)
        self.assertEqual(self.deliver(self.a)["reason"], "target")
        self.other_continues()

    def test_issuer_changed_without_new_execution_snapshot(self):
        self.node(self.a, "deny", evidence=self.evidence)
        self.assertEqual(self.deliver(self.a)["reason"], "review")
        self.other_continues()

    def test_lost_response(self):
        self.deliver(self.a, drop=True)
        self.assertEqual(self.counts("main"), (1, 0))
        self.assertEqual(self.recovery.check("main").state, "running")
        self.recovery = Ledger(self.db)
        replay = self.deliver(self.a)
        self.assertEqual(replay["state"], "replay")
        self.assertEqual(replay["id"], self.receipt_id("main"))
        self.other_continues(1)

    def test_stopped_then_reassigned(self):
        self.assertTrue(self.recovery.publish(self.a, "ready", "c", self.until, revision=22))
        self.assertTrue(self.recovery.record(self.a, "stop-requested"))
        self.assertEqual(self.desk.stop("main", 1), 1)
        self.evidence["grant"]["revoked"] = True
        self.publish(self.a, self.evidence, 32)
        for fact in ("stopped", "revoked"):
            self.assertTrue(self.recovery.record(self.a, fact))
        self.assertEqual(self.recovery.check("main").reason, "execution-unknown")
        # This single host is the only dispatcher. Absence of a receipt alone is insufficient.
        with transaction(self.db) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM writes WHERE task=?", ("main",)).fetchone()[0], 0)
        self.assertIsNone(self.receipt_id("main"))
        self.assertTrue(self.recovery.record(self.a, "unused"))
        replacement = self.recovery.check("main")
        self.assertEqual(replacement.state, "reassigned")
        successor = self.start("main", "c", 2, 33)
        self.assertEqual(replacement.assignment, successor)
        self.assertEqual(self.deliver(self.a)["state"], "assignment")
        self.assertFalse(self.recovery.record(self.a, "received"))
        self.assertEqual(self.deliver(successor)["state"], "received")
        self.assertEqual(self.node(self.a, "receive", order=self.orders[self.a])["state"], "held")
        self.other_continues(1, "a")

    def test_execution_lags(self):
        self.board_update(12)
        self.required[self.a] = (12, 21, 32)
        self.assertEqual(self.deliver(self.a)["state"], "version")
        self.other_continues()

    def test_reservation_lags(self):
        self.publish(self.a, self.evidence, 32)
        self.required[self.a] = (12, 21, 32)
        self.assertEqual(self.deliver(self.a)["state"], "version")
        self.other_continues()

    def test_recovery_lags(self):
        self.required[self.a] = (11, 22, 31)
        self.assertEqual(self.deliver(self.a)["state"], "version")
        self.other_continues()


if __name__ == "__main__":
    unittest.main()
