"""Synthetic workflow comparisons and diagnostics."""
from collections import Counter
from itertools import combinations
from statistics import mean, median

from design_trial import BAND, MIN_RUNS, center, freeze, load, metrics, panel


def direction(rate):
    return 1 if rate >= BAND else -1 if rate <= -BAND else 0


def score(baseline, predicted, observed):
    if baseline <= 0:
        raise ValueError("nonpositive baseline")
    pred = 100 * (baseline - predicted) / baseline
    real = 100 * (baseline - observed) / baseline
    error = abs(predicted - observed)
    return dict(before=baseline, predicted=predicted, observed=observed, pred_pct=pred,
                real_pct=real, direction=direction(pred) == direction(real),
                pp=abs(pred-real), error_s=error, moved=bool(direction(real)),
                amount_pct=100 * error / abs(baseline-observed) if direction(real) else None)


def summary(values):
    changes = [r for r in values if r["moved"]]
    comparisons = [((a["real_pct"] - b["real_pct"]), (a["pred_pct"] - b["pred_pct"]))
                   for a, b in combinations(values, 2)]
    pairs = [(a, p) for a, p in comparisons if direction(a)]
    return dict(n=len(values), hits=sum(r["direction"] for r in values),
                flat_hits=len(values)-len(changes),
                moves=len(changes), move_hits=sum(r["direction"] for r in changes),
                within20=sum(r["amount_pct"] <= 20 for r in changes),
                median_amount_pct=median(r["amount_pct"] for r in changes) if changes else None,
                weighted_pct=(100 * sum(r["error_s"] for r in changes)
                              / sum(abs(r["observed"] - r["before"]) for r in changes))
                             if changes else None,
                median_pp=median(r["pp"] for r in values) if values else None,
                mean_pp=mean(r["pp"] for r in values) if values else None,
                null_mean_pp=mean(abs(r["real_pct"]) for r in values) if values else None,
                pairs=len(pairs), correct_order=sum(direction(p) == direction(a) for a, p in pairs),
                ties=sum(not direction(p) for _, p in pairs))


def evaluate():
    ticket = load("forecast.json")
    if ticket != freeze():
        raise ValueError("input, protocol, model or ticket changed")
    design, after = load("design.json"), load("after.json")
    if after.keys() != design.keys():
        raise ValueError("missing or extra case")
    results = {}
    for key, case in design.items():
        proposal = ticket["predictions"][key]
        observed = panel(case, after[key], "after")
        row = results[key] = {"n": [proposal["n"], len(observed)]}
        if min(row["n"]) < MIN_RUNS:
            continue
        actual = center(metrics(j) for j in observed)
        for i, name in enumerate(("elapsed", "runner")):
            row[name] = score(proposal["baseline"][i], proposal["adopted"][i], actual[i])
    totals = {}
    for name in ("elapsed", "runner"):
        totals[name] = {f"minimum_{n}": summary([r[name] for r in results.values()
                                                if min(r["n"]) >= n]) for n in (MIN_RUNS, 5)}
    coverage = {phase: dict(Counter(row[1] for rows in load(phase + ".json").values()
                                   for row in rows)) for phase in ("before", "after")}
    return dict(coverage=coverage, totals=totals, cases=results)
