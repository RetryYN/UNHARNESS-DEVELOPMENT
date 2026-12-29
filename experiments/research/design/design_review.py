"""Synthetic workflow comparisons and diagnostics."""
from collections import Counter
from itertools import combinations
from statistics import median

from design_score import evaluate, direction, summary
from design_trial import load, metrics


def describe(rows, evidence):
    good = {r[0]: r[2] for r in rows if r[1] == "ok"}
    if list(good) != [r[0] for r in evidence]:
        raise ValueError("step evidence does not match cohort")

    def stat(series):
        data = [v for v in series if v is not None]
        return [len(data), median(data) if data else None]

    return dict(linux_test=stat(r[1] for r in evidence), max_windows_test=stat(r[2] for r in evidence),
                changed_step=stat(r[3] for r in evidence),
                max_queue=stat(max(j[1]-j[0] for j in row.values()) for row in good.values()),
                windows_creation_gap=stat(min(j[0] for k,j in row.items() if k.startswith("W"))
                                          - row["L"][0] for row in good.values() if "L" in row),
                elapsed=sorted(metrics(j)[0] for j in good.values()))


def compare(rows):
    """Count all pairs a planner would distinguish before seeing the outcomes."""
    totals = Counter()
    for a,b in combinations(rows, 2):
        planned = direction(a["pred_pct"] - b["pred_pct"])
        actual = direction(a["real_pct"] - b["real_pct"])
        totals["all"] += 1
        if not planned:
            totals["abstain"] += 1
        else:
            totals["ranked"] += 1
            totals["correct" if planned == actual else "flat" if not actual else "wrong"] += 1
    return dict(totals)


def review():
    results = evaluate()["cases"]
    evidence = load("steps.json")
    facts = {side:{k: describe(v, evidence[side][k]) for k,v in load(side + ".json").items()}
             for side in ("before", "after")}
    ranking = {}
    for metric in ("elapsed", "runner"):
        ranking[metric] = {name:compare([v[metric] for k,v in results.items()
                                         if metric in v and k not in drop])
                           for name, drop in (("all", ()), ("without_extremes", ("shard","sequence")))}
    stability = {}
    for k,r in results.items():
        if "elapsed" not in r:
            continue
        dirs = []
        for first, last in [("before","after"), ("after","before")]:
            source = facts[first][k]["elapsed"]
            fixed = median(facts[last][k]["elapsed"])
            for i in range(len(source)):
                reduced = median(source[:i]+source[i+1:])
                b,a = (reduced,fixed) if first == "before" else (fixed,reduced)
                dirs.append(direction(100*(b-a)/b))
        stability[k] = sorted(set(dirs))
    design = load("design.json")
    pre_blobs = {d["before"]["blob"] for d in design.values()}
    separate = [r for k, r in results.items() if design[k]["after"]["blob"] not in pre_blobs
                and "elapsed" in r]
    return {"ordering": ranking, "leave_one_out": stability, "stages": facts,
            "separate_versions": {m: summary([r[m] for r in separate]) for m in ("elapsed", "runner")}}
