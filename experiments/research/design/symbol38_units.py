"""Post-hoc sensitivity of the locked study to semantic types and close calls."""
import csv
import json
from pathlib import Path
from statistics import mean

import symbol38 as study
from symbol38_score import evaluate

# Human annotations. Comparable counts are a semantic prior, not inferred units.
KINDS = {"cells": "grid", "numCore": "cores", "post": "sweeps", "pre": "sweeps"}


def allowed(header):
    axes = [i for i, field in enumerate(header) if field in KINDS]
    return [(i, j) for i in axes for j in axes if i < j and
            KINDS[header[i]] == KINDS[header[j]]]


def margin(base, best, hits):
    return best if hits[best] - hits[base] >= 2 else base


def typed_fit(raw, known, roots, base, rest, targets, pairs, plan):
    """Reuse the original folds. Compute only the typed subset of CV predictions."""
    import numpy as np
    from sklearn.linear_model import Ridge

    study.require(set(known) == set(base + rest) and set(known).isdisjoint(targets))
    study.require(plan["roots"] == [roots[k] for k in targets])
    vals = np.array([known[k] for k in base + rest])
    x = np.array([raw[k] for k in base + rest + targets])
    truth = [study.gain(known[k], known[roots[k]], -1) for k in rest]
    baseline = plan["selected"]["base5"]
    hits = plan["valid_hits"]
    folds = [list(range(12+i, 96, 4)) for i in range(4)]
    losses = {}
    for label, log_y, features in study.matrices(x):
        if not any(f"(x{i},x{j})" in label for i, j in pairs):
            continue
        y = np.log(vals) if log_y else vals
        predictions = [None]*84
        for indices in folds:
            keep = np.ones(96, dtype=bool)
            keep[indices] = False
            model = Ridge(alpha=.1).fit(features[:96][keep], y[keep])
            z = model.predict(features[indices])
            for idx, p in zip(indices, np.exp(z) if log_y else z, strict=True):
                predictions[idx-12] = study.gain(float(p), known[roots[rest[idx-12]]], -1)
        losses[label] = study.loss(predictions, truth)
        if label == min(losses, key=losses.get):
            winner = label, features, y, log_y
    study.require(len(losses) == 20 * len(pairs))
    best, features, y, log_y = winner
    z = Ridge(alpha=.1).fit(features[:96], y).predict(features[96:])
    pred = [study.gain(float(p), known[roots[k]], -1)
            for k, p in zip(targets, np.exp(z) if log_y else z, strict=True)]
    if best in plan["predictions"]:
        study.require(plan["predictions"][best] == pred and hits[best] == -losses[best][0])
    plan["predictions"][best] = pred
    hits[best] = -losses[best][0]
    # The original tie-break needs the baseline absolute error only in a tie.
    if hits[best] == hits[baseline]:
        pred = [None]*84
        for i in range(4):
            held = rest[i::4]
            fit = {k:v for k, v in known.items() if k not in held}
            f = study.forecasts(fit, held, roots, -1)
            pred[i::4] = [f[k]["g"][study.METHODS.index(baseline)] for k in held]
        base_loss = study.loss(pred, truth)
        study.require(-base_loss[0] == hits[baseline])
        take = losses[best] < base_loss
    else:
        take = hits[best] > hits[baseline]
    selected = plan["selected"]
    selected["typed_formula"] = best
    selected["typed"] = best if take else baseline
    selected["margin"] = margin(baseline, selected["expanded"], hits)
    selected["both"] = margin(baseline, selected["typed"], hits)


def compare(folder, out, steps_lock):
    locked = json.loads((Path(out)/"frozen.json").read_text())
    previous = json.loads((Path(out)/"results.json").read_text())
    old = json.loads((Path(out)/"steps-results.json").read_text())
    result = {}
    for name in study.NEW:
        sha, rows, groups, raw = study.inputs(folder, name, steps_lock)
        targets = study.untouched(name, groups)
        study.require(study.digest(targets) == locked[name]["test"] and sha == locked[name]["source"])
        with (Path(folder)/(name+".csv")).open() as f:
            header = next(csv.reader(f))[:-1]
        pairs = allowed(header)
        study.require(len(pairs) == 1)
        records = []
        for seed in range(study.RUNS):
            plan = json.loads((Path(out)/f"{name}-{seed}.json").read_text())
            study.require(study.digest(plan) == locked[name]["plans"][seed])
            _, base, rest = study.split(name, groups, seed)
            roots = {k:study.nearest(k, [b for b in base if groups[b] == groups[k]])
                     for k in rest + targets}
            typed_fit(raw, study.prev.observe(rows, base + rest), roots, base, rest, targets,
                      pairs, plan)
            scored = evaluate(plan, rows, targets, old[name][seed])["methods"]
            study.require(all(scored[m] == r for m, r in previous[name]["runs"][seed]["methods"].items()))
            records.append({k:scored[k] for k in ("base5", "expanded", "typed_formula",
                                                   "typed", "margin", "both")})
        result[name] = dict(allowed=pairs, n=len(targets), improved=previous[name]["improved"],
            average={k:mean(r[k]["hits"] for r in records) for k in records[0]},
            avg_direction={k:mean(r[k]["direction"] for r in records) for k in records[0]},
            runs=records)
    return result
