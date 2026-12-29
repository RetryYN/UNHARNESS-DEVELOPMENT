"""Two-worker block compression. No external packages required for offline scoring."""
from concurrent.futures import ThreadPoolExecutor
from random import Random
from statistics import mean, median
from threading import Barrier
from time import perf_counter_ns
import zlib

from replay_model import simulate

SHAPES = {"smallA":[(48,192)], "largeA":[(192,48)], "balanced":[(128,128)],
          "close":[(128,96)], "alternating":[(192,48),(48,192)]}
CASES = {f"{name}-{n}":[pairs[i%len(pairs)] for i in range(n)]
         for name,pairs in SHAPES.items() for n in (1,4,8)
         if n > 1 or name != "alternating"}
PLANS = ("keep", "A", "B", "AB")
METHODS = ("existing", "parallel", "queue")


def check(value):
    if not value:
        raise ValueError("trace, result, or version mismatch")


def dataset():
    raw = {(s, k):Random(f"pages-{s}-{k}").randbytes(1024*k)
           for s in "AB" for k in (48,96,128,192)}
    encoded = {k:zlib.compress(x,6) for k,x in raw.items()}
    return raw, encoded


def wave(workers, inputs, plan, raw, encoded):
    # Release the batch to two dedicated queues at the same clock tick.
    origin = []
    gate = Barrier(3, action=lambda:origin.append(perf_counter_ns()))
    def run(s, keys):
        results, timings = [], []
        gate.wait(timeout=10)
        for key in keys:
            begin = perf_counter_ns()
            result = encoded[key] if s in plan else zlib.compress(raw[key],6)
            end = perf_counter_ns()
            timings.append([begin-origin[0], end-origin[0]])
            results.append(result)
        return timings, results
    jobs = []
    for s, sizes in zip("AB", zip(*inputs)):
        keys = [(s,size) for size in sizes]
        jobs.append((workers.submit(run,s,keys),keys))
    gate.wait(timeout=10)
    results = []
    for job,keys in jobs:
        times, outputs = job.result(timeout=30)
        check(outputs == [encoded[k] for k in keys])
        results.append(times)
    return results


def measure(plans, rounds):
    raw, encoded = dataset()
    rows = {k:{p:[] for p in plans} for k in CASES}
    with ThreadPoolExecutor(max_workers=2) as pool:
        for i in range(rounds):
            rnd = Random(2081+i)
            names = list(CASES)
            rnd.shuffle(names)
            for case in names:
                order = list(plans)
                rnd.shuffle(order)
                for p in order:
                    rows[case][p].append(wave(pool, CASES[case], p, raw, encoded))
    return rows


def pairs(group, n):
    check(len(group)==2 and all(len(stream)==n for stream in group))
    for stream in group:
        prev = 0
        for start,end in stream:
            check(0 <= prev <= start < end)
            prev = end
    return list(zip(*group))


def latency(group, n):
    return mean(max(a[1], b[1]) for a,b in pairs(group,n))


def predict_wave(group, n, plan, parallel):
    times = {m:[] for m in METHODS}
    removed = [0,0]
    for pair in pairs(group,n):
        ends = [end for _,end in pair]
        cuts = [end-start if s in plan else 0 for s,(start,end) in zip("AB",pair)]
        removed = [x+y for x,y in zip(removed,cuts)]
        fixed = [x-y for x,y in zip(ends,cuts)]
        times["existing"].append(simulate(fixed,2,2,False)[0])
        times["parallel"].append(parallel(ends,cuts))
        times["queue"].append(max(end-c for end,c in zip(ends,removed)))
    return {m:mean(values) for m,values in times.items()}


def choose(times, cost):
    # Independent, illustrative objective: minimum retained bytes for a 30% reduction.
    feasible = [p for p in PLANS if times[p] <= .70*times["keep"]]
    return min(feasible, key=lambda p:(cost[p],p)) if feasible else None


def forecast(before, parallel):
    check(before.keys()==CASES.keys())
    _, encoded = dataset()
    out = {}
    for k, inputs in CASES.items():
        groups = before[k]["keep"]
        check(len(groups)==7 and set(before[k])=={"keep"})
        costs = {p:sum(len(encoded[s,size]) for s, sizes in zip("AB",zip(*inputs))
                       if s in p for size in set(sizes)) for p in PLANS}
        rows = {p:[predict_wave(g,len(inputs),p,parallel) for g in groups] for p in PLANS}
        out[k] = {"bytes":costs}
        for method in METHODS:
            t = {p:round(median(r[method] for r in rows[p]),3) for p in PLANS}
            out[k][method] = dict(ns=t, choose=choose(t,costs))
    return out
