"""Measure on a separate local service. No model code enters the receiver."""
import json
from math import ceil
from pathlib import Path
from random import Random
from statistics import median
import sys

from service import run

HERE = Path(__file__).resolve().parent

def plan():
    from integrate import BASE
    from options import build
    grid = build()
    names = {"current", "db", "batch", "db_batch", *grid["pareto"]}
    return dict(baseline=BASE, options={k:grid["outputs"][k] for k in sorted(names)})


RATES = (5, .15)
ROUNDS = 5
METRICS = ("front_p95_s","job_p95_s","write_to_job_p95_s")


def p95(xs):
    return sorted(xs)[ceil(.95*len(xs))-1] if xs else None


def collect():
    PLAN = plan()
    by = []
    for r in range(ROUNDS):
        jobs = [(key,v,t) for key,v in PLAN["options"].items() for t in RATES]
        Random(600+r).shuffle(jobs)
        for key,v,t in jobs:
            config = PLAN["baseline"] | v["change"]
            actual = run(**{k:config[k] for k in ("net","db","period","batch")},tick_ms=t)
            if actual["pending_front"] or actual["rejected"]:
                raise ValueError("cannot compare partially received cohort")
            # SQL completes jobs in increasing ID order. Match the first 120 ticks
            # for job latency, but follow all 240 writes to the final completion.
            sizes = [len(actual[k]) for k in ("front_ms","job_ms","write_ms")]
            if sizes!=[1080,240,240]:
                raise ValueError("incomplete event set")
            row = dict(arm=key,tick_ms=t,repeat=r,pending_jobs=actual["pending_jobs"],
                       front=p95(actual["front_ms"]),job=p95(actual["job_ms"][:240-actual["pending_jobs"]]),
                       overall=p95(actual["write_ms"]),lag=actual["max_lag_ms"])
            by.append(row)
    return by


def summarize(rows):
    PLAN = plan()
    expected = {(t,r,k) for t in RATES for r in range(ROUNDS) for k in PLAN["options"]}
    by = {(v["tick_ms"],v["repeat"],v["arm"]):v for v in rows}
    if set(by)!=expected or len(by)!=len(rows):
        raise ValueError("mismatched series")
    result = {}
    for t in RATES:
        means = {}
        for k,forecast in PLAN["options"].items():
            sample = [by[t,r,k] for r in range(ROUNDS)]
            v = [median(row[field] for row in sample) for field in ("front","job","overall")]
            means[k] = dict(predicted_ms=[round(t*forecast[f],5) for f in METRICS],
                            measured_ms=v,pending=median(row["pending_jobs"] for row in sample),
                            max_lag_ms=max(row["lag"] for row in sample))
        b = means["current"]
        for k,v in means.items():
            v["saved_ms"] = [b[field][2]-v[field][2] for field in ("predicted_ms","measured_ms")]
            p,a = v["saved_ms"]
            v["hit"] = abs(p-a)<=.2*a if a>=.05*b["measured_ms"][2] else None
            v["goal"] = [not PLAN["options"][k]["missed"],
                         v["pending"]==0 and all(v["measured_ms"][i]<=.8*b["measured_ms"][i] for i in (0,1))]
        result[t] = means
    return result


if __name__=="__main__":
    if sys.argv[1:]==["observe"]:
        result = collect()
    elif sys.argv[1:]==["score"]:
        result = summarize(json.load(sys.stdin))
    else:
        raise SystemExit("observe | score")
    print(json.dumps(result,separators=(",",":")))
