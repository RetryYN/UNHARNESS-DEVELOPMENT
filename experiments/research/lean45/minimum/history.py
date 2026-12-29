"""Evaluate synthetic histories at a shared release checkpoint."""
from collections import defaultdict
from pathlib import Path
import sys

_RESEARCH = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_RESEARCH / "lean45"))
from cost import estimate

import ci


def compare(runs,key,ids):
    gates = ci.GATE[key]
    rows = []
    for event,graph,jobs in runs:
        by = {j.name:j for j in jobs}
        if not all(k in by and ci.wait.valid(by[k]) for k in (*gates,ci.FINAL)):
            continue
        t = max(by[k].completed for k in gates)+1
        end = by[ci.FINAL].completed
        if end>t:
            bits = tuple(ci.state(by[k],t)=="success" for k in gates)
            rows.append((end,t,event,graph,jobs[0].run,bits))
    pairs = defaultdict(list)
    for end,t,event,graph,rid,bits in rows:
        if rid not in ids:
            continue
        past = sorted(((e,e-u,flags) for e,u,a,g,_,flags in rows if a==event and g==graph and e<t),
                      key=lambda r:r[0])[-10:]
        if len(past)<3:
            continue
        history = [(all(mask),s) for _,s,mask in past]
        for limit in (1,3,5,10):
            pairs[str(limit)].append((estimate(history,all(bits),limit),end-t))
        if len(gates)>1:
            for i,k in enumerate(gates):
                pairs[k].append((estimate([(mask[i],s) for _,s,mask in past],bits[i]),end-t))
    ref = ci.at_gate(runs,key,ids)
    if ci.metric(pairs["10"])!=ref["scores"].get("gate",ci.metric([])):
        raise ValueError("reference drift")
    ref["ablation"] = {k:ci.metric(v) for k,v in pairs.items()}
    return ref


def replay():
    panels = [ci.sample(1,6), ci.sample(7,6), ci.sample(13,6)]
    graphs = {k:v for i,_ in panels for k,v in i["graphs"].items()}
    result = {}
    for key in ci.GATE:
        runs = [r for index,data in panels for r in ci.panel(index[key],data[key],graphs)]
        ids = [x[0] for i,_ in panels for x in i[key]]
        if len(set(ids))!=len(ids):
            raise ValueError("overlapping runs")
        result[key] = compare(runs,key,{r[0] for r in panels[-1][0][key]})
    return result
