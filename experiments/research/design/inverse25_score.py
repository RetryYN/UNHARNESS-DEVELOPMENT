"""Compare constrained storage-first and latency-first choices on recorded timings."""
from itertools import product
import json
import math
import statistics

import inverse25 as model


def fastest(costs, ms, extra):
    choices = [(v["ms"], v["extra"], d) for d, v in costs.items()
               if v["ms"] <= ms and v["extra"] <= extra]
    return min(choices)[2] if choices else None


def observed(records, profile):
    if set(records) != set(model.DESIGNS):
        raise ValueError("incomplete design grid")
    costs = {}
    for d, record in records.items():
        times = record[profile]
        if len(times) != 5 or not all(math.isfinite(t) and t > 0 for t in times):
            raise ValueError("invalid timing")
        if not math.isfinite(record["extra"]) or record["extra"] < 0:
            raise ValueError("invalid storage")
        costs[d] = {"ms": statistics.median(times), "extra": record["extra"]}
    return costs


def assess(choice, best, truth, ms, extra):
    if choice is None:
        return "unavailable" if best is None else "missed"
    v = truth[choice]
    if v["ms"] > ms or v["extra"] > extra:
        return "violation"
    return "minimum" if choice == best else "excess"


def score(pred, measured):
    if measured["sqlite_version"] != pred["sqlite_version"]:
        raise ValueError("mismatched SQLite versions")
    computed = model.forecast(pred["pilot"])
    if {**computed, "limits": list(map(list, computed["limits"])),
            "sqlite_version": pred["sqlite_version"]} != pred:
        raise ValueError("forecast differs from pilot")
    tally = {k: dict(minimum=0, excess=0, violation=0, missed=0, unavailable=0,
                     sum_excess_bytes_per_row=0) for k in ("storage", "speed")}
    cases = {}
    gains = {"improved": 0, "within20": 0}
    for n, profile in product(model.SIZES, model.PROFILES):
        key = f"{n}/{profile}"
        plan = pred["predictions"][key]
        costs = plan["costs"]
        truth = observed(measured[str(n)], profile)
        for d in model.DESIGNS:
            gain = truth["-"]["ms"] - truth[d]["ms"]
            if gain >= truth["-"]["ms"] * 0.05:
                estimate = costs["-"]["ms"] - costs[d]["ms"]
                gains["improved"] += 1
                gains["within20"] += int(abs(gain - estimate) <= gain * 0.2)
        cases[key] = {"optimal": [], "speed": []}
        for limit, choice in zip(model.LIMITS, plan["plans"], strict=True):
            best = model.choose(truth, *limit)
            speed = fastest(costs, *limit)
            cases[key]["optimal"].append(best)
            cases[key]["speed"].append(speed)
            for strategy, d in (("storage", choice), ("speed", speed)):
                outcome = assess(d, best, truth, *limit)
                tally[strategy][outcome] += 1
                if outcome == "excess":
                    tally[strategy]["sum_excess_bytes_per_row"] += truth[d]["extra"]-truth[best]["extra"]
    return {"choices": tally, "gains": gains, "cases": cases}


def saved(directory):
    return score(*(json.loads((directory / f"{name}.json").read_text())
                   for name in ("forecast", "measured")))
