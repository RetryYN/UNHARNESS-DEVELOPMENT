"""Reuse the scoring and measurement contract with unseen evaluation loads."""
from collections import Counter
from itertools import product
import json
from random import Random
from statistics import median
from time import process_time_ns

from pathlib import Path
import sys

_RESEARCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_RESEARCH / "lean45/minimum"))
sys.path.insert(0, str(_RESEARCH / "lean45/order"))
import cost
import score
import trial as t

HISTORY = t.SETS[0]
ORDER = (4,2,7,0,5,1,3,6)
BUDGETS = (1,2,4,8,16,24,48)
LOADS = (107,223,431,809,1087,1621,2183,3251)
NEW = "IJ"
ALL = t.TASKS+NEW



def _samples(ids, loads):
    return [{s:[[[score.synthetic(n,w)]*7 for w in t.WIDTHS] for n in loads]
             for s in ids} for _ in range(6)]


def read(name):
    """Deterministic examples. No historic captures or machine details."""
    if name == "times":
        return _samples(ALL,LOADS)
    if name == "locked":
        points = {s:[[score.synthetic(n,w)]*7 for n,w in cost.POINTS] for s in ALL}
        extra = _samples(NEW,HISTORY)
        return dict(points=points,extra=extra,digest=digest(plans(points,extra)))
    raise ValueError("unknown sample")


def profile(samples,limit):
    scaled = []
    for r,i in list(product(range(6),ORDER))[:limit]:
        x = score.truth("cycle",samples[r][i])
        scaled.append({w:(rate,g/HISTORY[i]) for w,(rate,g) in x.items()})
    return score.midpoint(scaled)


def old_samples():
    runs = [score.sample(HISTORY) for _ in range(6)]
    return {s:[r[j*8:j*8+8] for r in runs] for j,s in enumerate(t.TASKS)}


def source_only(old):
    # B and D include several passes per timed region.
    rows = []
    for s,samples in old.items():
        k = t.adapter(s).TASKS[s][1]
        rows.append({w:(rate,g/k) for w,(rate,g) in profile(samples,48).items()})
    return score.midpoint(rows)


def forecast(samples,points,loads):
    profiles = {str(k):profile(samples,k) for k in BUDGETS}
    out = {key:[{w:(rate,g*n) for w,(rate,g) in ref.items()} for n in loads]
           for key,ref in profiles.items()}
    if points:
        rates = cost.fit(dict(zip(cost.POINTS,map(median,points),strict=True)))
        out["four"] = [score.from_times([2*cost.predict(rates,n,w) for w in t.WIDTHS]) for n in loads]
    return out


def summarize(plans,observed):
    out = {}
    for key,guesses in plans.items():
        counts = Counter()
        for guess,rows in zip(guesses,observed,strict=True):
            for truth in rows:
                score.mark(counts,guess,truth)
        out[key] = counts
    return out


def eligible(rows,margin=.03):
    full = rows["48"]
    return [k for k in BUDGETS if
            rows[str(k)]["saved_hit"] + margin*full["improved"] >= full["saved_hit"]]


def development():
    import transfer
    old = old_samples()
    results = []
    for p,loads in enumerate((t.SETS[1],transfer.NEW)):
        runs = [score.sample(loads) for _ in range(6)]
        rows = {str(k):Counter() for k in BUDGETS}
        for j,s in enumerate(t.TASKS):
            observed = [[score.truth("cycle",r[8*j+i]) for r in runs] for i in range(8)]
            for k,v in summarize(forecast(old[s],None,loads),observed).items():
                rows[k].update(v)
        results.append(rows)
    return results


def budgets(results):
    return [min(set.intersection(*(set(eligible(rows,m)) for rows in results))) for m in (.03,0)]

def sample(s,n,widths):
    """Each sample has the same timing boundary as trial.run in study 53."""
    if s in NEW:
        from blind56 import make
        work,expected,close = make(s,n)
        factor = 1
    else:
        lib = t.adapter(s)
        fn,factor,*_ = lib.TASKS[s]
        data,expected = lib.fixture(s,n)
        work,close = lambda w:fn(data,w),lambda:None
    try:
        out = {w:[] for w in widths}
        for w in out:
            if work(w)!=expected:
                raise ValueError("warmup")
        for w in widths:
            start = process_time_ns()
            result = [work(w) for _ in range(factor)]
            dt = process_time_ns()-start
            if dt<=0 or any(v!=expected for v in result):
                raise ValueError("timer or output mismatch")
            out[w].append(dt)
            del result
        return out
    finally:
        close()


def measure(ids,loads,seed):
    for r in range(6):
        jobs = list(product(ids,loads))
        rng = Random(seed+r)
        rng.shuffle(jobs)
        rows = {s:[None]*len(loads) for s in ids}
        for j,(s,n) in enumerate(jobs):
            order = [t.WIDTHS[k] for k in t.layout("cycle",seed+100*r+j,0)]
            times = sample(s,n,order)
            rows[s][loads.index(n)] = [times[w] for w in t.WIDTHS]
        yield rows


def plans(points,extra):
    old = old_samples()
    source = source_only(old)
    out = {}
    for s in ALL:
        samples = old[s] if s in old else [r[s] for r in extra]
        out[s] = forecast(samples,points[s],LOADS)
        if s in NEW:
            out[s]["source"] = [{w:(r,g*n) for w,(r,g) in source.items()} for n in LOADS]
    return out


def digest(data):
    from hashlib import sha256
    return sha256(json.dumps(data,separators=(",",":")).encode()).hexdigest()


def lock():
    points = {s:[sample(s,n,[w]*7)[w] for n,w in cost.POINTS] for s in ALL}
    extra = list(measure(NEW,HISTORY,5610))
    return dict(points=points,extra=extra,digest=digest(plans(points,extra)),python=list(sys.version_info[:3]))


def write_json(obj):
    print(json.dumps(obj,separators=(",",":")))
