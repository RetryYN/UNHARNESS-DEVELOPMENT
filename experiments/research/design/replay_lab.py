"""Offline replay. Times are synthetic units, never host timings."""
import json
from hashlib import sha256
from random import Random

PREREQ = [f"gate{i}" for i in range(3)]
WORK = [f"unit{i}" for i in range(10)]
MODULES = PREREQ + WORK
REPEATS = 6
SEED = 113


def read(name):
    from replay_model import forecast
    from replay_score import score
    from replay_allocation import predict, order as allocation_order
    from score_allocation import score as allocated
    if name in {"lab-runs", "allocation-runs"}:
        ticket, ordering = ((forecast(), order) if name == "lab-runs" else
                            (predict(), allocation_order))
        plans = ticket["plans"]
        if name == "allocation-runs":
            return [[i, key, trial(plans[key])] for i, key in ordering(plans)]
        return [[i, key, trial(plans[key])] for i, group in enumerate(ordering(plans))
                for key in group]
    return {"calibration": calibrate, "lab-forecast": forecast,
            "lab-results": score, "allocation-forecast": predict,
            "allocation-results": allocated}[name]()


def digest(data):
    return sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def version():
    return digest(MODULES)


def trial(plan):
    from replay_worker import measure
    batches = plan["jobs"]
    if sorted(sum(batches, [])) != sorted(MODULES) or not all(batches):
        raise ValueError("task list changed")
    if plan["slots"] < 1 or plan["cores"] < 1:
        raise ValueError("invalid plan")
    # Non-preemptive FIFO execution with one worker per available core and slot.
    ready = [0] * min(plan["slots"], plan["cores"])
    rows = []
    for i, batch in enumerate(batches):
        slot = ready.index(min(ready))
        start = ready[slot]
        inner, cpu, items = measure(batch, MODULES)
        end = start + 2 + inner
        ready[slot] = end
        if plan["gate"] and i == 0:
            ready = [end] * len(ready)
        rows.append([start, end, inner, cpu, items])
    return rows


def calibrate():
    single = dict(jobs=[MODULES], slots=1, cores=1, gate=False)
    return {"files": version(), "synthetic": True,
            "samples": [trial(single)[0] for _ in range(5)]}


def order(plans):
    rng = Random(SEED)
    for _ in range(REPEATS):
        keys = list(plans)
        rng.shuffle(keys)
        yield keys
