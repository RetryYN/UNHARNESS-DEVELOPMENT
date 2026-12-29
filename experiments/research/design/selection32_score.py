"""Score frozen gains separately from the simulated cost of checking decisions."""
from collections import Counter
from pathlib import Path
import json

from selection32 import NAMES, NEW, METHODS, RUNS, table, digest, require, gain, hit, prev
from loss34 import SCENARIOS, decide

ALL = (*METHODS, "local", "structure", "output", "combined")


def audit(rows, truth):
    require(set(rows) == set(truth))
    counts = Counter()
    brier = 0
    for k, (_root, forecasts, local, struct, outputs, pick, votes) in rows.items():
        g = truth[k]
        brier += (votes/84 - int(g >= .05))**2
        counts["n"] += 1
        counts["improved"] += int(g >= .05)
        counts["direction"] += category(forecasts[pick]) == category(g)
        counts["possible"] += any(hit(p,g) for p in forecasts)
        for label, i in zip(ALL, [*range(len(METHODS)), local, struct, outputs, pick], strict=True):
            counts[label] += hit(forecasts[i], g)
    return dict(**counts, brier_sum=round(brier, 7))


def category(g):
    return int(g >= .05) - int(g <= -.05)


def penalty(action, yes, scenario):
    selected, checked = action
    fp, fn, c, q = SCENARIOS[scenario]
    wrong, missed = selected-yes, yes-selected
    false_accept = len(wrong)-q*len(checked & wrong)
    false_reject = len(missed)-q*len(checked & missed)
    cost = fp*false_accept + fn*false_reject + c*len(checked)
    return dict(checks=len(checked), wrong=round(false_accept,4), missed=round(false_reject,4),
                loss=round(cost,4))


def assess(name, seed, plan, values):
    sign = 1 if name == "rise8" else -1
    truth = {k:gain(values[k], values[r[0]], sign) for k,r in plan.items()}
    yes = {k for k,g in truth.items() if g >= .05}
    checks = {}
    for scenario in SCENARIOS:
        options = decide(plan, name, seed, scenario)
        checks[scenario] = {m:penalty(a, yes, scenario) for m,a in options.items()}
    return dict(fit=audit(plan, truth), scenarios=checks)


def total(records):
    def add(data):
        return {k:round(sum(item[k] for item in data), 7) for k in data[0]}
    checks = {s:{m:add([r["scenarios"][s][m] for r in records])
                 for m in records[0]["scenarios"][s]} for s in SCENARIOS}
    return dict(fit=add([r["fit"] for r in records]), scenarios=checks)


def score(folder, temporary, adaptive_results):
    locked = json.loads((Path(temporary)/"frozen.json").read_text())
    verified = {}
    for n in NAMES:
        sha, rows, _ = table(folder, n)
        plans = [json.loads((Path(temporary)/f"{n}-{i}.json").read_text()) for i in range(RUNS)]
        require(sha == locked[n]["source"] and [digest(x) for x in plans] == locked[n]["trials"])
        verified[n] = (rows, plans)
    trials = []
    for i in range(RUNS):
        result = {n:assess(n, i, plans[i], prev.observe(rows, rows))
                  for n,(rows,plans) in verified.items()}
        result["new"] = total([result[n] for n in NEW])
        result["old"] = total([result[n] for n in prev.APPS])
        trials.append(result)
    prior = adaptive_results["repeats"]["random"]["within20"]
    for m in prev.MODELS:
        require([t["old"]["fit"][m] for t in trials] == prior[m+"96"])
    primary = {n:dict(fit=v["fit"], base=v["scenarios"]["base"]) for n,v in trials[0].items()}
    compare = {}
    for key in ("new", "old"):
        compare[key] = dict(scenarios=trials[0][key]["scenarios"],
                            fits=[t[key]["fit"] for t in trials],
                            losses={s:{m:[t[key]["scenarios"][s][m]["loss"] for t in trials]
                                       for m in trials[0][key]["scenarios"][s]} for s in SCENARIOS})
    return dict(primary=primary, compare=compare)
