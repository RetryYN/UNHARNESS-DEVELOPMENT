"""Follow-up with fresh loads, the same cost formula and one reference from history."""
from itertools import product
import json
from random import Random
from statistics import median

from pathlib import Path
import sys

_RESEARCH = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_RESEARCH / "lean45/minimum"))
import cost
import score
import trial as t

NEW = (113,233,457,853,1151,1723,2311,3391)
NEAR = tuple(product((128,1024),(4,24)))


def forecast(samples, past=None):
    if past is None:
        past = [score.sample(t.SETS[0]) for _ in range(6)]
    methods = {"original":[],"near":[],"history":[]}
    for j,s in enumerate(t.TASKS):
        fits = [cost.fit({p:median(samples[s][f"{p[0]}/{p[1]}"]) for p in points})
                for points in (cost.POINTS,NEAR)]
        records = [(n,score.truth("cycle",row[8*j+i])) for row in past for i,n in enumerate(t.SETS[0])]
        reference = score.midpoint([{w:(rate,g/n) for w,(rate,g) in x.items()} for n,x in records])
        for n in NEW:
            for arm,fit in zip(("original","near"),fits,strict=True):
                estimates = score.from_times([2*cost.predict(fit,n,w) for w in t.WIDTHS])
                methods[arm].append(list(estimates.values()))
            methods["history"].append([(rate,g*n) for rate,g in reference.values()])
    return methods


def lock():
    jobs = list(product(t.TASKS,cost.POINTS+NEAR))
    Random(5370).shuffle(jobs)
    samples = {s:{} for s in t.TASKS}
    for s,(n,w) in jobs:
        samples[s][f"{n}/{w}"] = t.adapter(s).measure(s,n,w,7)
    return dict(samples=samples,forecast=forecast(samples),python=list(sys.version_info[:3]))


def replay():
    samples = {s:{f"{n}/{w}":[score.synthetic(n,w)]*7 for n,w in cost.POINTS+NEAR}
               for s in t.TASKS}
    fixed = json.loads(json.dumps(dict(samples=samples,forecast=forecast(samples))))
    runs = [score.sample(NEW) for _ in range(6)]
    return compare(fixed, runs)


def compare(fixed, runs, past=None):
    if json.loads(json.dumps(forecast(fixed["samples"], past)))!=fixed["forecast"]:
        raise ValueError("forecast mismatch")
    if len(runs)!=6 or any(len(r)!=64 for r in runs):
        raise ValueError("missing observations")
    data = [[score.truth("cycle",r[j]) for r in runs] for j in range(64)]
    results = {}
    for arm,rows in fixed["forecast"].items():
        pred = [dict(zip(t.OTHERS,row,strict=True)) for row in rows]
        report = score.evaluate(pred,data)
        results[arm] = {k:report[k] for k in ("model","upper","agreement")}
        results[arm]["tasks"] = {s:score.evaluate(pred[8*i:8*i+8],data[8*i:8*i+8])["model"]
                                 for i,s in enumerate(t.TASKS)}
    return results
