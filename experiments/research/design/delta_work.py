"""Virtual serial and parallel records, expressed in nanoseconds."""
from hashlib import sha256
import json
from random import Random

SYSTEMS = ("gzip", "sqlite", "git")
SIZES = (1, 3, 5, 12, 1, 9, 1, 4, 2, 3, 6, 2, 2)
WIDTHS = (2, 3, 4, 5)
CAL, REPS = 5, 7


def worker_cost(system, task, width):
    scale = SYSTEMS.index(system) + 1
    units = SIZES[task] if task >= 0 else 4
    return (units * scale + 1) * (10 + scale * (width - 1)) * 100_000


def batch(system, groups):
    records = []
    for group in groups:
        t, row = 0, []
        for task in group:
            end = t + worker_cost(system, task, len(groups))
            row.append([task, t, end])
            t = end
        records.append(row)
    return records


def load(name):
    from delta_model import forecast
    from delta_score import score
    from delta_overlap import predict
    if name == "factors":
        from replay_allocation import predict as allocation
        return {"factors": allocation()["factors"]}
    if name == "serial.json":
        systems = {}
        for system in SYSTEMS:
            samples = [{"serial": batch(system, [range(len(SIZES))])[0],
                        "probes": {str(n): batch(system, [[-1]] * n) for n in (1, *WIDTHS)}}
                       for _ in range(CAL)]
            systems[system] = {"samples": samples}
        return {"systems": systems}
    if name == "pr-index.json":
        return [[i, 100*i, f"job-{i}", "before" if i < 5 else "after"] for i in range(1, 9)]
    if name in {"pr-before.json", "pr-after.json"}:
        rows = []
        for i, t, _, side in load("pr-index.json"):
            if name != f"pr-{side}.json":
                continue
            jobs = {"L": [t,t+2,t+19,12], "NL":[t,t+1,t+4,None], "NW":[t,t+1,t+5,None]}
            if side == "before":
                jobs["W"] = [t,t+2,t+34,24]
            else:
                jobs.update({f"W{n}": [t,t+2,t+17+n,8] for n in (1,2,3)})
            end = max(job[2] for job in jobs.values())
            jobs["A"] = [end,end+1,end+3,None]
            rows.append([i, jobs])
        return rows
    return {"forecast.json": forecast, "results.json": score, "overlap-forecast.json": predict}[name]()


def runs(ticket):
    records = []
    for system in SYSTEMS:
        plans = ticket["systems"][system]["plans"]
        for n, key in order(plans):
            records.append([system, n, key, batch(system, plans[key])])
    return records


def signature(value):
    return sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def order(plans):
    rng = Random(122313)
    for n in range(REPS):
        keys = list(plans)
        rng.shuffle(keys)
        for key in keys:
            yield n,key
