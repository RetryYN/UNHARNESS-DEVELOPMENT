"""Local recovery replay. Real SQLite placement, synthetic peers and usage. No GUI or CI edits."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from time import perf_counter_ns
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "unharness"))
from allowance import Ledger, Policy, Reading
from gui_relay import Peer, Session, Supervisor, Transfer
from runtime import transaction
from test_gui_relay import BRIEF, WEEK, candidate, task_for


def _rejected(call, reason):
    try:
        call()
    except ValueError as exc:
        if str(exc) == reason:
            return
        raise
    raise AssertionError(f"unexpectedly permitted: {reason}")


def reports_match(trial, lanes):
    """Verify the synthetic executor's receipts against the preassigned slots."""
    run, reports = trial.get("runId"), trial.get("checks")
    if (type(run) is not str or not run.strip() or not isinstance(lanes, list) or not lanes
            or not all(isinstance(lane, list) for lane in lanes)
            or trial.get("layout") != lanes or not isinstance(reports, list)):
        return False
    expected = [(i, name, f"{run}-lane-{i}-check-{j}")
                for i, lane in enumerate(lanes) for j, name in enumerate(lane)]
    return (all(isinstance(c, dict) and type(c.get("lane")) is int for c in reports)
            and [(c["lane"], c.get("name"), c.get("evidenceId")) for c in reports] == expected)


def recover(trial, audit, allocation):
    """Use a single synthetic PR from pr_replay, with the observer's CI evidence."""
    if (trial["discarded"] or trial["verdict"] != "pass" or audit["status"] != "observed"
            or audit["batch"]["tree"] != trial["tree"] or audit["batch"]["attempt"] != trial["runId"]
            or audit["batch"]["suite"] != trial["revision"] or audit["required"] != trial["required"]):
        raise ValueError("unverified check set")
    reports = trial["checks"]
    proofs = [c.get("evidenceId") for c in reports]
    if (not proofs or audit["reports"] != reports
            or Counter((c["name"], c["result"]) for c in reports) != Counter(audit["observed"])
            or Counter(c["name"] for c in reports if c["result"] == "pass") != Counter(audit["required"])):
        raise ValueError("changed check evidence")
    if (allocation["revision"] != trial["revision"] or not allocation["fixed"]
            or Counter(c for lane in allocation["fixed"] for c in lane) != Counter(audit["required"])
            or allocation["slots"] not in (5, 6, 9) or len(allocation["fixed"]) > allocation["slots"] - 2
            or not allocation.get("attempt") or trial.get("attempt") != allocation["attempt"]
            or not reports_match(trial, allocation["fixed"])
            or allocation["lookahead"] != 0):
        raise ValueError("unconfirmed fallback")
    # Synthetic identities are bound before offering the review. Never infer an actual
    # model from an extension label in a live session.
    actors = {"codex": "codex", "claude": "claude", "gemini": "ag"}
    if not trial["writers"] or not set(trial["writers"] + trial["eligible"]) <= actors.keys():
        return {"state": "waiting", "reason": "unknown-family"}
    authors = tuple((actors[f], f) for f in trial["writers"])
    eligible = [f for f in trial["eligible"] if f not in trial["writers"]]
    if len(set(eligible)) < 2:
        return {"state": "waiting", "reason": "no-independent-replacement"}
    first, second = (actors[f] for f in eligible[:2])
    sender = authors[0][0]
    op, target = "pr-review", trial["revision"]
    task = task_for(op, "review", target)
    brief = replace(BRIEF, request="pr-replay", reference=trial["tree"], remaining="audit",
                    evidence=tuple(proofs))
    with TemporaryDirectory() as temp:
        dbpath = Path(temp) / "ledger.sqlite"
        exits = (False, False)

        def verified(job):
            if job["target"] != target:
                return False
            # The observer has to account for the owner and its children before settlement.
            return job["phase"] != "submitted" or all(exits)

        def reopen():
            return Supervisor(Ledger(dbpath), task.tenant, task.contract, task.project,
                              verify=verified, clock=lambda: 11)
        host = reopen()
        for family, actor in actors.items():
            window = replace(WEEK, source=actor)
            host.ledger.configure(window, Policy(cap=60, protect=True))
            host.ledger.observe(window, Reading(1, 650, 60))
            host.bind(Peer(actor, 1), candidate(actor, task).route, family, 610)

        def session(actor):
            return Session(host, Peer(actor, 1))

        def offer(actor, switch=None):
            return host.schedule(Peer(sender, 1), brief, task, [candidate(actor, task)],
                                 switch=switch, contributors=authors)

        def acknowledge(actor):
            notice, = (n for n in session(actor).listen() if n["kind"] == "request")
            session(actor).ack(notice["seq"])

        def begin(actor, generation):
            return session(actor).start(op, generation, target, brief.question)

        offer(first)
        acknowledge(first)
        host.ledger.observe(replace(WEEK, source=first), Reading(11, 650, 0, blocked=True))
        _rejected(lambda: begin(first, 1), "not ready")
        # Only the first, not-yet-started generation can be transferred.
        offer(second, Transfer(1, "limit", "no-start", brief.remaining, brief.evidence))
        acknowledge(second)
        # Contend at the actual database boundary, not by copying a cached response.
        count = allocation["slots"]
        gate = Barrier(count, timeout=15)

        def contend(_):
            gate.wait()
            then = perf_counter_ns()
            attempt = begin(second, 2)
            return attempt, round((perf_counter_ns() - then) / 1e6, 3)

        with ThreadPoolExecutor(count) as pool:
            attempts = list(pool.map(contend, range(count)))
        starts = sum(result["start"] for result, _ in attempts)
        runs = {result["run"] for result, _ in attempts}
        if starts != 1 or len(runs) != 1:
            raise AssertionError("duplicate review start")
        run, = runs
        host = reopen()
        again = begin(second, 2)
        if again["start"] or run != again["run"]:
            raise AssertionError("restarted after an uncertain acknowledgement")
        _rejected(lambda: session(first).report(op, 1, "old", "pass", "late"), "superseded assignment")
        # A missing parent OR child exit observation cannot free the new reservation.
        window = replace(WEEK, source=second)
        identity = (second, eligible[1])
        report = "observed-" + trial["tree"]
        worker = session(second)
        worker.report(op, 2, run, "pass", report)
        def confirm():
            return host.confirm(op, 2, target=target, run=run, evidence=report, actuals={window: 2},
                                decision="pass", observed=identity, contributors=authors, blind=True)

        for exits in ((False, True), (True, False)):
            _rejected(confirm, "changed evidence or authority")
            _rejected(lambda: offer(first, Transfer(2, "stopped", "unknown", "later")), "reconcile first")
            with transaction(dbpath) as db:
                unsettled, = db.execute("SELECT COUNT(*) FROM portions WHERE settled IS NULL").fetchone()
            if unsettled != 1:
                raise AssertionError("released reservation with unknown exit")
        exits = (True, True)
        _rejected(lambda: worker.report(op, 2, run, "fail", "changed"), "changed submission")
        _rejected(lambda: session(sender).receive(op, 2, run, report), "unconfirmed result")
        for _ in range(2):
            confirm()
            session(sender).receive(op, 2, run, report)
            host = reopen()

        with transaction(dbpath) as db:
            receipts, = db.execute(
                "SELECT COUNT(*) FROM gui_mail WHERE operation=? AND kind='received'", (op,)).fetchone()
            usage = list(db.execute(
                "SELECT generation,actual,settled FROM gui_jobs JOIN portions ON booking=op "
                "WHERE operation=? ORDER BY generation", (op,)))
        if receipts != 1 or [(g, n, bool(t)) for g, n, t in usage] != [(1, 0, True), (2, 2, True)]:
            raise AssertionError("wrong receipt or settlement")
        return dict(state="received", revision=target, actors=[first, second], operation=op,
                    starts=starts, receipts=receipts, start_request_ms=[ms for _, ms in attempts],
                    reservations=len(usage), unused=sum(n == 0 for _, n, _ in usage),
                    charged=sum(n > 0 for _, n, _ in usage), simulated_units=sum(n for _, n, _ in usage))
