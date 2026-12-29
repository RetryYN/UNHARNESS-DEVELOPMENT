"""Local Windows rehearsal. Only disposable bare repositories and mock ledgers."""
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from guard import Assignment, Guard, git, transaction
from runtime import now_ms


def prepare(root):
    run = lambda *args, data=None: git(root, *args, data=data)
    run("init", "--bare", "--template=", "--object-format=sha1", "-b", "main")
    root_commit = run("commit-tree", run("mktree", data=""), "-m", "root")
    shared = run("hash-object", "-w", "--stdin", data="base")
    base_tree = run("mktree", data=f"100644 blob {shared}\tshared\n")
    base = run("commit-tree", base_tree, "-p", root_commit, "-m", "base")
    host = Guard(root).host
    expires = now_ms() + 600_000
    people = {"main": "integrator", "other": "backup"}
    grants = {}
    for op in people:
        blob = run("hash-object", "-w", "--stdin", data=op)
        tree = run("mktree", data=f"100644 blob {blob}\t{op}\n")
        head = run("commit-tree", tree, "-p", root_commit, "-m", op)
        run("update-ref", "refs/heads/" + op, base, "")
        run("update-ref", "refs/topics/" + op, head, "")
        grants[op] = dict(paths=[op], target=head, until=expires)
    workers = [*people.values(), "successor"]
    board = dict(workers=workers, observed={}, tasks=[
        dict(id=op, title=op, owners=workers, state="open", priority=1, registered="2026-12-01T00:00:00Z")
        for op in people])
    if host.desk.publish(board, grants, workers, 2, 1) != "published":
        raise AssertionError("board")
    with transaction(host.path) as db:
        db.execute("""CREATE TABLE plans(operation TEXT PRIMARY KEY, actor TEXT, generation INTEGER,
            serial INTEGER, base TEXT, head TEXT, tree TEXT, decision TEXT, merge_id TEXT)""")
    for op, worker in people.items():
        order = Assignment(op, grants[op]["target"], worker, 1)
        serial = host.issue(order, expires)
        host.recover(host.reserve(op))
        tree = run("merge-tree", "--write-tree", base, order.target)
        if tree in (base_tree, run("rev-parse", order.target + "^{tree}")):
            raise AssertionError("expected a distinct merge tree")
        evidence = host.node(order, "prepare", base=base, tree=tree, expires=expires,
                             checks=[dict(name="fixture", result="pass", evidenceId=op)])
        decision = evidence["review"]["id"]
        merge = run("commit-tree", tree, "-p", base, "-p", order.target, "-m", f"{op} {serial} {decision}")
        with transaction(host.path) as db:
            db.execute("INSERT INTO authority VALUES(?,?,?)", (op, serial, json.dumps(evidence)))
            db.execute("INSERT INTO plans VALUES(?,?,?,?,?,?,?,?,?)",
                       (op, worker, 1, serial, base, order.target, tree, decision, merge))


class FinalCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.fixture = Path(tmp.name) / "prepared"
        cls.fixture.mkdir()
        prepare(cls.fixture)

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "trial"
        shutil.copytree(self.fixture, self.root)
        self.site = Guard(self.root)
        self.host = self.site.host
        with transaction(self.host.path) as db:
            self.plan = dict(self.site._plan(db, "main"))
            self.evidence = json.loads(db.execute("SELECT body FROM authority WHERE id='main'").fetchone()[0])
        self.order = Assignment("main", self.plan["head"], "integrator", 1)
        self.assertTrue(self.site.ready("main", "integrator"))

    def refs(self):
        return git(self.root, "for-each-ref", "--format=%(refname) %(objectname)")

    def blocked(self, actor="integrator"):
        before = self.refs()
        self.assertEqual(self.site.execute("main", actor), "held")
        self.assertEqual(self.refs(), before)
        self.assertEqual(self.site.query("main"), "unsubmitted")

    def move(self, topic):
        if topic:
            git(self.root, "update-ref", "refs/topics/main", self.plan["base"], self.plan["head"])
        else:
            tip = git(self.root, "rev-parse", "refs/topics/other")
            git(self.root, "update-ref", "refs/heads/main", tip, self.plan["base"])

    def withdraw(self):
        with transaction(self.host.path) as db:
            db.execute("""UPDATE authority SET body=json_set(body,'$.review.revoked',json('true'))
                          WHERE id='main'""")

    def change_plan(self, **fields):
        with transaction(self.host.path) as db:
            for key, value in fields.items():
                self.assertIn(key, self.plan)
                db.execute(f"UPDATE plans SET {key}=? WHERE operation='main'", (value,))

    def change_evidence(self, section, key, value):
        self.evidence[section][key] = value
        with transaction(self.host.path) as db:
            db.execute("UPDATE authority SET body=? WHERE id='main'", (json.dumps(self.evidence),))

    def alter_merge(self, tree, first, second):
        merge = git(self.root, "commit-tree", tree, "-p", first, "-p", second, "-m", "altered")
        self.change_plan(merge_id=merge)
        self.blocked()

    def test_wrong_tree(self):
        tree = git(self.root, "rev-parse", self.plan["head"] + "^{tree}")
        self.alter_merge(tree, self.plan["base"], self.plan["head"])

    def test_parent_order(self):
        self.alter_merge(self.plan["tree"], self.plan["head"], self.plan["base"])

    def test_decision_binding(self):
        self.change_plan(decision="stale")
        self.blocked()

    def test_repository_binding(self):
        target, = self.evidence["input"]["current"]["repositories"]
        for field in ("base", "head", "mergeTree"):
            with self.subTest(field=field):
                current = dict(self.evidence["input"]["current"], repositories=[dict(target, **{field: "0"*40})])
                self.change_evidence("input", "current", current)
                self.blocked()

    def test_actor_binding(self):
        self.change_plan(actor="successor")
        self.blocked("successor")

    def test_generation_binding(self):
        self.change_plan(generation=2)
        self.blocked()

    def test_serial_binding(self):
        self.change_plan(serial=99)
        self.blocked()

    def test_clock_rollback(self):
        with transaction(self.host.path) as db:
            db.execute("UPDATE observed SET tick=tick+300000")
        self.blocked()

    def test_expired_at_commit(self):
        expires = self.evidence["grant"]["expires"]
        with patch.object(self.host.ledger, "clock", side_effect=[now_ms(), expires]):
            self.blocked()
        with transaction(self.host.path) as db:
            self.assertEqual(db.execute("SELECT tick FROM observed").fetchone()[0], expires)
        self.blocked()  # The real wall clock is now behind the saved observation.

    def bridge_copy(self, transform):
        path = Path(self.host.bridge)
        source = path.read_text("utf8")
        for relative in ("../issuer/trial.ts", "../../unharness/review.ts", "../execute/receive.ts"):
            source = source.replace(relative, (path.parent / relative).resolve().as_uri())
        self.host.bridge = self.root / "trial-review.ts"
        self.host.bridge.write_text(transform(source), "utf8")

    def test_expired_at_issuer(self):
        self.bridge_copy(lambda s: "Date.now = () => Number.MAX_SAFE_INTEGER;\n" + s)
        self.blocked()

    def test_expired_both(self):
        with transaction(self.host.path) as db:
            for table, key in (("tickets", "operation"), ("assignments", "operation"), ("leases", "task")):
                db.execute(f"UPDATE {table} SET expires=1 WHERE {key}='main'")
        self.change_evidence("grant", "expires", 1)
        self.blocked()

    def after_review(self, change):
        node = self.host.node

        def intervene(*args, **kwargs):
            passed = node(*args, **kwargs)
            self.assertTrue(passed)
            change()
            return passed

        with patch.object(self.host, "node", side_effect=intervene) as check:
            self.blocked()
            check.assert_called_once()

    def test_plan_changed(self):
        self.after_review(lambda: self.change_plan(actor="successor"))

    def test_late_withdrawal(self):
        self.after_review(self.withdraw)

    def test_late_revocation(self):
        self.after_review(lambda: self.assertTrue(self.host.ledger.record(self.order, "revoked")))

    def test_late_generation(self):
        self.after_review(self.replace_generation)

    def test_late_contributor(self):
        node = self.host.node
        self.after_review(lambda: node(self.order, "contribute", evidence=self.evidence, role="child", actor="b"))

    def followup(self, result):
        self.assertTrue(self.host.node(self.order, "followup", evidence=self.evidence, result=result))
        self.blocked()

    def test_later_fail(self):
        self.followup("fail")

    def test_review_bundle(self):
        self.change_evidence("review", "openFindings", 1)
        self.change_evidence("grant", "action", "check")
        self.blocked()

    def test_later_pass(self):
        self.followup("pass")

    def test_findings(self):
        self.change_evidence("review", "openFindings", 1)
        self.blocked()

    def test_grant_decision(self):
        self.change_evidence("grant", "decision", "wrong")
        self.blocked()

    def test_action(self):
        self.change_evidence("grant", "action", "check")
        self.blocked()

    def test_revoked_type(self):
        self.change_evidence("grant", "revoked", 0)
        self.blocked()

    def test_revision(self):
        self.change_evidence("grant", "revision", "stale")
        self.blocked()

    def test_epoch(self):
        for key in ("run", "machine"):
            self.evidence["input"][key]["assignmentEpoch"] = 2
        self.change_evidence("input", "run", self.evidence["input"]["run"])
        with transaction(self.host.path) as db:
            db.execute("UPDATE decisions SET body=json_set(body,'$.run.assignmentEpoch',2) WHERE id=?",
                       (self.plan["decision"],))
        self.blocked()

    def test_coauthor(self):
        self.host.node(self.order, "contribute", evidence=self.evidence, role="coauthor", actor="b-alt")
        self.blocked()

    def test_child(self):
        self.host.node(self.order, "contribute", evidence=self.evidence, role="child", actor="b")
        self.blocked()

    def test_withdrawal_is_local(self):
        self.withdraw()
        self.blocked()
        self.assertEqual(self.site.execute("other", "backup"), "received")
        self.assertEqual(self.site.query("other"), "received")
        self.assertEqual(self.site.query("main"), "unsubmitted")

    def test_target_changed(self):
        self.move(True)
        self.blocked()

    def test_unreviewed_merge(self):
        with transaction(self.host.path) as db:
            db.execute("UPDATE plans SET merge_id=head WHERE operation='main'")
        self.blocked()

    def test_failed_check(self):
        with transaction(self.host.path) as db:
            db.execute("""UPDATE authority SET body=json_set(body,'$.input.machine.checks[0].result','fail')
                          WHERE id='main'""")
        self.blocked()

    def test_base_advanced(self):
        self.move(False)
        self.blocked()

    def test_grant_revoked(self):
        self.assertTrue(self.host.ledger.record(self.order, "revoked"))
        self.blocked()

    def replace_generation(self):
        self.assertEqual(self.host.desk.stop("main", 1), 1)
        expires = self.evidence["grant"]["expires"]
        self.assertEqual(self.host.desk.reserve("next", "main", "successor", self.order.target,
                                               expires, 1), ("reserved_once", 2))

    def test_generation_changed(self):
        self.replace_generation()
        self.blocked()

    def test_unavailable(self):
        with transaction(self.host.path) as db:
            db.execute("ALTER TABLE decisions RENAME TO offline")
        self.blocked()
        with transaction(self.host.path) as db:
            db.execute("ALTER TABLE offline RENAME TO decisions")
        self.assertEqual(self.site.execute("main", "integrator"), "received")

    def test_slow_review_other(self):
        node = self.host.node

        def slow(ticket, *args, **kwargs):
            if ticket.operation == "main":
                self.assertTrue(self.site.ready("other", "backup"))
                self.assertEqual(self.site.query("other"), "unsubmitted")
                self.assertEqual(self.site.execute("other", "backup"), "received")
                raise subprocess.TimeoutExpired("slow", 4)
            return node(ticket, *args, **kwargs)

        with patch.object(self.host, "node", side_effect=slow):
            self.assertEqual(self.site.execute("main", "integrator"), "held")
        self.assertEqual(self.site.query("other"), "received")

    def test_other_between_transactions(self):
        node = self.host.node
        with closing(sqlite3.connect(self.host.path)) as blocker:
            def compete(*args, **kwargs):
                result = node(*args, **kwargs)
                blocker.execute("BEGIN IMMEDIATE")
                return result

            with patch.object(self.host, "node", side_effect=compete):
                self.assertEqual(self.site.execute("other", "backup"), "held")
                self.assertTrue(blocker.in_transaction)
        again = Guard(self.root)
        self.assertEqual(again.query("other"), "unsubmitted")
        self.assertEqual(again.execute("other", "backup"), "received")

    def test_busy_before_start(self):
        with closing(sqlite3.connect(self.host.path)) as blocker:
            blocker.execute("BEGIN IMMEDIATE")
            self.assertFalse(self.site.ready("other", "backup"))
            self.assertEqual(self.site.query("other"), "held")
            self.assertEqual(self.site.execute("other", "backup"), "held")
        self.assertEqual(self.site.query("other"), "unsubmitted")
        self.assertEqual(self.site.execute("other", "backup"), "received")

    def test_same_operation_during_review(self):
        node = self.host.node

        def compete(*args, **kwargs):
            result = node(*args, **kwargs)
            with patch.object(self.host, "node", node):
                self.assertEqual(self.site.execute("main", "integrator"), "received")
            return result

        with patch.object(self.host, "node", side_effect=compete), patch.object(
                self.site, "_deliver", wraps=self.site._deliver) as send:
            self.assertEqual(self.site.execute("main", "integrator"), "query")
            send.assert_called_once()
        self.assertEqual(self.site.query("main"), "received")

    def test_receipt_prefix(self):
        git(self.root, "update-ref", "refs/receipts/main/sub", self.plan["base"], "")
        self.assertEqual(self.site.query("main"), "unsubmitted")

    def test_observed_on_receipt(self):
        with transaction(self.host.path) as db:
            before = db.execute("SELECT tick FROM observed").fetchone()[0]
        self.assertEqual(self.site.execute("main", "integrator"), "received")
        with transaction(self.host.path) as db:
            self.assertGreater(db.execute("SELECT tick FROM observed").fetchone()[0], before)

    def test_observed(self):
        def tick():
            with transaction(self.host.path) as db:
                return db.execute("SELECT tick FROM observed").fetchone()[0]

        before = tick()
        self.assertTrue(self.site.ready("main", "integrator"))
        after = tick()
        self.assertGreater(after, before)
        self.withdraw()
        self.blocked()
        self.assertGreater(tick(), after)

    def test_read_timeout(self):
        with patch.object(self.host, "node", side_effect=subprocess.TimeoutExpired("read", 1)):
            self.blocked()
        self.assertEqual(self.site.execute("main", "integrator"), "received")

    def test_no_receipt_after_interruption(self):
        before = self.refs()
        with patch.object(self.site, "_deliver", side_effect=subprocess.TimeoutExpired("write", 1)):
            self.assertEqual(self.site.execute("main", "integrator"), "unknown")
        again = Guard(self.root)
        self.assertEqual(again.query("main"), "unknown")
        self.assertEqual(again.execute("main", "integrator"), "query")
        self.assertEqual(self.refs(), before)

    def test_wrong_peer(self):
        before = self.refs()
        for peer in ("a", "b", "coordinator"):
            self.assertEqual(self.site.execute("main", peer), "held")
        self.assertEqual(self.refs(), before)
        self.assertEqual(self.site.execute("main", "integrator"), "received")

    def test_lost_response_and_rollback(self):
        deliver = self.site._deliver

        def lost(plan):
            deliver(plan)
            raise subprocess.TimeoutExpired("lost reply", 1)

        with patch.object(self.site, "_deliver", side_effect=lost) as send:
            self.assertEqual(self.site.execute("main", "integrator"), "unknown")
            again = Guard(self.root)
            self.assertEqual(again._refs("main")[0], self.plan["merge_id"])
            self.assertEqual(again.query("main"), "received")
            self.assertEqual(again.execute("main", "integrator"), "query")
            send.assert_called_once()
        self.assertEqual(git(self.root, "for-each-ref", "--format=%(objectname)", "refs/receipts"),
                         self.plan["merge_id"])
        git(self.root, "update-ref", "refs/heads/main", self.plan["base"], self.plan["merge_id"])
        self.assertEqual(again.query("main"), "received")
        self.assertEqual(again.execute("main", "integrator"), "query")
        self.assertEqual(again._refs("main")[0], self.plan["base"])

    def test_existing_receipt_fences_publication(self):
        git(self.root, "update-ref", "refs/receipts/main", self.plan["base"], "")
        before = self.refs()
        self.assertEqual(self.site.execute("main", "integrator"), "unknown")
        self.assertEqual(self.site.query("main"), "unknown")
        self.assertEqual(self.refs(), before)

    def race(self, topic):
        deliver = self.site._deliver
        snapshots = []

        def advance(plan):
            self.move(topic)
            snapshots.append(self.refs())
            deliver(plan)

        with patch.object(self.site, "_deliver", side_effect=advance):
            state = self.site.execute("main", "integrator")
        self.assertEqual(len(snapshots), 1)
        self.assertEqual(self.refs(), snapshots[0])
        self.assertEqual(state, "unknown")
        self.assertEqual(self.site.query("main"), "unknown")
        self.assertEqual(self.site.execute("main", "integrator"), "query")

    def test_target_after_read(self):
        self.race(True)

    def test_base_after_read(self):
        self.race(False)

    def test_local_withdrawal_cannot_interleave(self):
        deliver = self.site._deliver

        def compete(plan):
            with closing(sqlite3.connect(self.host.path, timeout=0)) as db:
                with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                    db.execute("BEGIN IMMEDIATE")
            deliver(plan)

        with patch.object(self.site, "_deliver", side_effect=compete):
            self.assertEqual(self.site.execute("main", "integrator"), "received")
        self.withdraw()
        self.assertEqual(self.site.query("main"), "received")


if __name__ == "__main__":
    unittest.main()
