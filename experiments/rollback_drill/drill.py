"""Single-host rehearsal. A merge is only an append in a temporary database."""
from dataclasses import dataclass
from pathlib import Path
import subprocess
import sys
import json

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parents[1]), str(HERE.parents[1] / "tools")]
from experiments.independent.pr_trial import evidence, fallback, replay, scenarios
from experiments.recover.recover import Assignment, Ledger, transaction
from next_work import select


@dataclass(frozen=True)
class Health:
    parent: bool = True
    quota: int = 1
    authorized: bool = True
    slots: int = 4  # check lanes after reserving UI and review


@dataclass(frozen=True)
class Hold:
    task: str
    reason: str
    owner: str
    resume: str


REPAIRS = {
    "drop": ("integrator", "Rebuild and check B without A"),
    "limit": ("reviewer", "Confirm current review allowance"),
    "revoked": ("grantor", "Confirm a live merge grant"),
    "load": ("runner", "Confirm capacity for all assigned lanes"),
}


def fixtures():
    plans = scenarios(6, "drill")
    independent = dict(plans["fixed"], prs=[plans["fixed"]["prs"][2]])
    ahead, fixed, drop, solo = replay([plans["combined"], plans["fixed"], plans["drop"], independent])

    def task(row, name):
        trial, = [t for t in row["trials"] if t["members"] == [name] and not t["discarded"]]
        return trial

    return dict(ahead=task(ahead, "B"), fixed=task(fixed, "B"),
                rebased=task(drop, "B"), independent=task(solo, "C"))


class Drill:
    def __init__(self, folder, trials):
        self.db, self.issuer = folder / "effects.db", folder / "reviews.db"
        self.host = Ledger(self.db, clock=lambda: 10)
        self.trials = trials
        with transaction(self.db) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS merges(
                operation TEXT PRIMARY KEY, target TEXT, run TEXT, decision TEXT UNIQUE)""")
            db.execute("CREATE TABLE IF NOT EXISTS policy(id INTEGER PRIMARY KEY, plan TEXT)")
            db.execute("INSERT OR IGNORE INTO policy VALUES(1,'fixed')")
            db.execute("CREATE TABLE IF NOT EXISTS dropped(id INTEGER PRIMARY KEY)")
            self._load(db.execute("SELECT plan FROM policy").fetchone()[0])

    def _load(self, plan):
        self.plan = plan
        self.target = {"B": self.trials[plan], "C": self.trials["independent"]}
        self.layout = self.target["B"]["layout"]

    def _sync(self, health=None, plan=None):
        with transaction(self.db) as db:
            current = db.execute("SELECT plan FROM policy WHERE id=1").fetchone()[0]
            if current == "rebased" or (health and not health.parent):
                db.execute("INSERT OR IGNORE INTO dropped VALUES(1)")
            dropped = bool(db.execute("SELECT 1 FROM dropped").fetchone())
            if plan:
                if dropped:
                    plan = "rebased" if plan != "ahead" else current
                db.execute("UPDATE policy SET plan=? WHERE id=1", (plan,))
            self._load(plan or current)
            return dropped

    def prefetch(self):
        self._sync(plan="ahead")

    def rollback(self, health):
        plan = "fixed" if health.parent else "rebased"
        restored = fallback(self.target["B"], 6)
        if self.trials[plan]["layout"] != restored["fixed"] or restored["lookahead"]:
            raise ValueError("not the fixed allocation")
        self._sync(health, plan)

    def accepts(self, report):
        return evidence(self.target["B"], observed=report, layout=self.layout)["status"] == "observed"

    def records(self):
        with transaction(self.db) as db:
            return [tuple(row) for row in db.execute("""SELECT m.*,f.id FROM merges m
                LEFT JOIN facts f ON f.operation=m.operation AND f.kind='received'
                ORDER BY m.operation""")]

    def cycle(self, health, lose_reply=None):
        # C runs on a separate base, reviewer allowance, grant and machine.
        current = self.trials["rebased" if self._sync(health) else "fixed"]
        required = len(self.trials["fixed"]["layout"])
        if self.plan == "ahead":
            required += len(self.layout)
        observed = {
            "drop": (current["base"], True),
            "limit": ("review", health.quota > 0),
            "revoked": ("grant", health.authorized),
            "load": ("capacity", health.slots >= required),
        }
        board = dict(workers=["main", "other"], tasks=[], observed={
            k: dict(version=v, reviewed=ok) for k, (v, ok) in observed.items()})
        merged = {r[0]: r for r in self.records()}
        for task, worker in zip(("B", "C"), board["workers"]):
            if task in merged:
                # A committed merge is evidence, never a request to execute again.
                if merged[task][-1] is None:
                    order = Assignment(task, merged[task][1], worker, 1)
                    if task == "B" and not health.authorized:
                        self.host.record(order, "revoked")
                    self._receive(order)
                continue
            sources = {} if task == "C" else dict(drop=self.target["B"]["base"],
                                                   limit="review", revoked="grant", load="capacity")
            board["tasks"].append(dict(id=task, title=task, state="open", owners=[worker],
                                       priority=1, registered="2026-12-01T00:00:00Z", sources=sources))
        selection = select(board)
        holds = []
        for task, reasons in selection["excluded"].items():
            for reason in reasons:
                # Only the base can change version. Its detail includes both hashes.
                key = "drop" if reason["reason"] == "source-changed" else reason["detail"]
                holds.append(Hold(task, key, *REPAIRS[key]))
        for worker, task in selection["assigned"].items():
            trial = self.target[task]
            try:
                valid = (trial.get("verdict") == "pass" and trial.get("reviewer")
                         and evidence(trial)["status"] == "observed")
            except (KeyError, ValueError, TypeError):
                valid = False
            if not valid:
                holds.append(Hold(task, "trial", "runner", "Repeat all checks and review"))
                continue
            try:
                result = subprocess.run(["node", str(HERE / "review.ts"), str(self.issuer)],
                                        input=json.dumps(trial), capture_output=True, text=True, timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                result = None
            if not result or result.returncode or not result.stdout.strip():
                holds.append(Hold(task, "review", "reviewer", "Recheck the independent decision"))
                continue
            order = Assignment(task, trial["revision"], worker, 1)
            self.host.register(order, expires=100)
            if not self.host.record(order, "started"):
                raise ValueError("unexpected start")
            with transaction(self.db) as db:
                db.execute("INSERT INTO merges VALUES(?,?,?,?)",
                           (task, order.target, trial["runId"], result.stdout.strip()))
            if task != lose_reply:
                self._receive(order)
        return holds

    def _receive(self, order):
        if not self.host.record(order, "received") or self.host.check(order.operation).state != "received":
            raise ValueError("unconfirmed receipt")
