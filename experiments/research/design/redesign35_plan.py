"""Generate and redesign capacity allocations from previous and local trials."""
from statistics import median

from redesign35 import USERS, configurations

LIMITS = (350, 600, 900, 1250, 1500, 1800, 2200, 3000)
DESIGNS = configurations()


def validate(times, n):
    if set(times) != set(DESIGNS):
        raise ValueError("missing design")
    if any(len(row) != n or any(type(x) is not int or x <= 0 for x in row)
           for row in times.values()):
        raise ValueError("bad CPU record")


def successes(values, limit):
    return sum(v <= limit for v in values)


def cost(key):
    return sum(DESIGNS[key])*8


def choose(times, limit, pct):
    def eligible(row):
        if pct is None:
            return median(row) <= limit
        return 100*successes(row, limit) >= len(row)*pct

    eligible_designs = [d for d, values in times.items() if eligible(values)]
    return min(eligible_designs, key=lambda d: (
        cost(d), -successes(times[d], limit), median(times[d]), d), default=None)


def plan(pilot):
    t = pilot["times_us"]
    for data in t.values():
        validate(data, 30)
    out = {}
    for workload in USERS:
        trials = t[workload]
        for limit in LIMITS:
            old = choose(t["history"], limit, 90)
            local = choose(trials, limit, 90)
            passed = old is not None and successes(trials[old], limit) >= 27
            methods = {"previous": old, "median": choose(trials, limit, None),
                       "repair": old if passed else local, "redesign": local,
                       "reserve": choose(trials, limit, 95)}
            out[f"{workload}/{limit}"] = {
                "choices": methods,
                "pilot_successes": {d: successes(trials[d], limit) for d in sorted(
                    {d for d in methods.values() if d is not None})}}
    return out
