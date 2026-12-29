"""Exploratory matched-size comparison on recorded data only."""
from collections import Counter
import json
from random import Random
from statistics import mean

from redesign35_plan import LIMITS, USERS, choose, successes, validate
from redesign35_score import evaluate

METHODS = ("old30", "early30", "late30", "new60")


def subset(times, indices):
    return {k:[values[i] for i in indices] for k, values in times.items()}


def matched_plans(old, updated):
    plans = {}
    for name in USERS:
        validate(old[name], 30)
        validate(updated[name], 60)
        sources = (old[name], subset(updated[name], range(30)),
                   subset(updated[name], range(30, 60)), updated[name])
        for limit in LIMITS:
            plans[f"{name}/{limit}"] = {"choices": {
                k:choose(t, limit, 90) for k,t in zip(METHODS, sources, strict=True)}}
    return plans


def sensitivity(updated, test):
    # All designs share the same input batch, so use the same indices for all.
    rng = Random(3530)
    hits = {name:[] for name in USERS}
    for _ in range(50):
        for name in USERS:
            order = rng.sample(range(60), 60)
            for indices in (order[:30], order[30:]):
                trial = subset(updated[name], indices)
                count = 0
                for limit in LIMITS:
                    d = choose(trial, limit, 90)
                    count += d is not None and successes(test[name][d], limit) >= 54
                hits[name].append(count)
    hits["all"] = [sum(values) for values in zip(*hits.values(), strict=True)]
    return {k:dict(mean=mean(v), frequency={str(n):f for n,f in sorted(Counter(v).items())})
            for k,v in hits.items()}


def score(folder):
    def read(name):
        return json.loads((folder / f"{name}.json").read_text())
    old, updated, test = (read(f)["times_us"] for f in ("pilot", "final", "recheck"))
    proposals = matched_plans(old, updated)
    frozen = read("updated")
    for key, row in proposals.items():
        for tag, source in (("old30", "old90"), ("new60", "new90")):
            if row["choices"][tag] != frozen[key]["choices"][source]:
                raise ValueError("original decision mismatch")
    for name in USERS:
        validate(test[name], 60)
    def group(users):
        return evaluate(proposals, test, users, METHODS, "old30")[0]
    return dict(summary=group(USERS), groups={k:group([k]) for k in USERS},
                sensitivity=sensitivity(updated, test), proposals=proposals)
