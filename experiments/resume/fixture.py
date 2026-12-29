"""Synthetic operations on a freshly created ledger. No PR, version or operating setting is real."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from host import Assignment, HERE, Host, ROOT, transaction
from runtime import now_ms

sys.path.insert(0, str(ROOT / "experiments/reserve"))
from reserve import Desk

TARGET = "b" * 40
MAIN = Assignment("main", TARGET, "a", 1)
OTHER = Assignment("other", TARGET, "c", 1)


def connect(path):
    return Host(path, Desk, HERE / "bridge.ts")


def run(host, a, until, crash=None):
    def step(name):
        if crash == name:
            os._exit(71)

    host.issue(a, until)
    step("issue")
    if host.reserve(a.operation) != a:
        raise ValueError("assignment changed")
    step("reserve")
    host.recover(a)
    step("recover")
    if crash == "decision":
        host.node(a,"prepare",expires=until)
        step("decision")
    order = host.prepare(a)
    step("publish")
    if not host.check(a.operation) and host.receipt(a.operation) is None:
        raise ValueError("not ready")
    step("check")
    if crash == "precommit":
        host.bridge = host.bridge.with_name("interrupt.ts")
    result = host.receive(a, order)
    step("committed")
    return result


class Integration(unittest.TestCase):
    """compare.py drives one instance per case. It has no tests of its own."""

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "host.db"
        self.host = connect(self.path)
        self.until = now_ms()+180000
        workers = ["a","b-alt","c"]
        self.board = dict(workers=workers, observed={}, tasks=[
            dict(id=op,title=op,owners=workers,state="open",priority=1,registered="2020-01-01T00:00:00Z")
            for op in ("main","other")])
        self.grants = {op:dict(paths=[op],target=TARGET,until=self.until) for op in ("main","other")}
        self.publish_board(1)

    def publish_board(self, version):
        self.assertEqual(self.host.desk.publish(self.board,self.grants,self.board["workers"],2,version),
                         "published")

    def counts(self, op, n):
        with transaction(self.path) as db:
            for table, field in (("writes","task"),("receipts","operation"),("recovery_ids","operation")):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table} WHERE {field}=?", (op,)).fetchone()[0],n)
            for kind in ("received","started"):
                self.assertEqual(db.execute("SELECT count(*) FROM facts WHERE operation=? AND kind=?",
                                            (op,kind)).fetchone()[0],n)
