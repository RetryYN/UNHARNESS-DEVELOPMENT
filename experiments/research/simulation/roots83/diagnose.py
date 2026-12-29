"""83–85. Diagnose receipt boundaries, retaining all still-compatible assignments."""
from functools import lru_cache
from pathlib import Path
import json
import sys

SIM = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SIM),str(SIM.parents[2]/"modules/design_cycle")]
import infer73 as old
from trace60 import locate

# Directed responsibility boundaries. An upstream multiplicity propagates
# through several counters. Only a *new* local increment adds another cause.
BOUNDARIES = (
    ("restart","requests","attempts"),
    ("charge","final","billed"),
    ("notify","final","delivered"),
    ("display","delivered","signals"),
)
BLOCKS = ("shared","waiting","leak")
PRIORITY = ("delivered","attempts","routes","pending","stale")
STAGES = ("previous","boundary","focused","one_more","deep")


def balance(r):
    """Invert a fully specified count profile. Never divide by a blocked input."""
    causes = set()
    if r["requests"]==2:
        causes.add("intake")
    if r["routes"]==0:
        causes.add("shared")
    elif r["routes"]==1:
        causes.add("failover")
    if not r["attempts"]:
        if r["routes"]:
            causes.add("leak" if r["pending"] else "waiting")
        front = tuple(k for k in BLOCKS if k in causes)
    else:
        for name,a,b in BOUNDARIES:
            if r[b] > r[a]:
                causes.add(name)
        if r["stale"]:
            causes.add("late")
        front = tuple(k for k in old.FACTORS if k in causes and
                      k in ("intake","restart","charge","notify","display"))
    return front, tuple(k for k in old.FACTORS if k in causes)


@lru_cache(None)
def responsibility(factor):
    info = locate(factor)
    if factor=="failover":
        return dict(boundary="主経路停止・予備残存",action=info["action"])
    return {k:info[k] for k in ("feature","at","boundary","step","action","document")}


@lru_cache(None)
def planner(limit):
    return old.Engine(limit)


# Upper bounds on the number of faults must not justify declaring hidden
# faults absent. Collapse equivalent profiles only for measurement selection.
CAT = planner(len(old.FACTORS))
PARTS = {}
for candidate, vector in CAT.outputs.items():
    PARTS.setdefault(tuple(vector[k] for k in old.FIELDS), []).append(candidate)
PROFILES = tuple(dict(zip(old.FIELDS, key, strict=True)) for key in PARTS)
GROUPS = tuple(tuple(g) for g in PARTS.values())
REFS = tuple(balance(row) for row in PROFILES)
INDEX = {(key,v):frozenset(i for i,r in enumerate(PROFILES) if r[key]==v)
         for key in old.FIELDS for v in {r[key] for r in PROFILES}}


def compatible(seen):
    pool = set(range(len(PROFILES)))
    for key,v in seen.items():
        if v is not None:
            pool.intersection_update(INDEX.get((key,v),()))
    return tuple(sorted(pool))


def next_read(pool):
    return next((k for k in PRIORITY if len({PROFILES[i][k] for i in pool})>1),None)


def signatures(pool, index):
    return sorted({REFS[i][index] for i in pool})


def narrow(seen, measure, more, target):
    pool = compatible(seen)
    steps = []
    for _ in range(more):
        if not pool or None in seen.values() or len(signatures(pool,target))<=1:
            break
        k = next_read(pool)
        if k is None:
            break
        seen[k] = measure(k)
        new = compatible(seen)
        steps.append(dict(field=k, value=seen[k], before=len(pool), after=len(new)))
        pool = new
    return pool, steps


def lookup(measure, mode="focused", limit=4, budget=3):
    """No access to injected factors. Read only the requested counters."""
    if mode not in STAGES:
        raise ValueError("unknown stage")
    if mode=="boundary":
        seen = {k:measure(k) for k in old.INITIAL}
        more = budget
    else:
        seen = dict(planner(limit).infer(measure,budget=budget)["seen"])
        more = {"previous":0,"focused":1,"one_more":1,"deep":2}[mode]
    initial = tuple(seen)
    pool, extra = narrow(seen,measure,more,0 if mode=="focused" else 1)
    return dict(seen=seen, initial=initial, extra=extra, pool=pool)


def assignments(pool):
    return sorted((c for i in pool for c in GROUPS[i]),key=CAT_ORDER.__getitem__)


CAT_ORDER = {c:i for i,c in enumerate(CAT.candidates)}


def explain(seen):
    """Check every supplied field. A missing counter is distinct from a measured zero."""
    if not isinstance(seen,dict) or set(seen)-set(old.FIELDS):
        raise ValueError("unknown field")
    if any(v is not None and (type(v) is not int or v<0) for v in seen.values()):
        raise ValueError("invalid count")
    gaps = [k for k in old.INITIAL if k not in seen]+[k for k,v in seen.items() if v is None]
    pool = compatible(seen)
    common = dict(seen=seen,execution_authorized=False)
    if not pool:
        return dict(common,status="unmodeled",next="観測範囲・単位・契約とモデルを照合")
    if gaps:
        return dict(common,status="missing",remeasure=gaps)
    front, profiles = (signatures(pool,i) for i in (0,1))
    certain = set.intersection(*(set(c) for c in profiles))
    worlds = assignments(pool)
    latent = {k for i in pool for c in GROUPS[i] for k in c if k not in REFS[i][1]}
    return dict(common,status="localized" if len(front)==1 else "review",
                focus=front, visible=profiles, possible_assignments=len(worlds),
                masked_possible=sorted(latent), next_counter=next_read(pool),
                boundaries={k:responsibility(k) for k in sorted(certain)})


if __name__=="__main__":
    print(json.dumps(explain(json.load(sys.stdin)),ensure_ascii=False,indent=2))
