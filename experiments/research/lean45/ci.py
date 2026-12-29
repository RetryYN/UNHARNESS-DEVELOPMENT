"""Offline evaluation of synthetic workflow and job examples."""
from collections import Counter, defaultdict
from functools import lru_cache
import json
from pathlib import Path
import sys

_RESEARCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_RESEARCH / "design"))
from statistics import mean, median

from schedule_wait import Job, scores
import wait22 as wait

FINAL = "finish"
CHECK = 90


def extract(text):
    """Parse JSON workflow examples without executing workflow steps."""
    nodes = {}
    for name, job in json.loads(text)["jobs"].items():
        matrix = job.get("strategy",{}).get("matrix",{})
        if job.get("name") or set(matrix)-{"shard"}:
            raise ValueError("unknown naming or matrix")
        needs = job.get("needs",[])
        names = [name+" ("+str(x)+")" for x in matrix["shard"]] if matrix else [name]
        nodes[name] = (names, [needs] if isinstance(needs,str) else needs)
    return {v:[p for parent in parents for p in nodes[parent][0]]
            for names,parents in nodes.values() for v in names}


def longest(graph, times):
    """Chain costs add, a join waits for the latest required predecessor."""
    @lru_cache(None)
    def end(k):
        return max((end(p) for p in graph[k]),default=0)+times[k]
    return end(FINAL)


def metric(rows):
    return dict(n=len(rows),mae=round(mean(abs(p-y) for p,y in rows),2) if rows else None,
                hit=sum(abs(p-y)<=.2*y for p,y in rows))


def waiting(stream, split, prior=None):
    # Remove entire runs straddling the split from training, retain them as context.
    ends = defaultdict(int)
    for j in stream:
        ends[j.run] = max(ends[j.run],j.completed or 10**12)
    train = [j for j in stream if ends[j.run]<split]
    models = {"local":wait.train_model(train)} if any(map(wait.valid,train)) else {}
    if prior:
        models["prior"] = wait.train_model(prior)
    seen = [(s.queued>0,a>30) for kind,_,_,(s,_,_),a in wait.samples(train) if kind=="job"]
    risk = {k:[] for k in ("base","visible")}
    out = defaultdict(list)
    for kind,_,t,(s,_,x),actual in wait.samples(stream):
        if kind!="job" or t<split:
            continue
        for key in risk:
            outcomes = [y for q,y in seen if key=="base" or q==(s.queued>0)]
            p = (1+sum(outcomes))/(2+len(outcomes))
            risk[key].append((p-(actual>30))**2)
        estimators = dict(constant=3,middle=max(3,s.middle))
        estimators.update({k:model(kind,x) for k,model in models.items()})
        for k,v in estimators.items():
            out[k].append((v,actual))
    return dict(train_jobs=sum(map(wait.valid,train)),
                brier={k:round(mean(v),4) if v else None for k,v in risk.items()}, results={
        k:dict(**scores(pairs),long_hit=sum(a>30 and abs(a-p)<=.2*a for p,a in pairs))
        for k,pairs in out.items()})


def flag(row,node):
    # Only completion events strictly earlier than the checkpoint are visible.
    t,jobs = row
    return jobs[node].completed is not None and jobs[node].completed<t+CHECK


def total(row):
    return row[1][FINAL].completed-row[0]


def checkpoint(graph, history, now):
    """Compare no diagnostic, one binary signal and all signals on identical histories."""
    base = median(map(total,history))
    candidates = sorted(set(graph)-{FINAL})
    def priority(k):
        groups = [[total(r) for r in history if flag(r,k)==x] for x in (True,False)]
        return sum(abs(total(r)-base) for r in history)-sum(
            abs(y-median(g)) for g in groups for y in g)
    key = max(candidates,key=priority)
    use = key if priority(key)>0 else None
    one = [r for r in history if not use or flag(r,key)==flag(now,key)]
    distances = [sum(flag(r,k)!=flag(now,k) for k in candidates) for r in history]
    all_near = [r for r,d in zip(history,distances,strict=True) if d==min(distances)]
    return use, {k:max(CHECK,median(map(total,rows))) for k,rows in
                 (("none",history),("one",one),("all",all_near))}


def elapsed(runs,split):
    records, counts, selected = [], Counter(), Counter()
    for event,graph,jobs in runs:
        if not jobs:
            counts["empty"] += 1
            continue
        t = min(j.created for j in jobs)
        by = {j.name:j for j in jobs}
        if len(by)!=len(jobs) or set(by)!=set(graph):
            counts["shape_mismatch"] += 1
        elif not wait.valid(by[FINAL]) or not all(j.completed is not None and
                (j.status=="skipped" or wait.valid(j)) for j in jobs):
            counts["incomplete"] += 1
        else:
            records.append((event,graph,(t,by)))
    out = defaultdict(list)
    for event,graph,row in records:
        t,_ = row
        if t<split:
            continue
        prior = [a for e,g,a in records if e==event and g==graph and
                 max(j.completed for j in a[1].values())<t]
        history = sorted(prior,key=lambda r:r[1][FINAL].completed)[-10:]
        if len(history)<3:
            counts["no_history"] += 1
            continue
        durations = {k:median(0 if j.status=="skipped" else j.completed-j.created
                              for _,jobs in history for j in [jobs[k]]) for k in graph}
        actual = total(row)
        out["median"].append((median(map(total,history)),actual))
        out["graph"].append((longest(graph,durations),actual))
        if actual>CHECK:
            k,forecast = checkpoint(graph,history,row)
            selected[k or "none"] += 1
            for label,v in forecast.items():
                out[label].append((v,actual))
    return dict(exclusions=counts,eligible=len(records),signals=selected,
                metrics={k:metric(v) for k,v in out.items()})


def panel(meta,data,graphs):
    if len(set(x[0] for x in meta))!=len(meta) or [r[0] for r in data]!=[x[0] for x in meta]:
        raise ValueError("selection changed")
    runs = []
    for (_,_,_,event,version),(rid,rows) in zip(meta,data,strict=True):
        jobs = [Job(rid,1,name,t,s-t if s is not None else None,e,status)
                for name,t,s,e,status in rows]
        runs.append((event,graphs[version],jobs))
    return runs


def report(index,data):
    out = {}
    for k in ("pair","single"):
        meta = index[k]
        runs = panel(meta,data[k],index["graphs"])
        split = meta[len(meta)//2][1]
        out[k] = dict(wait=waiting([j for _,_,jobs in runs for j in jobs],split),
                      elapsed=elapsed(runs,split))
    return out


# Follow-up on new records only. The gate names are specified from the first panel.
GATE = {"pair":("checks","format"),
        "single":("prepare",)}


def state(j,at):
    if j is None or j.created>=at:
        return "unknown"
    if j.completed is not None and j.completed<at:
        return j.status
    return "started" if j.wait is not None and 0<=j.wait<at-j.created else "waiting"


def at_gate(runs,systems,targets,*,lean=False):
    rows,notes = [], Counter()
    gates = GATE[systems]
    for event,graph,jobs in runs:
        if not jobs:
            continue
        rid = jobs[0].run
        by = {j.name:j for j in jobs}
        if not all(k in by and wait.valid(by[k]) for k in (*gates,FINAL)):
            if rid in targets:
                notes["gate_or_final_missing"] += 1
            continue
        when = max(by[k].completed for k in gates)+1
        end = by[FINAL].completed
        if end<=when:
            if rid in targets:
                notes["already_finished"] += 1
            continue
        flag = all(state(by[k],when)=="success" for k in gates)
        signals = () if lean else tuple(state(by.get(k),when) for k in sorted(set(graph)-{FINAL}))
        elapsed_s = when-min(j.created for j in jobs)
        rows.append((rid,event,graph,when,end,flag,signals,elapsed_s))
    out,marks = defaultdict(list),[]
    for rid,event,graph,t,end,flag,signals,elapsed_s in rows:
        if rid not in targets:
            continue
        past = sorted((r for r in rows if r[1]==event and r[2]==graph and r[4]<t),
                      key=lambda r:r[4])[-10:]
        if len(past)<3:
            notes["no_history"] += 1
            continue
        matched = [r for r in past if r[5]==flag]
        methods = {"gate":matched or past}
        if not lean:
            distances = [sum(a!=b for a,b in zip(signals,r[6],strict=True)) for r in past]
            near = [r for r,d in zip(past,distances,strict=True) if d==min(distances)]
            # Post-hoc check: keep the pass/fail criterion, break ties by other signals.
            eligible = [(d,r) for r,d in zip(past,distances,strict=True) if r in (matched or past)]
            closest = min(d for d,_ in eligible)
            methods = {"none":past,**methods,"all":near,
                       "tie_break":[r for d,r in eligible if d==closest]}
        for k,training in methods.items():
            out[k].append((median(r[4]-r[3] for r in training),end-t))
        marks.append(elapsed_s)
        notes["fallback"] += not matched
        notes["pass"] += flag
    paired = {}
    if not lean and marks:
        for ref in ("none","all","tie_break"):
            d = [abs(p-y)-abs(q-y) for (p,y),(q,_) in zip(out[ref],out["gate"],strict=True)]
            paired[ref] = dict(better=sum(x>0 for x in d),worse=sum(x<0 for x in d),
                               without_best=round((sum(d)-max(d))/(len(d)-1),2) if len(d)>1 else None)
    return dict(paired=paired,indexed=len(targets),nonempty=sum(bool(js) and js[0].run in targets for _,_,js in runs),
                notes=notes,checkpoint_median=median(marks) if marks else None,
                scores={k:metric(v) for k,v in out.items()})


def sample(start, count):
    index, data = {"graphs": {}}, {}
    for key,gates in GATE.items():
        graph = {g:[] for g in gates}
        graph.update({"extra": [], FINAL: list(gates)})
        index["graphs"][key] = graph
        index[key], data[key] = [], []
        for rid in range(start,start+count):
            at = rid*200
            jobs = [[g,at,at+2,at+5,"success"] for g in gates]
            jobs += [["extra",at,at+1,at+9,"success"], [FINAL,at+6,at+7,at+20+rid%3,"success"]]
            data[key].append((rid,jobs))
            index[key].append((rid,at,None,"sample",key))
    return index,data


def followup(*,lean=False):
    index,data = sample(1,8)
    more,later = sample(9,6)
    graphs = {**index["graphs"],**more["graphs"]}
    result = {}
    for key in GATE:
        before = panel(index[key],data[key],graphs)
        after = panel(more[key],later[key],graphs)
        ids = {r[0] for r in more[key]}
        if ids & {r[0] for r in index[key]}:
            raise ValueError("reused evaluation IDs")
        runs = before+after
        result[key] = at_gate(runs,key,ids,lean=lean)
    return result


def retries(index,data,evidence):
    out = {}
    for key,entries in evidence.items():
        initial = {j.run:j for _,_,js in panel(index[key],data[key],index["graphs"])
                   for j in js if j.name==FINAL}
        closed = [result for rid,at,result,end in entries if rid in initial and
                  initial[rid].status=="failure" and result in ("success","failure")
                  and initial[rid].completed<at<=end]
        out[key] = dict(second=len(entries),closed=len(closed),recovered=closed.count("success"))
    return out
