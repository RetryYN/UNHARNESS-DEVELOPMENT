"""92. Three scheduling policies on a new, common cohort."""
from hashlib import sha256
import json
from pathlib import Path
import sys

import accept
from check90 import mask
from check91 import compare, compact
import engine91 as engine

DIGEST="b1c64a773f720dc81e0f2a3f2b3a59957374cbef7bf00770263ab9b477f9a350"


def sealed(path):
    raw=path.read_bytes()
    if sha256(raw).hexdigest()!=DIGEST:
        raise ValueError("input changed")
    rows=json.loads(raw)
    if len(rows)!=240:
        raise ValueError("missing case")
    return rows


def forecast(bags):
    if len(bags)!=240 or any(mask(d)!=d for d in bags):
        raise ValueError("expected 240 masked inputs")
    result=[]
    for d in bags:
        fixed,original=engine.resolve(d)
        after,deferred=engine.resolve(d,True)
        if after!=fixed:
            raise ValueError("unexpected network feedback")
        result.append([fixed,compact(fixed,original),compact(fixed,deferred),
                       compact(*engine.resolve(d,True,protect=True))])
    return result


def score(cases, predictions, observed):
    bags=[mask(c) for c in cases]
    prior={accept.token(mask(r)) for r in accept.inputs()+accept.read("reveal90")+accept.read("reveal91")}
    keys={accept.token(b) for b in bags}
    if keys & prior or len(keys)!=240 or bags!=accept.read("bags92") or predictions!=forecast(bags):
        raise ValueError("unexpected overlap or replay mismatch")
    result={}
    for col,label in ((2,"retry_last"),(3,"before_revoke")):
        obs=[[r[0],r[1],r[col]] for r in observed]
        pred=[[p[0],p[1],p[col]] for p in predictions]
        pair=compare(cases,pred,obs)
        result["received"]=pair.pop("received")
        pair["predicted"]=pair.pop("deferred")
        success=[tuple(accept.actual_choice(row,d["until"])!="none" for row in (o[1],o[2]))
                 for d,o in zip(cases,obs,strict=True)]
        pair["solvable_gained"]=sum(not a and b for a,b in success)
        pair["solvable_lost"]=sum(a and not b for a,b in success)
        result[label]=pair
    return result


if __name__=="__main__":
    mode=sys.argv[1]
    if mode=="mask":
        out=[mask(c) for c in sealed(Path(sys.argv[2]))]
    elif mode=="forecast":
        out=forecast(accept.read("bags92"))
    elif mode=="observe":
        from replay86 import run
        from reorder import delayed
        from barrier import reschedule
        out=[[accept.token(c),run(c),run(delayed(c)),run(reschedule(c))] for c in sealed(accept.HERE/"reveal92.json")]
    elif mode in ("score","check"):
        out=score(sealed(accept.HERE/"reveal92.json"),accept.read("pred92"),accept.read("obs92"))
        if mode=="check":
            if out!=accept.read("results92"):
                raise ValueError("92 mismatch")
            print("92 matched")
            sys.exit()
    else:
        raise SystemExit("mask FILE | forecast | observe | score | check")
    print(json.dumps(out,separators=(",",":")))
