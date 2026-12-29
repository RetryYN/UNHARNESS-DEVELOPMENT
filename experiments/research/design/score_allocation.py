"""Compare the two frozen methods on held-out whole partitions."""
from statistics import median, mean

from replay_allocation import BLOCKS, predict, order
from replay_lab import read
from replay_score import compare, metrics


def measurements(ticket, rows):
    if ticket != predict() or list(order(ticket["plans"])) != [(b, k) for b, k, _ in rows]:
        raise ValueError("changed forecast or incomplete block")
    counts = {k:v[0] for k,v in read("calibration")["samples"][0][4].items()}
    observed = {k: [] for k in ticket["plans"]}
    for b, k, jobs in rows:
        observed[k].append(metrics(ticket["plans"][k], jobs, counts))
    return observed


def report(pred, obs, pairs):
    actual = {k:median(v) for k,v in obs.items()}
    result = compare(pred, actual, pairs)
    details = result["details"]
    selected = min(pred, key=pred.get)
    best = min(actual, key=actual.get)
    errors = [abs(pred[k]-x)*100/x for k,x in actual.items()]
    wins = [compare(pred, {k:v[i] for k,v in obs.items()}, pairs)["correct"] for i in range(BLOCKS)]
    return dict(primary=result, assignment_hits=sum(r["correct"] for r in details[:8]),
                width_hits=sum(r["correct"] for r in details[8:]),
                hits_by_block=wins, median_abs_pct=median(errors), mean_abs_pct=mean(errors),
                within20_count=sum(e <= 20 for e in errors),
                selection=selected, actual_best=best,
                cost_pct=100*(actual[selected]/actual[best]-1))


def score():
    ticket = read("allocation-forecast")
    obs = measurements(ticket, read("allocation-runs"))
    med = {k:[median(col) for col in zip(*v, strict=True)] for k,v in obs.items()}
    totals = {}
    for i, metric in enumerate(("elapsed", "runner")):
        vals = {k:[r[i] for r in v] for k,v in obs.items()}
        totals[metric] = {m:report({k:v[i] for k,v in ticket[m].items()}, vals, ticket["pairs"])
                          for m in ("raw", "corrected")}
    return dict(medians=med, totals=totals)
