"""Post-hoc changes of holdout and measurement budget. Keep original scores untouched."""
from hashlib import sha256
from statistics import median
from ext_options import METHODS, SYSTEMS, digest, forecast, parse, plan, require
from ext_options_score import score


def compare(name, actual, seed, thin=False):
    train, groups, omitted = plan(name if seed == 0 else [name, seed], actual.keys())
    targets = [k for _, cases in groups for k in cases]
    require(len(omitted) + len(targets) == len(actual)//5)
    if thin:
        # Here the three regression models see only 5 times the number of option columns.
        n = 5*SYSTEMS[name][1]
        train = sorted(train, key=lambda k:digest(["budget",seed,name,k]))[:n]
        # The linear models and CART ignore the single-option pair fields.
        # Supply a reference in the training set, discard the addition result.
        proxy = [(train[0], {k:(train[0],train[0]) for k in targets})]
        estimates = forecast({k:actual[k] for k in train}, proxy)
    else:
        estimates = forecast({k:actual[k] for k in train}, groups)
    return {m:score(groups, {k:p[i] for k,p in estimates.items()}, actual, SYSTEMS[name][2])
            for i,m in enumerate(METHODS) if not thin or i != 0}


def summary(rows):
    def limits(v):
        return [round(x, 3) for x in (min(v),median(v),max(v))]
    ans = {}
    for m in rows[0]:
        cells = [r[m] for r in rows]
        ans[m] = {k:limits([s[k] for s in cells]) for k in ("gain_median_pct","value_median_pct","n","improved")}
        for num, den in (("within20","improved"), ("within5","selections"), ("direction","n")):
            ans[m][num+"_pct"] = limits([100*s[num]/s[den] for s in cells])
    return ans


def run(data, frozen, main):
    out = {}
    for name in SYSTEMS:
        raw = data[name]
        require(sha256(raw.encode()).hexdigest() == frozen[name]["sha256"])
        actual = {k:float(v) for k,v in parse(name,raw).items()}
        require(compare(name,actual,0) == main[name])
        draws = [compare(name,actual,i) for i in range(1,21)]
        thin = [compare(name,actual,i,True) for i in range(1,21)]
        diffs = [s["cart"]["within20"]-s["addition"]["within20"] for s in draws]
        out[name] = dict(normal=summary(draws), small=summary(thin),
                         cart_vs_addition=[sum(x>0 for x in diffs),diffs.count(0),sum(x<0 for x in diffs)])
    return out
