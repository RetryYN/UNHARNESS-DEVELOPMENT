"""96. A controlled CPU-demand experiment with serial service, no deadline claims."""
import gc
import json
from random import Random
from statistics import median
import sys
from time import process_time_ns

from study import command, read, TASKS, key, TEST, summary
from trial import adapter
from capacity import capacity

BUDGET=300_000_000
ROUNDS=3


def plans():
    # Two distinct operations per request. One request/system/second.
    point=read("forecast")
    result=[]
    for j,n in enumerate(TEST[:3]):
        for i,s in enumerate(TASKS):
            t=TASKS[(i+j+1)%len(TASKS)]
            jobs=[[s,n,4],[t,n,12]]
            streams=[]
            for task,count,width in jobs:
                multiplier=adapter(task).TASKS[task][1]
                cost=point["mid"][key(task,count,width)]/multiplier/1e6
                lo,hi=point["x"][task]
                streams.append(dict(per_sec=1,ms=cost,x_lo=lo,x_hi=hi))
            inputs=dict(cores=1,utilization=0.7,background_ms=400,systems=1,streams=streams)
            caps=capacity(**inputs)
            low,mid,high=caps["max_systems"]
            if not (1<=low<=mid<=high):
                raise ValueError("infeasible panel")
            result.append(dict(jobs=jobs,inputs=inputs,limit=low,point=mid,optimistic=high))
    return result


def timed(ops,count):
    duration=0
    for _ in range(count):
        for fn,data,w,expected in ops:
            start=process_time_ns()
            y=fn(data,w)
            duration+=process_time_ns()-start
            if y!=expected:
                raise ValueError("incorrect output")
            del y
    return duration


def observe(planned):
    rng=Random(9601)
    order=rng.sample(range(len(planned)),len(planned))
    samples=[None for _ in order]
    enabled=gc.isenabled()
    gc.disable()
    try:
        for idx in order:
            plan=planned[idx]
            ops=[]
            for s,n,w in plan["jobs"]:
                lib=adapter(s)
                data,expected=lib.fixture(s,n)
                ops.append((lib.TASKS[s][0],data,w,expected))
            timed(ops,1)
            seq=[]
            for rep in range(ROUNDS):
                for mode in rng.sample(["limit","point"],2):
                    seq.append([mode,plan[mode],timed(ops,plan[mode])])
            samples[idx]=seq
    finally:
        if enabled:
            gc.enable()
    return dict(order=order,samples=samples,python=sys.version)


def score(planned,results):
    if planned!=plans() or sorted(results["order"])!=list(range(24)) or len(planned)!=24:
        raise ValueError("changed design")
    ratios={"limit":[],"point":[]}
    for p,seq in zip(planned,results["samples"],strict=True):
        if len(seq)!=2*ROUNDS:
            raise ValueError("invalid repetitions")
        for m in ratios:
            values=[t for mode,n,t in seq if mode==m and n==p[m] and type(t) is int and t>0]
            if len(values)!=ROUNDS:
                raise ValueError("unpaired measurement")
            ratios[m].append(median(values)/BUDGET)
    def group(rows):
        return dict(within=summary([x<=1 for x in rows]),peak=max(rows),
                    median_utilized=median(rows),median_room=median(1-x for x in rows),
                    misses=[i for i,r in enumerate(rows) if r>1])
    pairs=list(zip(ratios["point"],ratios["limit"],strict=True))
    return dict(limit=group(ratios["limit"]),point=group(ratios["point"]),
                fixed=sum(a>1>=b for a,b in pairs),regressed=sum(a<=1<b for a,b in pairs),
                median_count_cut=median(1-p["limit"]/p["point"] for p in planned),
                consumed=ratios)


if __name__=="__main__":
    mode = command(sys.argv[1:])
    if mode=="forecast":
        out=plans()
    elif mode=="observe":
        out=observe(read("bundles"))
    elif mode=="score":
        out=score(read("bundles"),read("bundle-obs"))
    else:
        raise SystemExit("forecast | observe | score")
    print(json.dumps(out,separators=(",",":"),allow_nan=False))
