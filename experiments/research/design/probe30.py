"""Preselect one SQLite probe, replay its result, score on another run."""
from collections import Counter
from contextlib import closing
import random
import sqlite3

import inverse25 as db
import inverse25_followup as prior
from inverse25_score import assess, observed

SIZES = (98304, 147456, 196608)
OPTIONS = sorted(set(db.DESIGNS) - {"-"})


def choices(costs):
    return [db.choose(costs, *t) for t in db.LIMITS]


def target(costs, residuals):
    """Rank probes by closeness to limits and decision changes under old errors."""
    original = choices(costs)
    def gap(d):
        return min(abs(costs[d]["ms"]/ms-1) for ms, cap in db.LIMITS
                   if costs[d]["extra"] <= cap)
    def switches(d):
        return sum(old != new for error in residuals[d]
                   for old, new in zip(original, choices({**costs, d: {
                       **costs[d], "ms": max(0, costs[d]["ms"] + error)}}), strict=True))
    counts = {d: switches(d) for d in OPTIONS}
    return dict(near=min(OPTIONS, key=gap),
                pivot=min(OPTIONS, key=lambda d: (-counts[d], gap(d))), switches=counts)


def plan(load):
    validation = load("followup-measured")
    forecasts = load("followup-forecast")["cases"]
    candidates = prior.predict(load("forecast")["pilot"], load("measured"), SIZES)
    out = {}
    for profile in db.PROFILES:
        def fitted(n, method):
            return forecasts[f"{n}/{profile}"][method]["costs"]
        truth = {n: observed(validation[str(n)], profile) for n in prior.SIZES}
        def hits(method):
            return sum(a == b for n in prior.SIZES for a, b in zip(
                choices(fitted(n, method)), choices(truth[n]), strict=True))
        scores = {m: hits(m) for m in ("anchor", "pilot", "full")}
        model = max(scores, key=scores.get)
        errors = {d: [truth[n][d]["ms"] - fitted(n, model)[d]["ms"] for n in prior.SIZES]
                  for d in OPTIONS}
        for n in SIZES:
            k = f"{n}/{profile}"
            costs = candidates[k][model]["costs"]
            out[k] = dict(scores=scores, model=model, costs=costs,
                          **target(costs, errors))
    return out


def measure(seed):
    records = {}
    for n in SIZES:
        data = db.rows(n, n+seed)
        writes = db.rows(1024, n+seed+1)
        order = list(db.DESIGNS)
        random.Random(n+seed).shuffle(order)
        grid, reference = {}, {}
        for d in order:
            with closing(sqlite3.connect(":memory:")) as conn:
                record = {"extra": db.setup(conn, data, d)}
                for p, task in db.PROFILES.items():
                    record[p], answers = db.bench(conn, task, writes)
                    if reference.setdefault(p, answers) != answers:
                        raise ValueError("aggregate mismatch")
                grid[d] = record
        records[str(n)] = grid
    return records


def revise(plans, probes):
    out = {}
    for key, item in plans.items():
        n, p = key.split("/")
        costs = item["costs"]
        trial = observed(probes[n], p)
        def revise_one(d):
            return choices({**costs, d: trial[d]})
        out[key] = dict(none=choices(costs), near=revise_one(item["near"]),
                        pivot=revise_one(item["pivot"]),
                        selective=revise_one(item["pivot"]) if any(item["switches"].values()) else choices(costs),
                        uniform=[revise_one(d) for d in OPTIONS])
    return out


def score(revised, actual):
    totals = {}
    for key, decisions in revised.items():
        n, p = key.split("/")
        truth = observed(actual[n], p)
        for method, row in decisions.items():
            variants = row if method == "uniform" else [row]
            tally = totals.setdefault(method, Counter())
            for variant in variants:
                for selection, best, limits in zip(variant, choices(truth), db.LIMITS, strict=True):
                    verdict = assess(selection, best, truth, *limits)
                    tally[verdict] += 1/len(variants)
                    tally["correct"] += (selection == best)/len(variants)
                    tally["n"] += 1/len(variants)
    return totals
