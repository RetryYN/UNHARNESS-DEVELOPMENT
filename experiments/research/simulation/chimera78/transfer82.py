"""82. Transfer active measurement to the 73 diagnostic model without acting on the system."""
from collections import Counter
from functools import lru_cache
from pathlib import Path
import json
import sys

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import infer73 as old
from evaluate73 import read


def summarize(r):
    return (r["first"],r["status"]=="unique",len(r["seen"])-len(old.INITIAL))


def fit(limit,budget):
    e = old.Engine(limit=limit)
    # Predict what the 73 planner would do for each modeled world.
    # No receiver output or true label enters planning.
    prior = {c:summarize(e.infer(e.outputs[c].__getitem__,budget=budget)) for c in e.candidates}

    @lru_cache(None)
    def solve(pool,left,protect):
        used = budget-left
        # Relative to the initial observations, a leaf identifies one first pick
        # and counts as conclusive only if it contains just one possible cause.
        options = []
        if not protect or all((not prior[c][1] or len(pool)==1)
                              and (prior[c][0]!=c or pool[0]==c) for c in pool):
            options.append(((int(len(pool)==1),1,0),None))
        can_read = left and (protect!="strict" or all(used < prior[c][2] for c in pool))
        if can_read:
            for k in old.FORWARD:
                groups = e.partitions(pool,k)
                if len(groups)==1:
                    continue
                children = [solve(child,left-1,protect) for child in groups.values()]
                if any(s is None for s in children):
                    continue
                scores = [sum(col) for col in zip(*(s[0] for s in children))]
                scores[2] -= len(pool)
                options.append((tuple(scores),k))
        return max(options,key=lambda s:s[0]) if options else None

    def decide(measure,protect):
        seen = {k:measure(k) for k in old.INITIAL}
        pool = tuple(c for c in e.candidates if all(e.outputs[c][k]==v for k,v in seen.items()))
        for left in range(budget,0,-1):
            if not pool:
                break
            step = solve(pool,left,protect)
            if step is None:
                raise ValueError("no permitted plan")
            k = step[1]
            if k is None:
                break
            value = measure(k)
            seen[k] = value
            pool = e.partitions(pool,k).get(value,())
        if not pool:
            return None,False,len(seen)-len(old.INITIAL)
        return pool[0],len(pool)==1,len(seen)-len(old.INITIAL)

    # Populate the decision tree before opening the measured rows.
    for c in e.candidates:
        for protect in (False, "hits", "strict"):
            decide(e.outputs[c].__getitem__,protect)
    return e,decide,solve.cache_info().currsize


def score(limit,budget):
    engine,decide,nodes = fit(limit,budget)
    groups, losses = {}, []
    for truth in engine.candidates:
        row = read(truth)
        if engine.outputs[truth]!=row:
            raise ValueError(("unexpected receiver result",truth,row))
        measure = row.__getitem__
        base = summarize(engine.infer(measure,budget=budget))
        runs = dict(previous=base, maximize=decide(measure,False), keep_hits=decide(measure,"hits"), protected=decide(measure,"strict"))
        for method,(first,certain,n) in runs.items():
            if certain and first!=truth or n>budget:
                raise ValueError((method,truth))
            gain, lost = base[0]!=truth and first==truth, base[0]==truth and first!=truth
            if method in ("protected","keep_hits") and (lost or (base[1] and not certain) or (method=="protected" and n>base[2])):
                raise ValueError(("regression",truth))
            if lost or (base[1] and not certain):
                losses.append(dict(method=method,truth=old.label(truth),first=old.label(first)))
            for key in ("all","size"+str(len(truth))):
                stats = groups.setdefault(key,{}).setdefault(method,Counter())
                stats.update(rows=1, first=int(first==truth), unique=int(certain), reads=n,
                             rescued=int(gain), harmed=int(lost), lost_unique=int(base[1] and not certain),
                             gained_unique=int(not base[1] and certain), more_reads=int(n>base[2]))
    return dict(limit=limit,budget=budget,states=nodes,groups=groups,losses=losses)


if __name__=="__main__":
    print(json.dumps([score(n,b) for n,b in ((2,2),(3,3),(4,3))],sort_keys=True,indent=2))
