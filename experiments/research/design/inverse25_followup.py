"""Postmortem hypothesis tested on two new table sizes."""
import json

import inverse25 as model
from inverse25_score import observed, assess


SIZES = (81920, 114688)


def predict(pilot, earlier, sizes=SIZES):
    cases = {}
    low, high = model.SIZES
    for n in sizes:
        w = (n-low)/(high-low)
        for profile in model.PROFILES:
            def mix(d):
                return sum(weight * observed(earlier[str(size)], profile)[d]["ms"]
                           for size, weight in [(low, 1-w), (high, w)])

            simple = model.estimate(pilot, n, profile)
            penalty = mix("AB") - simple["AB"]["ms"]
            variants = {"pilot": simple, "anchor": {}, "full": {}}
            for d, v in simple.items():
                added = penalty * len(d.strip("-"))/2
                variants["anchor"][d] = {**v, "ms": max(v["ms"] + added, 0)}
                variants["full"][d] = {**v, "ms": mix(d)}
            cases[f"{n}/{profile}"] = {
                name: {"plans": [model.choose(costs, *t) for t in model.LIMITS], "costs": costs}
                for name, costs in variants.items()
            }
    return cases


def score(frozen, measured):
    if measured["sqlite_version"] != frozen["sqlite_version"]:
        raise ValueError("different SQLite version")
    tally = {name: dict(minimum=0, excess=0, violation=0, missed=0, unavailable=0)
             for name in ("pilot", "anchor", "full")}
    cases = {}
    for n in SIZES:
        for p in model.PROFILES:
            key = f"{n}/{p}"
            truth = observed(measured[str(n)], p)
            cases[key] = [model.choose(truth, *t) for t in model.LIMITS]
            for name in tally:
                variant = frozen["cases"][key][name]
                for plan, best, limits in zip(variant["plans"], cases[key], model.LIMITS, strict=True):
                    if plan != model.choose(variant["costs"], *limits):
                        raise ValueError("forecast inconsistency")
                    tally[name][assess(plan, best, truth, *limits)] += 1
    return {"choices": tally, "optimal": cases}


def read(folder, name):
    return json.loads((folder / f"{name}.json").read_text())
