"""Score only the new eighteen-input layouts. Keep direct and incremental changes separate."""
from statistics import median

from delta_work import runs, REPS, SYSTEMS, load, order
from delta_overlap import INDEX, predict
from delta_score import compare, summarize


def collect(ticket, rows):
    plans = {k:ticket["systems"][k]["plans"] for k in SYSTEMS}
    if [(k,n,p) for k,n,p,groups in rows] != [(k,n,p) for k in SYSTEMS for n,p in order(plans[k])]:
        raise ValueError("missing, duplicated or reordered trials")
    data = {k:{p:[] for p in plans[k]} for k in SYSTEMS}
    for k,n,p,groups in rows:
        layout = [[i for i,t,e in g] for g in groups]
        if sorted(sum(layout, [])) != INDEX or layout != plans[k][p]:
            raise ValueError("changed workload")
        if min(g[0][1] for g in groups) != 0:
            raise ValueError("missing origin")
        for g in groups:
            prev = 0
            for i,t,e in g:
                if not prev <= t < e:
                    raise ValueError("invalid clocks")
                prev = e
        data[k][p].append(max(g[-1][2] for g in groups)/1e6)
    return data


def assess(pairs, pred, series):
    def comparisons(actual):
        return [compare(pred[a], pred[a]-pred[b], actual[a], actual[b]) for a,b in pairs]

    rows = comparisons({k:median(v) for k,v in series.items()})
    rounds, omit = [], []
    for n in range(REPS):
        rounds.append(summarize(comparisons({k:v[n] for k,v in series.items()}))["shorter"])
        omit.append(summarize(comparisons({k:median(v[:n]+v[n+1:]) for k,v in series.items()}))["shorter"])
    return dict(**summarize(rows), rows=rows, by_round=rounds, leave_one_out=omit)


def selection(pred, actual):
    best = min(actual, key=actual.get)
    first = min(pred, key=pred.get)
    return dict(predicted=first, actual=best, regret_pct=100*(actual[first]/actual[best]-1))


def score():
    ticket = load("overlap-forecast.json")
    if ticket != predict():
        raise ValueError("changed forecast or inputs")
    data = collect(ticket, runs(ticket))
    out = {}
    for system, series in data.items():
        actual = {k:median(v) for k,v in series.items()}
        record = out[system] = dict(actual_ms=actual)
        for method in ("overlap", "raw"):
            pred = {k:t[method] for k,t in ticket["systems"][system]["times_ms"].items()}
            record[method] = {key:assess(ticket[key], pred, series) for key in ("direct","changes")}
            record[method]["selection"] = selection(pred, actual)
    return out
