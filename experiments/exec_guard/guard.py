"""A single trusted fixture host. Git, not the local approval, records delivery."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))
from experiments.authority.host import Assignment, Host, transaction
from experiments.reserve.reserve import Desk
from experiments.rollback_abort.abort import git


class Guard:
    def __init__(self, root):
        self.root = root
        self.host = Host(root / "host.db", Desk, HERE / "review.ts")

    def _plan(self, db, operation):
        return db.execute("SELECT * FROM plans WHERE operation=?", (operation,)).fetchone()

    def _intent(self, operation):
        # Survives rollback of the final SQLite transaction and process restart.
        return self.root / ("intent-" + operation.encode().hex())

    def _snapshot(self, db, plan):
        row = db.execute("SELECT body FROM authority WHERE id=? AND version=?",
                         (plan["operation"], plan["serial"])).fetchone()
        if not row:
            return None
        current = json.loads(row[0])["input"]["current"]
        scope = json.dumps([current[k] for k in ("tenantId", "projectId", "contractId", "requestId")],
                           ensure_ascii=False, separators=(",", ":"))
        # issuer appends decisions and contributors. Compare only this scope.
        head = db.execute("SELECT seq,id,body FROM decisions WHERE scope=? ORDER BY seq DESC LIMIT 1",
                          (scope,)).fetchone()
        writers = db.execute("SELECT rowid,* FROM writers WHERE scope=? ORDER BY rowid", (scope,)).fetchall()
        return row[0], head, writers

    def _authorized(self, plan, snapshot):
        evidence = json.loads(snapshot[0])
        target, = evidence["input"]["current"]["repositories"]
        if (target["base"], target["head"], target["mergeTree"], evidence["review"]["id"]) != (
                plan["base"], plan["head"], plan["tree"], plan["decision"]):
            return False
        ticket = Assignment(plan["operation"], plan["head"], plan["actor"], plan["generation"])
        return self.host.node(ticket, "check", evidence=evidence) is True

    def _eligible(self, db, plan, now):
        return db.execute("""SELECT 1 FROM eligible WHERE operation=:operation AND serial=:serial
            AND worker=:actor AND target=:head AND generation=:generation AND :now<expires""",
            dict(plan, now=now)).fetchone() is not None

    def _refs(self, op):
        return git(self.root, "rev-parse", "refs/heads/" + op, "refs/topics/" + op).splitlines()

    def _check(self, plan, snapshot):
        if self._refs(plan["operation"]) != [plan["base"], plan["head"]]:
            return False
        shape = git(self.root, "show", "-s", "--format=%T %P", plan["merge_id"])
        return shape.split() == [plan["tree"], plan["base"], plan["head"]] and self._authorized(plan, snapshot)

    def ready(self, operation, peer):
        return self._attempt(operation, peer, False) == "ready"

    def _deliver(self, plan):
        op = plan["operation"]
        git(self.root, "update-ref", "--no-deref", "--stdin", data=(
            f"verify refs/topics/{op} {plan['head']}\n"
            f"update refs/heads/{op} {plan['merge_id']} {plan['base']}\n"
            f"create refs/receipts/{op} {plan['merge_id']}\n"))

    def query(self, operation):
        """Host reconciliation only. Never submits a write, even when no receipt is visible."""
        try:
            ref = "refs/receipts/" + operation
            lines = git(self.root, "for-each-ref", "--format=%(refname) %(objectname)", ref)
            receipt = dict(line.split() for line in lines.splitlines()).get(ref)
            with transaction(self.host.path) as db:
                plan = self._plan(db, operation)
                if not plan:
                    return "unknown"
                if receipt:
                    return "received" if receipt == plan["merge_id"] else "unknown"
                return "unknown" if self._intent(operation).exists() else "unsubmitted"
        except sqlite3.OperationalError as exc:
            code = getattr(exc, "sqlite_errorcode", 0) & 255
            return "held" if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) else "unknown"
        except (sqlite3.Error, OSError, subprocess.SubprocessError):
            return "unknown"

    def execute(self, operation, peer):
        return self._attempt(operation, peer, True)

    def _attempt(self, operation, peer, submit):
        sending = False
        try:
            with transaction(self.host.path) as db:
                plan = self._plan(db, operation)
                if not plan or plan["actor"] != peer:
                    return "held"
                intent = self._intent(operation)
                if intent.exists():
                    return "query"
                if self.host.ledger._time(db) is None:
                    return "held"
                snapshot = self._snapshot(db, plan)

            # External reads never own the SQLite writer lock.
            try:
                passed = snapshot is not None and self._check(plan, snapshot)
            except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
                passed = False  # Still observe the host clock on return.
            with transaction(self.host.path) as db:
                if intent.exists():
                    return "query"
                unchanged = passed and self._plan(db, operation) == plan and self._snapshot(db, plan) == snapshot
                now = self.host.ledger._time(db)
                if not unchanged or now is None or not self._eligible(db, plan, now):
                    return "held"
                if not submit:
                    return "ready"
                intent.touch(exist_ok=False)
                sending = True
                self._deliver(plan)
            return "received"
        except (sqlite3.Error, OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
            return "unknown" if sending else "held"
