"""Verify the locked forecasts and audit measurement and decision policies."""
from collections import Counter
import json
from pathlib import Path
from statistics import median

from adaptive import APPS, MODELS, POLICIES, REPEATS, decide, digest, gain, hit, observe, read_table, require
from ext_options_score import direction


def metrics(rows):
    errors = [abs(p-g)/g for p, g in rows if g >= .05]
    return dict(n=len(rows), direction=sum(direction(p) == direction(g) for p, g in rows),
                improved=len(errors), within20=sum(hit(p, g) for p, g in rows),
                median_pct=round(100*median(errors), 3) if errors else None)


def audit(name, plan, actual, seed):
    sign = APPS[name][2]
    width = plan["radius"]
    selected = MODELS.index(plan["model"])
    counts = Counter()
    mistakes = {}
    predictions = {}
    pairs = {k: [] for k in (*MODELS, *(m+"96" for m in MODELS), "auto")}
    for k, (root, estimates, action, full) in plan["rows"].items():
        g = gain(actual[k], actual[root], sign)
        p = predictions[k] = estimates[selected]
        require(action == decide(p, width))
        for i, model in enumerate(MODELS):
            pairs[model].append((estimates[i], g))
            pairs[model+"96"].append((full[i], g))
        pairs["auto"].append((p, g))
        counts[action] += 1
        counts["covered"] += abs(p-g) <= width + 1e-12
        mistakes[k] = (p >= .05) != (g >= .05)
        if action == "quote":
            counts["correct_quote"] += hit(p, g)
        if action == "measure":
            counts["held_improvements"] += g >= .05
        elif mistakes[k]:
            counts["miss" if g >= .05 else "false_offer"] += 1
    keys = sorted(mistakes, key=lambda k: digest(["inspect", name, seed, k]))
    limit = len(keys)//10
    near = sorted(keys, key=lambda k: abs(predictions[k]-.05))
    counts.update(n=len(keys), checks=limit, errors=sum(mistakes.values()),
                  found_random=sum(mistakes[k] for k in keys[:limit]),
                  found_near=sum(mistakes[k] for k in near[:limit]))
    return pairs, counts


def summarize(runs):
    overall, total = {}, Counter()
    detail = {}
    for name, (plan, (pairs, counts)) in runs.items():
        for key, values in pairs.items():
            overall.setdefault(key, []).extend(values)
        total.update(counts)
        detail[name] = dict(model=plan["model"], half_width_pp=round(plan["radius"]*100, 4),
                            checks=counts, scores={k: metrics(v) for k,v in pairs.items()})
    return dict(products=detail, checks=total, scores={k: metrics(v) for k,v in overall.items()})


def score(folder, scratch):
    lock = json.loads((Path(scratch)/"frozen.json").read_text())
    trials = []
    for seed in range(REPEATS):
        runs = {p: {} for p in POLICIES}
        for name in APPS:
            sha, table = read_table(folder, name)
            plans = json.loads((Path(scratch)/f"{name}-{seed}.json").read_text())
            require(sha == lock[name]["input"] and digest(plans) == lock[name]["plans"][seed])
            actual = observe(table, table)
            for policy, plan in plans.items():
                runs[policy][name] = plan, audit(name, plan, actual, seed)
        trials.append({p: summarize(v) for p,v in runs.items()})
    repeats = {}
    for p in POLICIES:
        results = [t[p] for t in trials]
        repeats[p] = dict(
            within20={m: [t["scores"][m]["within20"] for t in results] for m in results[0]["scores"]},
            auto={n: [t["products"][n]["scores"]["auto"]["within20"] for t in results]
                  for n in APPS},
            models={n: [t["products"][n]["model"] for t in results] for n in APPS},
            checks=[t["checks"] for t in results])
    return dict(primary=trials[0], repeats=repeats)
