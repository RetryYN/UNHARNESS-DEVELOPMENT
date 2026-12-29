"""Nested measurements. Extended formula searches use optional numerical packages."""
from collections import Counter, defaultdict
from itertools import combinations, product
from pathlib import Path
import sys

_RESEARCH = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_RESEARCH / "lean45"))
sys.path.insert(0, str(_RESEARCH / "design"))
import random
from statistics import median
import ablate
import blind40 as b
import cost
import math38 as m
from repeat40 import digest
from score40 import measure_pair, verdict

ORDER = [(1024,1),(1024,32),(128,32),(128,1),(512,1),(512,32),(1024,8),(128,8),(512,8)]
LOADS = (103,211,401,787,1061,1597,2161,3163)
SYSTEMS = "ABCDEFGH"
CONFIRM = (121,239,463,839,1123,1667,2251,3347)


def models(row):
    init = b.values(row["initial"],b.INITIAL)
    for size in range(2,10):
        data = {k:init[k] for k in ORDER[:size]}
        p,q = cost.fit(data)
        yield "two"+str(size),dict(n=p,calls=q)
        if size>=3:
            yield "three"+str(size),m.fit(data,ablate.FIXED)
    ranked = m.compete(init)
    probes = b.values(row["pool"],m.challenge(ranked,b.POOL,4))
    yield "search9",ranked[0]["formula"]
    yield "search13",m.revise(init,ranked,probes)["formula"]


def plans(raw,loads):
    return {s:{key:[[round(m.predict(f,(n,w)),4) for w in b.WIDTHS] for n in loads]
               for key,f in models(row)} for s,row in raw.items()}


def tally(pred,observed,loads):
    out = {}
    for s,methods in pred.items():
        rows = defaultdict(Counter)
        for i,n in enumerate(loads):
            truth = {w:observed[s][b.encode((n,w))] for w in b.WIDTHS}
            choices = {"always6":6, "always12":12, "always24":24, "none":None}
            for key,table in methods.items():
                t = dict(zip(b.WIDTHS,table[i],strict=True))
                choices[key] = m.recommend(t)
                for w in b.WIDTHS:
                    if w==4:
                        continue
                    r = measure_pair(t[4],t[w],truth[4],truth[w])
                    rows[key]["improved"] += r["improved"]
                    rows[key]["hits"] += r["improved"] and r["error"]<=.2
            for key,w in choices.items():
                rows[key]["loads"] += 1
                rows[key]["possible"] += m.recommend(truth) is not None
                rows[key][verdict(w,truth)] += 1
                rows[key]["slower"] += w is not None and truth[w]>truth[4]
        out[s] = rows
    return out


def combine(rows,ids):
    total = defaultdict(Counter)
    for row in rows:
        for s in ids:
            for key,v in row[s].items():
                total[key].update(v)
    return total


def collect(points,seed):
    import runner40
    import tasks40
    import targets
    jobs = [(s,k) for s in SYSTEMS for k in points[s]]
    random.Random(seed).shuffle(jobs)
    samples = {s:{} for s in SYSTEMS}
    for s,p in jobs:
        lib = runner40 if s in "ABCD" else tasks40 if s in "EF" else targets
        times = lib.measure(s,*p,b.REPS)
        if len(times)!=b.REPS or min(times)<=0:
            raise ValueError("incomplete measurement")
        samples[s][b.encode(p)] = [median(times),sum(times)]
    return samples


def freeze(seed,loads=LOADS):
    init = collect(dict.fromkeys(SYSTEMS,b.INITIAL),seed)
    def values(batch):
        return {k:[x[0]] for k,x in batch.items()}
    extra = {s:m.challenge(m.compete(b.values(values(v),b.INITIAL)),b.POOL,4) for s,v in init.items()}
    pool = collect(extra,seed+1)
    raw = {s:dict(initial=values(init[s]),pool=values(pool[s])) for s in SYSTEMS}
    clocks = {s:[sum(init[s][b.encode(k)][1] for k in ORDER[:n]) for n in ((2,3,9) if loads==LOADS else (2,3,4,6,9))]+
               [sum(x[1] for x in (*init[s].values(),*pool[s].values()))] for s in SYSTEMS}
    return dict(raw=raw,cpu_ns=clocks,digest=digest(plans(raw,loads)))


def observe(seed,loads=LOADS):
    points = list(product(loads,b.WIDTHS))
    obs = collect(dict.fromkeys(SYSTEMS,points),seed+2)
    return {s:[row[b.encode(k)][0] for k in points] for s,row in obs.items()}


def validate(locks,actual,loads=LOADS):
    keys = list(map(b.encode,product(loads,b.WIDTHS)))
    results = []
    for lock,times in zip(locks,actual,strict=True):
        pred = plans(lock["raw"],loads)
        if digest(pred)!=lock["digest"]:
            raise ValueError("altered forecast")
        obs = {s:dict(zip(keys,row,strict=True)) for s,row in times.items()}
        results.append(tally(pred,obs,loads))
    return results


def stability(frozen, times):
    """Post-hoc per-load agreement across independent confirmations."""
    cnt = Counter()
    for s in SYSTEMS:
        for i,n in enumerate(CONFIRM):
            actual = []
            for lock,trial in zip(frozen,times,strict=True):
                sample = lock["raw"][s]["initial"]
                rates = cost.calibrate(lambda n,w: sample[b.encode((n,w))][0])
                slim = cost.recommend(rates,n,b.WIDTHS)
                other = m.fit(b.values(sample,b.INITIAL),ablate.FIXED)
                full = m.recommend({w:m.predict(other,(n,w)) for w in b.WIDTHS})
                cnt["same_plan"] += slim==full
                v = len(b.WIDTHS)
                actual.append(dict(zip(b.WIDTHS,trial[s][i*v:(i+1)*v],strict=True)))
            labels = list(map(m.recommend,actual))
            cnt["width_varies"] += len(set(labels))>1
            cnt["possible_varies"] += len(set(x is None for x in labels))>1
            for a,d in combinations(labels,2):
                cnt["pairs"] += 1
                cnt["same_minimum"] += a==d
                cnt["same_possibility"] += (a is None)==(d is None)
            cnt["fixed_minimum_max"] += max(Counter(labels).values())
            cnt["fixed_possibility_max"] += max(Counter(x is None for x in labels).values())
            for w in b.WIDTHS:
                if w==4:
                    continue
                gains = [r[4]-r[w] for r in actual if (r[4]-r[w])/r[4]>=.05]
                cnt["improvements"] += len(gains)
                # The largest overlap among closed acceptance intervals
                # must contain a left endpoint. No estimates are trained on these.
                cnt["fixed_gain_max"] += max((sum(2*g<=2*h<=3*g for g in gains)
                                             for h in gains), default=0)
                for a,d in combinations(gains,2):
                    cnt["gain_pairs"] += 2
                    cnt["same_gain"] += (5*abs(a-d)<=d)+(5*abs(a-d)<=a)
            pooled = {w:median(r[w] for r in actual) for w in b.WIDTHS}
            cnt["pooled_possible_"+s] += m.recommend(pooled) is not None
    cnt["cpu_ns"] = [sum(t[i] for lock in frozen for t in lock["cpu_ns"].values()) for i in range(6)]
    return cnt
