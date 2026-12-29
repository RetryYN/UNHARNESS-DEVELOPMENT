"""91. New cohort. Freeze equal-prior modes before replaying both contracts."""
from hashlib import sha256
import json
from pathlib import Path
import sys

import accept
from check90 import mask
from cpu86 import summary
import engine91 as engine
from engine91 import base, joint

DIGEST="3c398bdaefb7389c732edef200bfbcf6420e78aada9df7aeef5314a08f7d4535"


def sealed(path):
    raw=path.read_bytes()
    if sha256(raw).hexdigest()!=DIGEST:
        raise ValueError("input changed")
    rows=json.loads(raw)
    if len(rows)!=240:
        raise ValueError("missing case")
    return rows


def compact(fixed,counts):
    v=joint.describe(fixed,counts)
    return [v["starts"],v["action"],v["support"],v["possibilities"]]


def forecast(bags):
    if len(bags)!=240 or any(mask(d)!=d for d in bags):
        raise ValueError("expected 240 masked inputs")
    result=[]
    for d in bags:
        fixed,original=engine.resolve(d)
        after,deferred=engine.resolve(d,True)
        if after!=fixed:
            raise ValueError("unexpected network feedback")
        result.append([fixed,compact(fixed,original),compact(fixed,deferred)])
    return result


def score(cases, predictions, observed):
    bags=[mask(c) for c in cases]
    prior={accept.token(mask(r)) for r in accept.inputs()+accept.read("reveal90")}
    keys={accept.token(b) for b in bags}
    if keys & prior or len(keys)!=240 or bags!=accept.read("bags91") or predictions!=forecast(bags):
        raise ValueError("unexpected overlap or replay mismatch")
    return compare(cases,predictions,observed)


def compare(cases,predictions,observed):
    flags={"received":[],"deferred":[]}
    effects={a:{"gained":0,"lost":0,"earlier":0,"later":0} for a in base.ACTIONS}
    for d,p,obs in zip(cases,predictions,observed,strict=True):
        if accept.token(d)!=obs[0]:
            raise ValueError("unpaired observations")
        for j,key in enumerate(flags,1):
            starts,action,support,n=p[j]
            actual=obs[j]
            answer=accept.actual_choice(actual,d["until"])
            guess=joint.rows(p[0],starts)
            hit=guess==actual and answer==action
            flags[key].append(dict(family=d["family"], top=hit, action=answer==action,
                certain=hit and support==n, false_certain=not hit and support==n,
                head=all(guess[a][8]==actual[a][8] for a in base.ACTIONS),
                timing=all(guess[a][9]==actual[a][9] for a in base.ACTIONS)))
        for a,counts in effects.items():
            before,after=obs[1][a][9],obs[2][a][9]
            if before!=after:
                metric=("gained" if before is None else "lost" if after is None
                        else "earlier" if after<before else "later")
                counts[metric]+=1
    def report(group):
        families=sorted({f["family"] for f in group})
        return dict(**{k:summary([f[k] for f in group]) for k in ("top","action","certain","head","timing")},
                    false_certain=sum(f["false_certain"] for f in group),
                    strata={g:summary([f["top"] for f in group if f["family"]==g]) for g in families},
                    misses=[i for i,f in enumerate(group) if not f["top"]])
    pairs=list(zip(*flags.values(),strict=True))
    return dict(**{k:report(v) for k,v in flags.items()},effects=effects,
                gained=sum(not a["top"] and b["top"] for a,b in pairs),
                lost=sum(a["top"] and not b["top"] for a,b in pairs))


if __name__=="__main__":
    mode=sys.argv[1]
    if mode=="mask":
        out=[mask(c) for c in sealed(Path(sys.argv[2]))]
    elif mode=="forecast":
        out=forecast(accept.read("bags91"))
    elif mode=="observe":
        from replay86 import run
        from reorder import delayed
        out=[[accept.token(c),run(c),run(delayed(c))] for c in sealed(accept.HERE/"reveal91.json")]
    elif mode in ("score","check"):
        out=score(sealed(accept.HERE/"reveal91.json"),accept.read("pred91"),accept.read("obs91"))
        if mode=="check":
            if out!=accept.read("results91"):
                raise ValueError("91 mismatch")
            print("91 matched")
            sys.exit()
    else:
        raise SystemExit("mask FILE | forecast | observe | score | check")
    print(json.dumps(out,separators=(",",":")))
