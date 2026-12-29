"""90. Seal all branches before revealing any same-second ordering."""
from hashlib import sha256
import json
from pathlib import Path
import sys

import accept
import joint90 as joint
from cpu86 import summary

DIGEST = "f8592a7726bc33a53d981ffece561d1d8887830c442da2f05831e2b5f0b8f456"


def sealed(path):
    raw = path.read_bytes()
    if sha256(raw).hexdigest()!=DIGEST:
        raise ValueError("unexpected input")
    cases = json.loads(raw)
    if len(cases)!=180:
        raise ValueError("incomplete panel")
    return cases


def mask(c):
    return {k:(sorted(v) if k=="messages" else v) for k,v in c.items() if k!="family"}


def forecast(bags):
    if len(bags)!=180 or any(d!=mask(d) for d in bags):
        raise ValueError("only canonical inputs allowed")
    return [joint.predict(d) for d in bags]


def score(cases, forecasts, obs):
    bags = [mask(d) for d in cases]
    if bags!=accept.read("bags90") or forecasts!=forecast(bags):
        raise ValueError("input or forecast mismatch")
    flags, questions = [], 0
    families = {}
    for i,(d,pred,y) in enumerate(zip(cases, forecasts, obs, strict=True)):
        if accept.token(d)!=y[0]:
            raise ValueError("case mismatch")
        truth = y[1]
        act = accept.actual_choice(truth,d["until"])
        old = joint.base.forecast(bags[i],False)
        prev = old==truth and joint.base.choice(old)==act
        def exact(node):
            return joint.rows(pred["flow"],node["starts"])==truth and node["action"]==act
        node, q = pred["top"], pred["ask"]
        after = node
        if q:
            questions += 1
            after = pred["yes" if joint.answer(d["messages"], q) else "no"]
        flags.append(dict(old=prev, certain=node["unique"] and exact(node),
                          top=exact(node), action=node["action"]==act,
                          after_one=after["unique"] and exact(after),
                          false_certain=node["unique"] and not exact(node),
                          false_after=after["unique"] and not exact(after)))
        families.setdefault(d["family"],[]).append(flags[-1])
    def tally(group):
        return {k:summary([f[k] for f in group]) for k in ("old","certain","top","action","after_one")}
    return dict(all=tally(flags), questions=questions,
                distinct_bags=len({accept.token(b) for b in bags}),
                prior_bags=len({accept.token(b) for b in bags} & {accept.token(mask(d)) for d in accept.inputs()}),
                by_family={k:tally(v) for k,v in families.items()},
                false_certain=sum(f["false_certain"] for f in flags),
                false_after=sum(f["false_after"] for f in flags),
                transition={key:{"gains":sum(f[key] and not f["old"] for f in flags),
                                 "losses":sum(f["old"] and not f[key] for f in flags)}
                            for key in ("certain","top","after_one")},
                misses=[i for i,f in enumerate(flags) if not f["top"]])


if __name__=="__main__":
    mode = sys.argv[1]
    if mode=="mask":
        out = [mask(d) for d in sealed(Path(sys.argv[2]))]
    elif mode=="forecast":
        out = forecast(accept.read("bags90"))
    elif mode=="observe":
        from replay86 import run
        out = [[accept.token(d),run(d)] for d in sealed(accept.HERE/"reveal90.json")]
    elif mode in ("score","check"):
        out = score(sealed(accept.HERE/"reveal90.json"), accept.read("pred90"), accept.read("obs90"))
        if mode=="check":
            if out!=accept.read("results90"):
                raise ValueError("90 mismatch")
            print("90 matched")
            sys.exit()
    else:
        raise SystemExit("mask FILE | forecast | observe | score | check")
    print(json.dumps(out,separators=(",",":")))
