"""Optional comparison for the before-revoke design. Never infer an answer."""
from collections import Counter
import json
import sys

import engine91 as engine
from engine91 import base, joint


def ask(d, reply=None):
    """Select a single observation using only the schedule, never a receiver."""
    if reply is not None and type(reply) is not bool:
        raise ValueError("expected a boolean answer")
    d = dict(d, messages=sorted(d["messages"]))
    fixed, counts = engine.resolve(d, True, protect=True)
    q = None
    if len(counts)>1:
        orders, questions = joint.orders(d["messages"], d["until"])
        yes = [Counter() for _ in questions]
        for batches in orders:
            events = [e for g in batches for e in g]
            pos = joint.rank(events)
            trial = dict(d,messages=engine.before_revoke(events))
            starts = tuple(base.first(trial,fixed[i//2][-1],i%2,True) for i in range(4))
            for i,(t,a,b) in enumerate(questions):
                if pos[t,a]<pos[t,b]:
                    yes[i][starts] += 1
        best = (0,max(counts.values()))
        for question,part in zip(questions,yes,strict=True):
            sides = [part, counts-part]
            merit = (sum(c.total() for c in sides if len(c)==1),sum(max(c.values()) for c in sides))
            if merit>best:
                best, q, branches = merit, question, sides
    if reply is not None:
        if q is None:
            raise ValueError("no comparison pending")
        counts = branches[0 if reply else 1]
    status = "certain" if len(counts)==1 else "review"
    return dict(status=status, question=q, answer=reply, top=joint.describe(fixed,counts),
                execution_authorized=False)


def retrospective():
    import accept
    from check90 import mask
    from check92 import sealed
    cases = sealed(accept.HERE/"reveal92.json")
    actual = accept.read("obs92")
    stats = Counter()
    for d,p,obs in zip(cases,accept.read("pred92"),actual,strict=True):
        if accept.token(d)!=obs[0]:
            raise ValueError("mismatched case")
        if p[3][2]==p[3][3]:
            continue
        stats["pending"] += 1
        view = mask(d)
        trial = ask(view)
        if trial["top"]["starts"]!=p[3][0]:
            raise ValueError("baseline changed")
        q = trial["question"]
        if q is None:
            continue
        stats["asked"] += 1
        observed = joint.answer(d["messages"],q)
        follow = ask(view,observed)
        t = follow["top"]
        if t["unique"]:
            ok = (joint.rows(p[0],t["starts"])==obs[3] and
                  t["action"]==accept.actual_choice(obs[3],d["until"]))
            stats["resolved" if ok else "wrong"] += 1
    return {k:stats[k] for k in ("pending","asked","resolved","wrong")}


if __name__=="__main__":
    if sys.argv[1:]==["--retrospective"]:
        out=retrospective()
    elif sys.argv[1:] in ([],["--yes"],["--no"]):
        out=ask(json.load(sys.stdin),None if len(sys.argv)==1 else sys.argv[1]=="--yes")
    else:
        raise SystemExit("review92.py [--yes | --no] < case.json | --retrospective")
    print(json.dumps(out,indent=2))
