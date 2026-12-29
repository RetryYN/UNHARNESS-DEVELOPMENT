"""Replay a prefix and unseen tail. Store counts only."""
from collections import OrderedDict
from statistics import mean, median

from ext_cache import BASES, FILES, HALF, METHODS, SIZES, WINDOW, change, digest, forecast, read_keys


def replay(keys, cap, initial=()):
    live = OrderedDict.fromkeys(initial)
    if len(live) > cap:
        raise ValueError("invalid state")
    misses = 0
    for key in keys:
        if key in live:
            live.move_to_end(key)
        else:
            if len(live) == cap:
                live.popitem(last=False)
            live[key] = None
            misses += 1
    return misses, live


def measure(paths, frozen):
    out = {}
    for ds, path in zip(FILES, paths, strict=True):
        keys = read_keys(path, ds, 2*HALF)
        if forecast(keys[:HALF]) != frozen[ds]:
            raise ValueError("different input prefix or settings")
        windows, states = {}, {}
        for c in SIZES:
            observed, state = replay(keys[:HALF], c)
            if observed != frozen[ds]["misses"][str(c)]:
                raise ValueError("stack distance mismatch")
            states[c] = state
            values = []
            for i in range(HALF, 2*HALF, WINDOW):
                m, state = replay(keys[i:i+WINDOW], c, state)
                values.append(m)
            windows[str(c)] = values
        switches = {str(b): {str(b*(2**k)):replay(keys[HALF:], b*(2**k), states[b])[0]
                             for k in (1, 2)} for b in BASES}
        out[ds] = dict(sha256=digest(keys), misses=windows, switch=switches)
    return out


def summarize(rows):
    large = [row for row in rows if row["gain"]*20 >= row["before"]]
    out = dict(n=len(rows), improved=len(large))
    for method in METHODS:
        err = [abs(r["pred"][method]-r["gain"]) for r in rows]
        relative = [abs(r["pred"][method]-r["gain"])/r["gain"] for r in large]
        out[method] = dict(mae=round(mean(err), 3),
                           decisions=sum((r["pred"][method]*20 >= r["pred_base"]) ==
                                         (r["gain"]*20 >= r["before"]) for r in rows),
                           within20=sum(e <= .2 for e in relative),
                           median_pct=round(100*median(relative), 3) if large else None)
    return out


def score(data, fixed):
    if set(data) != set(fixed) or set(data) != set(FILES):
        raise ValueError("missing dataset")
    out = {}
    for ds, raw in data.items():
        past = {int(k):v for k,v in fixed[ds]["misses"].items()}
        windows = {int(k):v for k,v in raw["misses"].items()}
        if sorted(windows) != SIZES or sorted(past) != SIZES:
            raise ValueError("capacity mismatch")
        for c in SIZES:
            if len(windows[c]) != HALF // WINDOW or any(not 0 < x <= WINDOW for x in windows[c]):
                raise ValueError("window bounds")
        if any(any(a < b for a, b in zip(windows[i], windows[j], strict=True))
               for i,j in zip(SIZES, SIZES[1:])):
            raise ValueError("miss curve not monotone")
        warm, switch, blocks, expected = [], [], [], []
        for b in BASES:
            for k in (1, 2):
                c = b*(2**k)
                p = change(past, b, k)
                expected.append(dict(base=b, target=c, reduction=p))
                before = sum(windows[b])
                row = dict(base=b, target=c, pred_base=past[b], pred=p, before=before)
                warm.append(dict(**row, gain=before-sum(windows[c])))
                adjusted = raw["switch"][str(b)][str(c)]
                if not sum(windows[c]) <= adjusted <= before:
                    raise ValueError("invalid deployment count")
                switch.append(dict(**row, gain=before-adjusted))
                for m,n in zip(windows[b], windows[c], strict=True):
                    blocks.append(dict(pred_base=past[b]/5, pred={x:y/5 for x,y in p.items()},
                                       before=m, gain=m-n))
        if expected != fixed[ds]["forecasts"]:
            raise ValueError("forecast changed")
        out[ds] = dict(rows=warm, main=summarize(warm), switch=summarize(switch),
                       windows=summarize(blocks))
    out["pooled"] = summarize([row for ds in FILES for row in out[ds]["rows"]])
    return out
