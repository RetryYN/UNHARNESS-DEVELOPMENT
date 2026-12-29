"""97-98. Fixed-band chronological correction and equal-count control."""
from fractions import Fraction
import json
from math import exp, log
from statistics import median
from random import Random
import sys

import study
from study import TASKS,WIDTHS,medians,key,summary,read,old
from capacity import capacity
import bundles
from trial import adapter

NEW=(3481,7891,15733,23003,36013,49433)


def original():
    history=study.anchors()
    known=history[0]|history[1]
    return {key(s,n,w):study.level(s,n,w,known)
            for s in TASKS for n in NEW for w in WIDTHS}


def targets():
    ref=original()
    bounds=read("forecast")["x"]
    plans=[]
    for j,n in enumerate(NEW[:3]):
        for i,s in enumerate(TASKS):
            t=TASKS[(i+j+4)%8]
            jobs=[[s,n,4],[t,n,12]]
            streams=[]
            for a,m,w in jobs:
                cost=ref[key(a,m,w)]/adapter(a).TASKS[a][1]/1e6
                lo,hi=bounds[a]
                streams.append(dict(per_sec=1,ms=cost,x_lo=lo,x_hi=hi))
            caps=capacity(cores=1,utilization=.7,background_ms=400,systems=1,streams=streams)
            plans.append(dict(jobs=jobs,ms=sum(s["ms"] for s in streams),
                              limit=caps["max_systems"][0],center=caps["max_systems"][1]))
    total=sum(p["limit"] for p in plans)
    scale=Fraction(total,sum(p["center"] for p in plans))
    quota=[p["center"]*scale for p in plans]
    order=sorted(range(len(plans)),key=lambda i:-(quota[i]%1))
    extra=set(order[:total-sum(map(int,quota))])
    for i,p in enumerate(plans):
        # The existing paired runner calls the second arm "point". Here it is
        # the constant discount, never the uncut center.
        p["point"]=int(quota[i])+(i in extra)
    if min(min(p["point"],p["limit"]) for p in plans)<1 or sum(p["point"] for p in plans)!=total:
        raise ValueError("unbalanced profiles")
    return plans


def simulate(observed, ref):
    # Update after observing all four widths. No target or sibling width enters its own forecast.
    actual=medians(observed,NEW)
    expected=[(s,n) for s in TASKS for n in NEW]
    Random(9701).shuffle(expected)
    observed_order=[i for i in actual]
    order=[key(s,n,w) for s,n in expected for w in WIDTHS]
    if order!=observed_order:
        raise ValueError("chronology mismatch")
    ratios=[]
    moved={}
    for s,n in expected:
        x=exp(.75*median(ratios[-2:])) if ratios else 1.0
        ids=[key(s,n,w) for w in WIDTHS]
        for i in ids:
            moved[i]=ref[i]*x
        ratios.append(median(log(actual[i]/ref[i]) for i in ids))
    return moved


def count(y,p):
    bounds=read("forecast")["x"]
    flags={i:bounds[i[0]][0]<=v/p[i]<=bounds[i[0]][1] for i,v in y.items()}
    return flags


def roll_score(p,obs):
    actual=medians(obs,NEW)
    m=simulate(obs,p)
    before,after=[count(actual,t) for t in (p,m)]
    def diff(v):
        return {(s,n):study.delta(v,s,n) for s in TASKS for n in NEW}
    return dict(points=study.compare(p,m,actual),changes=study.compare(*map(diff,(p,m,actual))),
                coverage_before=summary(list(before.values())),coverage_after=summary(list(after.values())),
                fixed=sum(after[i] and not before[i] for i in actual),
                regressed=sum(before[i] and not after[i] for i in actual))


def equal_score(plans,obs):
    if plans!=targets() or sorted(obs["order"])!=list(range(24)) or len(obs["samples"])!=24:
        raise ValueError("unexpected plans")
    r={}
    for mode,label in [("limit","range"),("point","flat")]:
        util=[]
        for p,seq in zip(plans,obs["samples"],strict=True):
            v=[t for name,n,t in seq if name==mode and n==p[mode] and type(t) is int and t>0]
            if len(seq)!=6 or len(v)!=3:
                raise ValueError("incomplete timing")
            util.append([t/bundles.BUDGET for t in v])
        r[label]=dict(allocated=sum(p[mode] for p in plans),
                      expected_ms=sum(p[mode]*p["ms"] for p in plans),
                      within=summary([median(v)<=1 for v in util]),
                      rounds_over=sum(t>1 for v in util for t in v),
                      median_utilized=median(median(v) for v in util),
                      misses=[i for i,v in enumerate(util) if median(v)>1])
    a,b=[set(r[k]["misses"]) for k in ("flat","range")]
    r.update(fixed=len(a-b),regressed=len(b-a),
             equal_profiles=sum(p["limit"]==p["point"] for p in plans))
    return r


def score():
    locked=read("follow-plan")
    if locked!={"reference":original(),"plans":targets()}:
        raise ValueError("changed forecast")
    return dict(chronological=roll_score(locked["reference"],read("follow-cpu")),
                control=equal_score(locked["plans"],read("follow-bundles")))


if __name__=="__main__":
    mode = study.command(sys.argv[1:])
    if mode=="plan":
        out=dict(reference=original(),plans=targets())
    elif mode=="cpu":
        out=old.collect(NEW,9701)
    elif mode=="bundles":
        out=bundles.observe(read("follow-plan")["plans"])
    elif mode=="score":
        out=score()
    else:
        raise SystemExit("plan | cpu | bundles | score")
    print(json.dumps(out,separators=(",",":")))
