"""Search unlabeled numeric axes using only the measured calibration responses."""
import csv
from itertools import combinations, product
import json
from pathlib import Path

from steps32 import METHODS, NEW, RUNS, digest, forecasts, gain, hit, nearest, prev, require, split, table, untouched

OPS = ("sum", "gap", "product", "min", "max")


def inputs(folder, name, steps_lock):
    sha, values, groups = table(folder, name)
    require(sha == steps_lock[name]["source"])
    with (Path(folder)/(name+".csv")).open() as f:
        reader = csv.reader(f)
        next(reader)
        raw = [list(map(float, r[:-1])) for r in reader]
    # The domain is public. Neither the header nor the response is a feature.
    return sha, values, groups, dict(zip(values, raw, strict=True))


def candidates(axes):
    for pair, op, mixed, log_y in product(combinations(axes,2), OPS, (False,True), (False,True)):
        yield (*pair, op, mixed, log_y)


def matrices(x):
    import numpy as np
    levels = [np.unique(a) for a in x.T]
    flags = x[:,[i for i,c in enumerate(levels) if len(c)==2]]
    axes = [i for i,c in enumerate(levels) if len(c)>2]
    require(len(axes) >= 2 and x.min() >= 0)
    joint = np.column_stack([a*b for a,b in combinations(flags.T,2)])
    for i,j,op,mixed,log_y in candidates(axes):
        # Remaining numeric axes are stratified. Search every pair symmetrically.
        cat = [x[:,k] == t for k in axes if k not in (i,j) for t in levels[k]]
        a, b = x[:,i], x[:,j]
        z = {"sum":a+b, "gap":np.abs(a-b), "product":a*b, "min":np.minimum(a,b),
             "max":np.maximum(a,b)}[op]
        terms = np.column_stack([a/a.max(), b/b.max(), a==0, b==0,
                                 z/max(z.max(),1), np.log(z + int(z.min()==0))])
        other = np.column_stack([*cat, *terms.T])
        parts = [flags, other]
        if mixed:
            parts.extend([joint, (flags[:,:,None]*other[:,None,:]).reshape(len(x),-1)])
        label = f"{'log' if log_y else 'raw'}-{op}(x{i},x{j})-{'cross' if mixed else 'add'}"
        yield label, log_y, np.column_stack(parts).astype(float)


def loss(pred, truth):
    return (-sum(hit(p,g) for p,g in zip(pred,truth,strict=True)),
            sum(abs(p-g) for p,g in zip(pred,truth,strict=True)))


def trial(raw, known, roots, base, rest, test):
    import numpy as np
    from sklearn.linear_model import Ridge
    require(len(base)==12 and len(rest)==84 and len(known)==96)
    require(set(known)==set(base+rest) and set(known).isdisjoint(test))
    keys = base+rest+test
    require(all(roots[k] in base for k in rest+test))
    vals = np.array([known[k] for k in base+rest])
    truth = [gain(known[k],known[roots[k]],-1) for k in rest]
    folds = [(list(range(12+i,96,4)), rest[i::4]) for i in range(4)]
    validation = {m:[None]*len(rest) for m in METHODS}
    for indices, hold in folds:
        fit = {k:v for k,v in known.items() if k not in hold}
        f = forecasts(fit,hold,roots,-1)
        for idx,k in zip(indices,hold,strict=True):
            for m,p in zip(METHODS,f[k]["g"],strict=True):
                validation[m][idx-12] = p
    family = {}
    x = np.array([raw[k] for k in keys],dtype=float)
    for label, log_y, features in matrices(x):
        predictions = [None]*84
        y = np.log(vals) if log_y else vals
        for indices, hold in folds:
            keep = np.ones(96,dtype=bool)
            keep[indices] = False
            fit = Ridge(alpha=.1).fit(features[:96][keep], y[keep])
            z = fit.predict(features[indices])
            for idx,k,p in zip(indices,hold,np.exp(z) if log_y else z,strict=True):
                predictions[idx-12] = gain(float(p), known[roots[k]], -1)
        validation[label] = predictions
        family[label] = log_y, features
    # Pre-declared selection rules. No access to test responses.
    losses = {m:loss(v,truth) for m,v in validation.items()}
    choices = {"base5":min(METHODS,key=losses.get),
               "formula":min(family,key=losses.get),
               "expanded":min(losses,key=losses.get),
               "absolute":min(losses,key=lambda m:losses[m][1])}
    predictions = {}
    general = forecasts(known,test,roots,-1)
    for m in sorted(set(choices.values())):
        if m in family:
            log_y, cols = family[m]
            y = np.log(vals) if log_y else vals
            z = Ridge(alpha=.1).fit(cols[:96],y).predict(cols[96:])
            predictions[m] = [gain(float(p),known[roots[k]],-1)
                              for k,p in zip(test,np.exp(z) if log_y else z,strict=True)]
        else:
            predictions[m] = [general[k]["g"][METHODS.index(m)] for k in test]
    return dict(formulas=len(family), selected=choices, n_valid=sum(t>=.05 for t in truth),
                valid_hits={m:-losses[m][0] for m in predictions},
                roots=[roots[k] for k in test], predictions=predictions)


def freeze(folder, out, steps_lock):
    hashes = {}
    for name in NEW:
        sha, rows, groups, raw = inputs(folder, name, steps_lock)
        targets = untouched(name, groups)
        hashes[name] = dict(source=sha, test=digest(targets), plans=[])
        for seed in range(RUNS):
            _, base, rest = split(name,groups,seed)
            roots = {k: nearest(k,[b for b in base if groups[b]==groups[k]]) for k in rest+targets}
            data = trial(raw,prev.observe(rows,base+rest),roots,base,rest,targets)
            hashes[name]["plans"].append(digest(data))
            with (Path(out)/f"{name}-{seed}.json").open("x", encoding="utf-8") as dest:
                dest.write(json.dumps(data))
    return hashes
