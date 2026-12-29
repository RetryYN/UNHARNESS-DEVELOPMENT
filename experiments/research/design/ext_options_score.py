"""Score the original holdout only, after checking the prediction digests."""
from math import isfinite
from statistics import median

from ext_options import METHODS, SYSTEMS, parse, prepare, require


def direction(gain):
    return 1 if gain>=0.05 else -1 if gain<=-0.05 else 0


def score(groups, estimates, actual, sign):
    perf, error, pp = [], [], []
    same = within = offered = ineffective = missed = multi = 0
    require(all(isfinite(t) and t>0 for t in actual.values()))
    for base, candidates in groups:
        initial = actual[base]
        def change(value):
            return sign*(value-initial)/initial
        for target in candidates:
            guess = change(estimates[target])
            truth = change(actual[target])
            perf.append(abs(estimates[target]-actual[target])/actual[target])
            pp.append(abs(guess-truth))
            same += direction(guess)==direction(truth)
            if direction(truth)==1:
                error.append(abs(guess-truth)/truth)
        if len(candidates)<2:
            continue
        multi += 1
        choice = max(sorted(candidates), key=lambda t: sign*estimates[t])
        best = max([base,*candidates], key=lambda t: sign*actual[t])
        if direction(change(estimates[choice]))==1:
            offered += 1
            ineffective += direction(change(actual[choice]))!=1
        else:
            choice = base
            missed += direction(change(actual[best]))==1
        within += abs(actual[best]-actual[choice])/actual[best] <= .05
    def percentage(values):
        return round(100*median(values), 3) if values else None
    return dict(n=len(perf), direction=same, improved=len(error),
                within20=sum(e<=.20 for e in error), gain_median_pct=percentage(error),
                value_median_pct=percentage(perf), gain_median_pp=percentage(pp),
                selections=multi, within5=within, offered=offered,
                ineffective=ineffective, missed=missed)


def evaluate(name, raw, frozen):
    manifest, groups, predictions = prepare(name, raw)
    require(frozen == manifest)
    actual = {k:float(y) for k,y in parse(name, raw).items()}
    return {m:score(groups, {k: p[i] for k,p in predictions.items()}, actual, SYSTEMS[name][2])
            for i,m in enumerate(METHODS)}
