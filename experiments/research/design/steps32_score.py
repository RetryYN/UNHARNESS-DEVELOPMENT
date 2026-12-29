"""Evaluate new forecasts on keys not used in any main-study split."""
from collections import Counter
import json
from pathlib import Path

from steps32 import IDS, NEW, RUNS, digest, require, gain, hit, table, untouched
from selection32_score import category


def assess(plan, actual):
    picked, extended = plan["chosen"]
    counts = Counter()
    for k,(before, predictions) in plan["rows"].items():
        truth = gain(float(actual[k]), float(actual[before]), -1)
        counts["n"] += 1
        counts["improved"] += truth >= .05
        counts["direction5"] += category(truth) == category(predictions[picked])
        counts["direction7"] += category(truth) == category(predictions[extended])
        success = [hit(p,truth) for p in predictions]
        for label, ok in zip(IDS, success, strict=True):
            counts[label] += ok
        counts["local5"] += success[picked]
        counts["local7"] += success[extended]
        counts["any5"] += any(success[:5])
        counts["any7"] += any(success)
    return counts


def score(folder, temporary):
    lock = json.loads((Path(temporary)/"steps-lock.json").read_text())
    results = {}
    for n in NEW:
        sha, actual, groups = table(folder, n)
        test = untouched(n, groups)
        require(sha == lock[n]["source"])
        runs = []
        for i in range(RUNS):
            plan = json.loads((Path(temporary)/f"steps-{n}-{i}.json").read_text())
            require(digest(plan) == lock[n]["trials"][i] and list(plan["rows"]) == test)
            runs.append(dict(selected=[IDS[v] for v in plan["chosen"]], hits=assess(plan, actual)))
        results[n] = runs
    return results
