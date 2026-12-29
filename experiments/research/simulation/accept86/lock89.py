"""89. Predict bounded retries against one existing SQLite writer.

Repository root, Python 3.12 standard library. Save the prediction before observing.
    x=experiments/research/simulation/accept86/lock89.py
    python3 -BS "$x" forecast > lock-pred.json
    sha256sum "$x" lock-pred.json
    python3 -BS "$x" observe > lock-obs.json
    python3 -BS "$x" score lock-pred.json lock-obs.json

At B's first BEGIN IMMEDIATE, A has H ms of planned occupancy remaining.
A starts commit at H. SQLite busy_timeout is zero, so B checks at nominal
times 0, P, ..., R*P. Only SQLITE_BUSY on BEGIN permits another attempt.
The model treats release exactly at a check as available. In reality commit
and wakeups take time. The observer gets only the operation sheet and reads
back committed IDs. Elapsed time runs from first BEGIN to last BEGIN return,
including sleeps, excluding B's insert/commit and waiting for A after a failure.
All cases count once. No extrapolation to unknown release times or queues.
"""
from datetime import datetime, timezone
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
from random import Random
import sqlite3
import sys

MODULES = Path(__file__).resolve().parents[2] / "design"
sys.path.insert(0, str(MODULES))
from wait_model import verdict

HOLDS = (16, 51, 104, 138, 160, 201, 235, 266)
PAUSES = (29, 43, 61, 73)
RETRIES = (2, 3, 4)


def sources():
    paths = [Path(__file__)] + [MODULES / name for name in
                               ("sqlite_wait_probe.py", "sqlite_probe.py", "wait_model.py")]
    return {p.name: sha256(p.read_bytes()).hexdigest() for p in paths}


def cases():
    # A complete ordinary factorial plus -1, 0 and +1 ms at every final deadline.
    plans = {}
    for p, r in product(PAUSES, RETRIES):
        for h in (*HOLDS, p*r-1, p*r, p*r+1):
            plans[f"{h}/{p}/{r}"] = dict(hold_ms=h, pause_ms=p, retries=r,
                                         timeout_ms=0, shared=True)
    return plans


def predict(h, p, r):
    """k = ceil(H/P). Stop on check k or the final permitted retry R."""
    if any(type(x) is not int or x <= 0 for x in (h, p, r)):
        raise ValueError("positive integer hold, pause and retry limit required")
    k = (h+p-1)//p
    return dict(ok=k <= r, attempts=1+min(k, r), elapsed_ms=p*min(k, r))


def forecast():
    plans = cases()
    predictions = {i: predict(d["hold_ms"], d["pause_ms"], d["retries"])
                   for i, d in plans.items()}
    return dict(sources=sources(), plans=plans, predictions=predictions)


def observe():
    # No forecast file, modeled release or expected status is read by the receiver.
    from sqlite_wait_probe import observe as probe
    plans = cases()
    order = list(plans)
    Random(8901).shuffle(order)
    records = {}
    start = datetime.now(timezone.utc).isoformat()
    for i in order:
        try:
            records[i] = probe(plans[i])
        except (sqlite3.Error, OSError, RuntimeError) as exc:
            records[i] = {"error": type(exc).__name__}
    return dict(sources=sources(), python=sys.version, sqlite=sqlite3.sqlite_version,
                start_utc=start, end_utc=datetime.now(timezone.utc).isoformat(),
                order=order, records=records)


def check(plan, pred, row):
    error = row.get("error") or verdict(plan, row)
    if error:
        return dict(error=error, status=False, attempts=False, joint=False, elapsed=False)
    attempts = row["attempts"]
    actual_ns = round(attempts[-1]["end_ms"] * 1_000_000)
    status = attempts[-1]["ok"] == pred["ok"]
    count = len(attempts) == pred["attempts"]
    elapsed = 5*abs(actual_ns - pred["elapsed_ms"]*1_000_000) <= actual_ns
    return dict(status=status, attempts=count, joint=status and count, elapsed=elapsed,
                actual_ns=actual_ns, ok=attempts[-1]["ok"])


def summary(rows):
    n = len(rows)
    result = dict(n=n, invalid=sum("error" in row for row in rows),
                  succeeded=sum(row.get("ok") is True for row in rows))
    for name in ("status", "attempts", "joint", "elapsed"):
        hits = sum(row[name] for row in rows)
        result[name] = dict(n=n, hits=hits, rate=hits/n, passed=5*hits > 4*n)
    result["passed"] = result["joint"]["passed"] and result["elapsed"]["passed"]
    return result


def score(predicted, measured):
    if predicted != forecast() or measured["sources"] != predicted["sources"]:
        raise ValueError("prediction or source mismatch")
    plans = predicted["plans"]
    order = list(plans)
    Random(8901).shuffle(order)
    if measured["order"] != order or set(measured["records"]) != set(plans):
        raise ValueError("missing, extra or reordered cases")
    rows = {i: check(d, predicted["predictions"][i], measured["records"][i])
            for i, d in plans.items()}
    result = {"all": summary(list(rows.values()))}
    for group, ordinary in (("ordinary", True), ("boundary", False)):
        result[group] = summary([rows[i] for i, d in plans.items()
                                 if (d["hold_ms"] in HOLDS) == ordinary])
    result["misses"] = {i: row for i, row in rows.items() if not row["joint"] or not row["elapsed"]}
    return result


if __name__ == "__main__":
    args = sys.argv[1:]
    if args == ["forecast"]:
        out = forecast()
    elif args == ["observe"]:
        out = observe()
    elif len(args) == 3 and args[0] == "score":
        out = score(*(json.loads(Path(name).read_text()) for name in args[1:]))
    else:
        raise SystemExit("forecast | observe | score PREDICTED MEASURED")
    print(json.dumps(out, separators=(",", ":")))
