"""Optional numerical search over alternative workload cost models."""
from pathlib import Path
import sys

_RESEARCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_RESEARCH / "design"))
import random
from statistics import median
from time import process_time_ns

import blind40 as b
import math38 as m
import score40
from repeat40 import digest

FIXED = ("one", "n", "calls")


def capture(points, seed):
    import runner40
    import tasks40
    jobs = [(s,p) for s in points for p in points[s]]
    random.Random(seed).shuffle(jobs)
    data = {s:{} for s in points}
    for s,p in jobs:
        lib = runner40 if s in "ABCD" else tasks40
        data[s][b.encode(p)] = lib.measure(s,*p,b.REPS)
    return data


def calibrate():
    data = capture(dict.fromkeys("ABCDEF",b.INITIAL),4501)
    probes = {s:m.challenge(m.compete(b.values(x,b.INITIAL)),b.POOL,4) for s,x in data.items()}
    more = capture(probes,4502)
    return {s:dict(initial=r,pool=more[s]) for s,r in data.items()}


def predict(row, search):
    initial = b.values(row["initial"],b.INITIAL)
    if not search:
        return {"fix9":b.branch(m.fit(initial,FIXED))},False
    models = m.compete(initial)
    extra = b.values(row["pool"],m.challenge(models,b.POOL,4))
    decision = m.revise(initial,models,extra)
    return dict(search9=b.branch(models[0]["formula"]),
                fix13=b.branch(m.fit({**initial,**extra},FIXED)),
                search13=b.branch(decision["formula"])),decision["failed"]


def plan(row):
    small,_ = predict(row,False)
    others,held = predict(row,True)
    guesses = {**small,**others}
    choices = {name:{str(n):m.recommend({w:x[b.encode((n,w))] for w in b.WIDTHS})
                     for n in b.LOADS} for name,x in guesses.items()}
    return dict(guesses=guesses,choices=choices,held=held)


def score(data,obs):
    plans = {s:plan(row) for s,row in data.items()}
    def group(keys,methods):
        if not keys:
            return {}
        return {k:score40.evaluate(keys,k,plans,obs) for k in methods}
    all_ids = "".join(plans)
    out = {ids:group(ids,plans["A"]["guesses"]) for ids in (all_ids,*all_ids)}
    for flag in (True,False):
        ids = "".join(s for s,r in plans.items() if r["held"]==flag)
        out["held" if flag else "released"] = dict(ids=ids,**group(ids,["search13"]))
    return out


def bench(data):
    # Optional local cost check. Fixed inputs, identical prediction grid, no capture.
    def once(search):
        t = process_time_ns()
        for row in data.values():
            init = b.values(row["initial"],b.INITIAL)
            if search:
                ms = m.compete(init)
                extra = b.values(row["pool"],m.challenge(ms,b.POOL,4))
                formula = m.revise(init,ms,extra)["formula"]
            else:
                formula = m.fit(init,FIXED)
            b.branch(formula)
        return (process_time_ns()-t)/1e6
    for mode in (False,True):
        once(mode)
    return {name:median(once(mode) for _ in range(7))
            for mode,name in enumerate(("fix9_ms","search13_ms"))}


def replicas(locks, medians):
    keys = sorted(map(b.encode,b.TEST))
    out = []
    for frozen,times in zip(locks,medians,strict=True):
        raw = frozen["raw"]
        if digest({s:plan(r) for s,r in raw.items()})!=frozen["digest"]:
            raise ValueError("replica forecast changed")
        obs = {s:dict(samples={k:[v] for k,v in zip(keys,seq,strict=True)}) for s,seq in times.items()}
        out.append(score(raw,obs))
    return out
