"""Compare two equal-budget training designs; 1 and 3 extra probes are separate."""
from statistics import median
from ext_novel import WAYS, tickets, build
from ext_options import SYSTEMS, parse, require
from ext_options_score import direction


def summarize(rows):
    out = {}
    for i, method in enumerate(WAYS):
        pairs = [(actual, predicted[i]) for actual,predicted in rows]
        inc = [100*abs(y-p)/abs(y) for y,p in pairs if direction(y)==1]
        both = [100*abs(y-p)/abs(y) for y,p in pairs if direction(y)!=0]
        out[method] = dict(n=len(rows),improved=len(inc),
                           within20=sum(x<=20 for x in inc),
                           median_pct=round(median(inc),3) if inc else None,
                           moved=len(both),moved_within20=sum(x<=20 for x in both),
                           matched=sum(direction(y)==direction(p) for y,p in pairs),
                           median_pp=round(median(100*abs(y-p) for y,p in pairs),4))
    return out


def score(data, manifest, old):
    require(manifest == build(data, old))
    out = {}
    for key,(_,_,sign) in SYSTEMS.items():
        t = tickets(key,data[key])
        actual = {k:float(v) for k,v in parse(key,data[key]).items()}
        combined, details = [], {}
        for pair,(test,estimates,budget) in t.items():
            rows = []
            for (base,_,_,target),est in zip(test,estimates,strict=True):
                ref = actual[base]
                rows.append((sign*(actual[target]-ref)/ref,[sign*(v-ref)/ref for v in est]))
            details[pair]=dict(training=budget,scores=summarize(rows))
            combined.extend(rows)
        out[key] = dict(summary=summarize(combined), pairs=details)
    return out
