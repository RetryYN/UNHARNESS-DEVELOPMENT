"""Exploratory block holdout. Compare seen vs unseen option combinations per pair."""
from hashlib import sha256
from itertools import combinations
from statistics import median
from ext_options import SYSTEMS, parse, digest, require

WAYS = ("addition","unseen","one","three","seen")


def square(keys, i, j):
    pool = set(keys)
    def setbit(key,b):
        return key[:b]+"1"+key[b+1:]
    out = []
    for k in sorted(pool):
        if k[i] == k[j] == "0":
            a,b = setbit(k,i), setbit(k,j)
            t = setbit(a,j)
            if {a,b,t}<=pool:
                out.append((k,a,b,t))
    return out


def split(name, keys, i, j):
    rects = sorted(square(keys,i,j),key=lambda row:digest([name,i,j,row[0]]))
    if len(rects) < 12:
        return
    half = len(rects)//2
    test, probes = rects[:half], rects[half:]
    cold = {k for k in keys if not (k[i]==k[j]=="1")}
    keep = {k for row in test for k in row[:3]}
    eligible = sorted((cold-keep),key=lambda k:digest([i,j,"drop",k]))
    warm = (cold-set(eligible[:half])) | {r[3] for r in probes[:half]}
    require(len(cold)==len(warm) and keep <= cold & warm)
    require(not {r[3] for r in test} & (cold|warm))
    return test,probes[:half],cold,warm


def predict(test, probes, cold, warm):
    from sklearn.tree import DecisionTreeRegressor
    def add(k,a,b,t):
        return cold[a]+cold[b]-cold[k]
    def tree(train):
        order = sorted(train)
        model = DecisionTreeRegressor(random_state=42)
        model.fit([[int(bit) for bit in k] for k in order], [train[k] for k in order])
        return model.predict([[int(bit) for bit in row[3]] for row in test])
    bias = [warm[row[3]]-add(*row) for row in probes[:3]
            if set(row[:3]) <= cold.keys()]
    require(len(bias)==3)
    estimates = []
    for row, first, second in zip(test, tree(cold), tree(warm), strict=True):
        guess = add(*row)
        vals = [guess,first,guess+bias[0],guess+median(bias),second]
        estimates.append([round(float(x),8) for x in vals])
    return estimates


def tickets(name, raw):
    n, dim, _ = SYSTEMS[name]
    values = parse(name,raw)
    require(len(values)==n)
    out = {}
    for i,j in combinations(range(dim),2):
        spec = split(name,values,i,j)
        if spec is None:
            continue
        test,probes,cold,warm = spec
        forecasts = predict(test,probes,{k:float(values[k]) for k in cold},
                            {k:float(values[k]) for k in warm})
        out[f"{i}-{j}"]=(test,forecasts,len(cold))
    return out


def build(data, existing):
    out = {}
    for key in SYSTEMS:
        require(sha256(data[key].encode()).hexdigest()==existing[key]["sha256"])
        t = tickets(key,data[key])
        out[key] = dict(hash=digest(t),pairs=len(t),effects=sum(len(x[0]) for x in t.values()),
                        targets=len({r[3] for rows,_,_ in t.values() for r in rows}))
    return out
