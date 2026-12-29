"""Optional concurrency test. concurrent retries by separate local processes, simulated peers."""
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from multiprocessing import get_context
import os
from pathlib import Path
import sys
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "unharness"))
from allowance import Ledger, Reading
from gui_relay import Peer, Session, Supervisor, Transfer
from runtime import transaction
import test_gui_relay
from test_gui_relay import BRIEF, WEEK, candidate, task_for

AUTHORS = (("claude", "claude"),)
TASK = task_for("process-review", "review", "retained-B")


def init_contender(path, gate):
    global host, ready
    ready = gate
    host = Supervisor(Ledger(path), TASK.tenant, TASK.contract, TASK.project,
                      verify=lambda job: job["target"] == TASK.target, clock=lambda: 11)


def contend(stage, run):
    op = TASK.operation
    worker = Session(host, Peer("ag", 1))
    ready.wait()
    if stage == "start":
        result = worker.start(op, 2, TASK.target, BRIEF.question)
    elif stage == "report":
        result = worker.report(op, 2, run, "pass", "proof-B")
    elif stage == "confirm":
        result = host.confirm(op, 2, target=TASK.target, run=run, evidence="proof-B",
                              actuals={replace(WEEK, source="ag"): 2}, decision="pass",
                              observed=("ag", "gemini"), contributors=AUTHORS, blind=True)
    elif stage == "receive":
        result = Session(host, Peer("claude", 1)).receive(op, 2, run, "proof-B")
    else:
        raise ValueError("unknown stage")
    return os.getpid(), result


class IndependentConnections(unittest.TestCase):
    def test_one_start_submission_decision_receipt_and_charge_after_handoff(self):
        fixture = test_gui_relay.Relay()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        owner = fixture.ui["claude"]
        for actor, switch in (("codex", None), ("ag", Transfer(1, "limit", "no-start", BRIEF.remaining))):
            fixture.host.schedule(owner.peer, BRIEF, TASK, [candidate(actor, TASK)],
                                  contributors=AUTHORS, switch=switch)
            ui = fixture.ui[actor]
            notice, = [n for n in ui.listen() if n["kind"] == "request"]
            ui.ack(notice["seq"])
            if actor == "codex":
                fixture.host.ledger.observe(replace(WEEK, source=actor), Reading(11, 650, 0, blocked=True))
                with self.assertRaisesRegex(ValueError, "not ready"):
                    ui.start(TASK.operation, 1, TASK.target, BRIEF.question)

        ctx, count = get_context("spawn"), 5
        with ProcessPoolExecutor(count, mp_context=ctx, initializer=init_contender,
                                 initargs=(fixture.path, ctx.Barrier(count, timeout=30))) as pool:
            def race(stage, run=None):
                futures = [pool.submit(contend, stage, run) for _ in range(count)]
                pids, replies = zip(*(f.result(timeout=45) for f in futures))
                self.assertEqual(len(set(pids)), count)
                return replies

            attempts = race("start")
            self.assertEqual(sum(a["start"] for a in attempts), 1)
            run, = {a["run"] for a in attempts}
            for stage, state in (("report", "submitted"), ("confirm", "confirmed"), ("receive", "pass")):
                self.assertEqual(set(race(stage, run)), {state})
            self.assertEqual(set(race("confirm", run)), {"received"})

        self.assertEqual(fixture.reopen().status(TASK.operation)["phase"], "received")
        with transaction(fixture.path) as db:
            events = dict(db.execute("""SELECT kind, COUNT(*) FROM gui_mail
                WHERE operation=? AND generation=2 GROUP BY kind""", (TASK.operation,)))
            self.assertEqual([events.get(k) for k in ("result", "decision", "received")], [1, 1, 1])
            usage = db.execute("""SELECT generation,actual,settled IS NOT NULL FROM gui_jobs
                JOIN portions ON booking=op WHERE operation=? ORDER BY generation""", (TASK.operation,))
            self.assertEqual([tuple(row) for row in usage], [(1, 0, 1), (2, 2, 1)])
