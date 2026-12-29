"""Rescore synthetic trials without refitting on the evaluation panel."""
from statistics import median

from delta_score import compare, summarize
from serial_lab import SETS, ensure, load, validate
from serial_predict import elapsed, predict

METHODS = ("model","count","no_load","no_before","typical","unchanged")


def select(actual,choice):
    fastest = min(range(3),key=actual.__getitem__)
    baseline = actual[0]
    return dict(index=choice,best=fastest,exact=choice==fastest,
                regret_pct=100*(actual[choice]/actual[fastest]-1),
                saved_pct=100*(1-actual[choice]/baseline),
                possible_pct=100*(1-actual[fastest]/baseline))


def selection_summary(selected):
    return dict(n=len(selected),chosen=sum(r["index"]!=0 for r in selected),
                exact=sum(r["exact"] for r in selected),
                within5=sum(r["regret_pct"]<=5 for r in selected),
                median_regret_pct=median(r["regret_pct"] for r in selected),
                worst_regret_pct=max(r["regret_pct"] for r in selected),
                shorter=sum(r["saved_pct"]>=5 for r in selected),
                longer=sum(r["saved_pct"]<=-5 for r in selected),
                median_saved_pct=median(r["saved_pct"] for r in selected),
                missed=sum(r["index"]==0 and r["possible_pct"]>=5 for r in selected))


def comparison(rec,actual,i,method):
    e = rec["estimates"][i-1]
    return compare(rec["prior"],e[method],actual[0],actual[i])


def assess(tickets,observed):
    summarized,items = {},{}
    for key,rec in tickets.items():
        actual = [elapsed(observed[key],i) for i in range(3)]
        rows = []
        for i,e in enumerate(rec["estimates"],1):
            r = comparison(rec,actual,i,"model")
            r.update(covered=e["low"]<=r["actual"]<=e["high"],tight=e["tight"],
                     width_ms=e["high"]-e["low"])
            rows.append(r)
        items[key] = dict(actual_ms=actual,rows=rows,selection=select(actual,rec["pick"]))
    for method in METHODS:
        summarized[method] = summarize([comparison(tickets[key],row["actual_ms"],i,method)
                                        for key,row in items.items() for i in (1,2)])
    rows = [a for item in items.values() for a in item["rows"]]
    tight = [a for a in rows if a["tight"]]
    chosen = [item["rows"][item["selection"]["index"]-1] for item in items.values()
              if item["selection"]["index"]]
    def good(a):
        return a["direction"]==1 and a["amount_pct"]<=20
    interval = dict(covered=sum(a["covered"] for a in rows),
                    both=sum(all(r["covered"] for r in item["rows"]) for item in items.values()),
                    median_width_ms=median(a["width_ms"] for a in rows),
                    tight=len(tight),tight_good=sum(good(a) for a in tight),
                    other_good=sum(good(a) and not a["tight"] for a in rows))
    selection = {name:selection_summary([select(item["actual_ms"],i) for item in items.values()])
                 for i,name in enumerate(("keep","a","b"))}
    selection["model"] = selection_summary([item["selection"] for item in items.values()])
    selection["model"]["shorter_within20"] = sum(good(a) for a in chosen)
    return dict(methods=summarized,interval=interval,selection=selection),items


def score():
    forecast = load("forecast.json")
    ensure(forecast==predict())
    records = load("runs.json")
    validate(records,"test",9)
    out = {}
    for s in [*SETS,"all"]:
        data = {key:v for key,v in forecast["tickets"].items() if s=="all" or key.startswith(s)}
        summary,items = assess(data,records)
        if s=="all":
            out["rows"] = items
        sensitivity = []
        for i in range(9):
            reduced = {key:v[:i]+v[i+1:] for key,v in records.items()}
            row,_ = assess(data,reduced)
            sensitivity.append(row["methods"]["model"]["shorter"])
        summary["leave_one_round_out"] = sensitivity
        out[s] = summary
    differences = forecast["prose_differences"]
    out["formats"] = dict(n=len(records),same=len(records)-len(differences),
                          missing=sum(r is None for r in differences.values()))
    if differences:
        other = {k:r for k,r in (forecast["tickets"]|differences).items() if r is not None}
        if other:
            out["prose"] = assess(other,records)[0]
    return out
