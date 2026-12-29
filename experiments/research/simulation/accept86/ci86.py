"""Predict run lifetime at creation. Only completed past runs have durations."""
from statistics import median
from cpu86 import hit, summary

SPLITS = {"code-health":100, "harness-check":174}
MODELS = ("median15", "median5", "median40", "band15", "band40",
          "busy_median15", "busy_band40")


def features(rows, now):
    # No durations from outstanding or simultaneous requests. The number of
    # earlier starts still in flight is observable. No conclusion is used.
    done = [(end, end-t, level) for t,end,level in rows if end < now]
    done.sort(key=lambda p:p[0])
    return done, sum(t < now <= end for t,end,_ in rows)


def estimate(past, level, model):
    if model.startswith("busy_"):
        matching = [p for p in past if min(p[2],2)==min(level,2)]
        if len(matching) >= 5:
            past = matching
        model = model[5:]
    size = int(model[6:] if model.startswith("median") else model[4:])
    values = [v for _,v,_ in past[-size:]]
    if not values:
        return None
    mid = median(values)
    if model.startswith("median"):
        return mid
    options = {p for v in values for p in ((4*v+4)//5, 6*v//5)} | {round(mid)}
    return min(options, key=lambda p:(-sum(hit(p,v) for v in values), abs(p-mid), p))


def walk(seq, split):
    if not 20 < split < len(seq) or any(type(s) is not int or type(e) is not int or e<=s
                                        for s,e in seq) or any(b[0]<a[0] for a,b in zip(seq,seq[1:])):
        raise ValueError("invalid history")
    cutoff = seq[split][0]
    train, rows, predictions = [], [], []
    for i,(start,end) in enumerate(seq):
        past, busy = features(rows, start)
        rows.append((start,end,busy))
        if i < split:
            if end < cutoff and len(past) >= 20:
                train.append(({m:estimate(past,busy,m) for m in MODELS}, end-start))
            continue
        if i == split:
            def loss(m):
                return (sum(not hit(p[m],y) for p,y in train), sum(abs(p[m]-y) for p,y in train))
            model = min(MODELS, key=loss)
        predictions.append([estimate(past,busy,model), estimate(past,busy,MODELS[0])])
    return model, predictions


def score(seq, split):
    if len(seq) != 200:
        raise ValueError("missing observations")
    model, pred = walk(seq, split)
    flags = [[p is not None and hit(p,end-start) for p in pair]
             for pair,(start,end) in zip(pred,seq[split:],strict=True)]
    actual = [e-s for s,e in seq[split:]]
    return dict(model=model, test=summary([a for a,b in flags]), median15=summary([b for a,b in flags]),
                fixed=sum(a and not b for a,b in flags), regressed=sum(b and not a for a,b in flags),
                median_seconds=median(actual),
                median_ape=median(abs(p[0]-y)/y for p,y in zip(pred,actual) if p[0] is not None))
