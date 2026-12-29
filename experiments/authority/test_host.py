"""Offline, freshly created ledgers only. No PR or operating settings are changed."""
from dataclasses import replace
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from host import Assignment, HERE, Host, ROOT, transaction
from runtime import now_ms

sys.path.insert(0, str(ROOT / "experiments/reserve"))
from reserve import Desk

TARGET = "a" * 40
MAIN = Assignment("main", TARGET, "a", 1)
OTHER = Assignment("other", TARGET, "c", 1)


def connect(path, root):
    return Host(path, Desk, root / "experiments/flow/bridge.ts")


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
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = root = Path(tmp.name)
        for path in ("experiments/flow/bridge.ts", "experiments/execute/receive.ts",
                     "experiments/issuer/issuer.ts", "experiments/issuer/trial.ts",
                     "experiments/independent/pr_replay.ts", "unharness/review.ts",
                     "unharness/admission.ts"):
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / path, root / path)
        shutil.copyfile(HERE / "interrupt.ts", root / "experiments/flow/interrupt.ts")
        subprocess.run(["git", "apply", str(HERE / "integration.patch")], check=True, cwd=root)

    def setUp(self):
        self.fresh_host()

    def fresh_host(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "host.db"
        self.host = connect(self.path, self.root)
        self.until = now_ms()+180000
        workers = ["a","b-alt","c"]
        self.board = dict(workers=workers, observed={}, tasks=[
            dict(id=op,title=op,owners=workers,state="open",priority=1,registered="2026-12-01T00:00:00Z")
            for op in ("main","other")])
        self.grants = {op:dict(paths=[op],target=TARGET,until=self.until) for op in ("main","other")}
        self.publish_board(1)

    def publish_board(self, version):
        self.assertEqual(self.host.desk.publish(self.board,self.grants,self.board["workers"],2,version),
                         "published")

    def checked(self):
        h = self.host
        h.issue(MAIN,self.until)
        self.assertEqual(h.reserve("main"), MAIN)
        h.recover(MAIN)
        order = h.prepare(MAIN)
        self.assertTrue(h.check("main"))
        return order

    def counts(self, op, n):
        with transaction(self.path) as db:
            for table, field in (("writes","task"),("receipts","operation"),("recovery_ids","operation")):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table} WHERE {field}=?", (op,)).fetchone()[0],n)
            for kind in ("received","started"):
                self.assertEqual(db.execute("SELECT count(*) FROM facts WHERE operation=? AND kind=?",
                                            (op,kind)).fetchone()[0],n)

    def other(self):
        self.assertEqual(run(self.host,OTHER,self.until)["state"],"received")
        self.counts("other",1)

    def blocked(self, order):
        self.assertEqual(self.host.receive(MAIN,order)["state"],"held")
        self.counts("main",0)
        self.other()

    def test_completed_operation_releases_worker_and_capacity(self):
        self.host.issue(MAIN,self.until)
        self.assertEqual(run(self.host,MAIN,self.until)["state"],"received")
        self.assertEqual(run(self.host,replace(OTHER,worker="a"),self.until)["state"],"received")
        self.counts("main",1)
        self.counts("other",1)

    def test_revoke_after_check(self):
        order = self.checked()
        self.assertTrue(self.host.ledger.record(MAIN,"revoked"))
        self.blocked(order)

    def test_target_after_check(self):
        order = self.checked()
        self.grants["main"]["target"] = "d"*40
        self.publish_board(2)
        self.blocked(order)

    def test_reassign_after_check(self):
        order = self.checked()
        h = self.host
        replacement = self.successor()
        self.assertEqual(h.receive(MAIN,order)["state"],"held")
        self.counts("main",0)
        self.assertEqual(run(h,replacement,self.until)["state"],"received")
        self.counts("main",1)
        self.assertEqual(run(h,replace(OTHER,worker="a"),self.until)["state"],"received")
        self.counts("other",1)

    def test_prepared_other_survives_target_change(self):
        main = self.checked()
        h = self.host
        h.issue(OTHER,self.until)
        h.reserve("other")
        h.recover(OTHER)
        other = h.prepare(OTHER)
        self.grants["main"]["target"] = "e"*40
        self.publish_board(2)
        self.assertEqual(h.receive(MAIN,main)["state"],"held")
        self.assertEqual(h.receive(OTHER,other)["state"],"received")
        self.counts("main",0)
        self.counts("other",1)

    def test_no_unapproved_successor(self):
        self.checked()
        with self.assertRaises(ValueError):
            self.host.issue(replace(MAIN,worker="c",generation=2),self.until)
        self.assertTrue(self.host.check("main"))
        self.other()

    def snapshot(self):
        with transaction(self.path) as db:
            version, body = db.execute("SELECT version,body FROM authority WHERE id='main'").fetchone()
        return dict(version=version, evidence=json.loads(body))

    def successor(self):
        h = self.host
        self.assertEqual(h.desk.stop("main", 1), 1)
        self.assertTrue(h.offer_successor(MAIN, "c", self.until))
        for fact in ("stopped", "revoked", "unused"):
            self.assertTrue(h.ledger.record(MAIN, fact))
        replacement = h.ledger.check("main")
        self.assertEqual(replacement.state, "reassigned")
        return replacement.assignment

    def test_delayed_grant_and_duplicate_receipt(self):
        h = self.host
        old_order = self.checked()
        old = self.snapshot()
        self.assertEqual(h.node(MAIN, "publish", **old), "unchanged")
        new = self.successor()
        serial = h.issue(new, self.until)
        self.assertEqual(h.issue(new, self.until), serial)
        self.assertGreater(serial, old["version"])
        with self.assertRaisesRegex(ValueError, "stale"):
            h.issue(MAIN, self.until)
        self.assertEqual(h.reserve("main"), new)
        h.recover(new)
        # Receipt requests arriving before the new delegation must not be queued as success.
        self.assertEqual(h.receive(MAIN, old_order)["state"], "held")
        self.counts("main", 0)
        order = h.prepare(new)
        self.assertEqual(h.node(MAIN, "publish", **old), "rejected")
        self.assertEqual(h.receive(MAIN, old_order)["state"], "held")
        self.assertEqual(h.node(new, "publish", **self.snapshot()), "unchanged")
        self.assertEqual(h.receive(MAIN, old_order)["state"], "held")
        self.counts("main", 0)
        first = h.receive(new, order)
        self.assertEqual(first["state"], "received")
        h = connect(self.path, self.root)
        self.assertEqual(h.receive(MAIN, old_order)["state"], "held")
        self.assertEqual(h.receive(new, order), {"state": "replay", "id": first["id"]})
        self.assertEqual(h.receipt("main"), first["id"])
        self.counts("main", 1)
        self.other()

    def test_late_pass_cannot_undo_denial(self):
        h = self.host
        order = self.checked()
        old = self.snapshot()
        evidence = old["evidence"]
        denial = h.node(MAIN, "deny", evidence=evidence)
        self.assertIn("id", denial)
        self.assertEqual(h.node(MAIN, "deny", evidence=evidence), denial)
        # Redeliver the original issuer request verbatim, including its original predecessor.
        data = evidence["input"]
        current = data["current"]
        scope = json.dumps([current[k] for k in ("tenantId", "projectId", "contractId", "requestId")],
                           separators=(",", ":"))
        request = dict(scope=scope, revision=order["revision"], action="issue", actor="b",
                       input=data, operation=data["run"]["runId"], result="pass",
                       previous=None, resolution=None)

        def issue(message):
            return json.loads(subprocess.check_output(
                ["node", "--disable-warning=ExperimentalWarning",
                 self.root / "experiments/issuer/issuer.ts", self.path],
                input=json.dumps(message).encode(), timeout=20))

        self.assertEqual(issue(request), {"id": order["decision"]})
        self.assertEqual(issue(dict(request, operation="late")), {"error": "stale-head"})
        self.assertEqual(issue(dict(request, operation="retry", previous=denial["id"])),
                         {"error": "unresolved-denial"})
        self.assertEqual(h.node(MAIN, "publish", **old), "unchanged")
        self.assertEqual(h.receive(MAIN, order), {"state": "held", "reason": "review"})
        self.counts("main", 0)

        # Resolve the denial independently. A new verdict cannot revive the old order.
        proof = "fixture-resolution"
        self.assertEqual(issue(dict(action="resolution", scope=scope, revision=order["revision"],
                                    denial=denial["id"], evidence=proof)), {"recorded": True})
        renewed = issue(dict(request, operation="retry", previous=denial["id"], resolution=proof))
        self.assertNotEqual(renewed["id"], order["decision"])
        self.assertEqual(h.receive(MAIN, order)["state"], "held")
        self.counts("main", 0)
        new = self.successor()
        h.issue(new, self.until)
        self.assertEqual(h.reserve("main"), new)
        h.recover(new)
        fresh = h.prepare(new)
        self.assertEqual(h.node(MAIN, "deny", evidence=evidence), denial)
        self.assertEqual(h.receive(MAIN, order)["state"], "held")
        self.assertEqual(h.receive(new, fresh)["state"], "received")
        self.counts("main", 1)
        self.other()

    def test_execution_version_changed(self):
        h = self.host
        order = self.checked()
        t = h.ticket("main")
        with transaction(h.path) as db:
            body = db.execute("SELECT body FROM authority WHERE id='main'").fetchone()[0]
        self.assertEqual(h.node(MAIN,"publish",evidence=json.loads(body),version=t["serial"]+1),"published")
        self.blocked(order)

    def test_detached_receipt_is_not_confirmation(self):
        self.checked()
        detached = connect(self.path.with_name("detached.db"),self.root)
        data = detached.node(MAIN,"prepare",expires=self.until)
        detached.node(MAIN,"publish",version=1,evidence=data["evidence"])
        self.assertEqual(detached.receive(MAIN,data["order"])["state"],"held")
        self.assertIsNone(self.host.receipt("main"))
        self.other()

    def test_no_mixed_versions(self):
        h = self.host
        h.issue(MAIN,self.until)
        h.reserve("main")
        order = h.prepare(MAIN)
        self.assertEqual(h.receive(MAIN,order)["state"],"held")
        h.recover(MAIN)
        self.assertTrue(h.check("main"))
        self.assertTrue(h.ledger.publish(MAIN,"ready",revision=h.ticket("main")["serial"]+1))
        self.blocked(order)

    def test_restart(self):
        for stage in ("issue","reserve","recover","decision","publish","check","precommit","committed"):
            with self.subTest(stage=stage):
                result = subprocess.run([sys.executable,"-B",__file__,str(self.path),str(self.root),
                                         str(self.until),stage],timeout=30)
                self.assertEqual(result.returncode,71)
                self.host = connect(self.path,self.root)
                self.counts("main",int(stage=="committed"))
                if stage == "committed":
                    self.assertIsNotNone(self.host.receipt("main"))
                self.other()
                first = run(self.host,MAIN,self.until)
                self.assertEqual(first["state"],"replay" if stage=="committed" else "received")
                self.assertEqual(connect(self.path,self.root).receipt("main"),first["id"])
                self.counts("main",1)
                if stage != "committed":
                    self.fresh_host()


if __name__ == "__main__":
    if len(sys.argv)==5:
        try:
            run(connect(Path(sys.argv[1]),Path(sys.argv[2])),MAIN,int(sys.argv[3]),sys.argv[4])
        except subprocess.CalledProcessError as error:
            if error.returncode == 71:
                os._exit(71)
            raise
    else:
        unittest.main()
