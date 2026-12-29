"""Trusted single-project rehearsal on a disposable ledger. No external delivery."""
from dataclasses import asdict
from contextlib import closing
import sqlite3
import json
from pathlib import Path
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "experiments/recover")]
import next_work
from recover import Assignment, Ledger, count, current, transaction


class Host:
    def __init__(self, path, desk, bridge):
        self.path, self.bridge = path, bridge
        self.desk = desk(path, next_work)
        self.ledger = Ledger(path)
        with closing(sqlite3.connect(path)) as db:
            db.executescript("BEGIN IMMEDIATE;\n" + (HERE / "host.sql").read_text("utf8") + "\nCOMMIT;")

    def issue(self, a, expires):
        """The trusted host assigns the serial. A retry never refreshes a ticket."""
        if not count(expires):
            raise ValueError("invalid expiry")
        with transaction(self.path) as db:
            row = db.execute("SELECT * FROM tickets WHERE operation=? ORDER BY serial DESC LIMIT 1",
                             (a.operation,)).fetchone()
            if row and row["generation"] >= a.generation:
                if (row["generation"],row["target"],row["worker"],row["expires"]) != (
                        a.generation,a.target,a.worker,expires):
                    raise ValueError("stale or conflicting assignment")
                return row["serial"]
            if a.generation != (row["generation"] if row else 0) + 1:
                raise ValueError("generation gap")
            if row:
                live, assignment, _ = current(db, a.operation)
                if live != a or assignment["expires"] != expires:
                    raise ValueError("successor not issued by recovery")
            board = db.execute("""SELECT version,g.value FROM board,json_each(snapshot,'$[1]') g
                                  WHERE g.key=?""", (a.operation,)).fetchone()
            if not board:
                raise ValueError("no delegation")
            grant = json.loads(board[1])
            if (grant["target"] != a.target or grant["paths"] != [a.operation]
                    or not 0 < expires <= grant["until"]):
                raise ValueError("outside delegation")
            return db.execute("""INSERT INTO tickets(operation,generation,target,worker,expires,board_version,policy)
                                 VALUES(?,?,?,?,?,?,?)""",
                              (a.operation,a.generation,a.target,a.worker,expires,*board)).lastrowid

    def ticket(self, operation):
        with transaction(self.path) as db:
            row = db.execute("SELECT * FROM tickets WHERE operation=? ORDER BY serial DESC LIMIT 1",
                             (operation,)).fetchone()
            return dict(row)

    def reserve(self, operation):
        t = self.ticket(operation)
        a = Assignment(operation,t["target"],t["worker"],t["generation"])
        request = str(t["serial"])
        state, gen = self.desk.reserve(request,operation,a.worker,a.target,t["expires"],a.generation-1)
        if gen != a.generation or state not in ("reserved_once","replay"):
            raise ValueError(state)
        return a

    def recover(self, a):
        t = self.ticket(a.operation)
        if (t["generation"],t["worker"],t["target"]) != (a.generation,a.worker,a.target):
            raise ValueError("stale assignment")
        if self.ledger.check(a.operation).assignment is None:
            self.ledger.register(a,t["expires"])
        if not self.ledger.publish(a,"ready",revision=t["serial"]):
            raise ValueError("recovery refused")

    def offer_successor(self, a, worker, until):
        with transaction(self.path) as db:
            live, row, _ = current(db,a.operation)
            if live != a:
                return False
            revision = row["revision"]+1
        return self.ledger.publish(a,"ready",worker,until,revision=revision)

    def node(self, a, action, **args):
        req = dict(file=str(self.path),assignment=asdict(a),action=action,**args)
        result = subprocess.check_output(["node","--disable-warning=ExperimentalWarning",self.bridge],
                                         input=json.dumps(req).encode(),timeout=20)
        return json.loads(result)

    def prepare(self, a):
        t = self.ticket(a.operation)
        if (t["generation"],t["worker"],t["target"]) != (a.generation,a.worker,a.target):
            raise ValueError("stale assignment")
        with transaction(self.path) as db:
            prior = db.execute("SELECT body FROM authority WHERE id=? AND version=?",
                               (a.operation,t["serial"])).fetchone()
        if prior:
            grant = json.loads(prior[0])["grant"]
            return {key:grant[key] for key in ("operation","actor","generation","revision","decision","action")}
        data = self.node(a,"prepare",expires=t["expires"])
        status = self.node(a,"publish",version=t["serial"],evidence=data["evidence"])
        if status not in ("published","unchanged"):
            raise ValueError(status)
        return data["order"]

    def receive(self, a, order):
        return self.node(a, "receive", order=order)

    def check(self, operation):
        with transaction(self.path) as db:
            return db.execute("""SELECT serial FROM eligible WHERE operation=? AND tick<expires
                                 AND tick>=(SELECT tick FROM observed)""", (operation,)).fetchone() is not None

    def receipt(self, operation):
        """Internal reconciliation only. No history is returned to an agent."""
        result = self.ledger.check(operation)
        if result.state != "received":
            return None
        with transaction(self.path) as db:
            match = db.execute("""SELECT execution_id FROM recovery_ids JOIN receipts USING(operation)
                                  WHERE operation=? AND fact=? AND execution_id=receipts.id""",
                               (operation,result.receipt)).fetchone()
            if not match:
                raise ValueError("receipt mismatch")
            return match[0]
