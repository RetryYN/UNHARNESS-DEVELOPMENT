"""Development inputs and observation adapter. Neither sees answers."""
import json
import sys
from copy import deepcopy
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0,str(HERE.parent))
import unharness74 as u
import verify74 as v
from diagnose74 import HYPOTHESES, isolate_capacity as baseline
from infer73 import label

FIELDS = ("delivered","dropped","pending","sink_dropped")
NAMES = list(HYPOTHESES.values())
BITS = {label(h):1<<i for i,h in enumerate(HYPOTHESES)}


def counters(values):
    return dict(zip(FIELDS,values,strict=True))


def real():
    f = u.frozen()
    measured = v.unroll(v.synthetic()["controls"])
    cat = [dict(zip(u.FLOW,f["contrasts"][k],strict=True)) for k in NAMES]
    def vec(row):
        return [row[k] for k in FIELDS]
    return [dict(catalogue=list(map(vec,cat)), row=vec(measured[k]),
                 link=vec(measured[NAMES[i & 2]]), receiver=vec(measured[NAMES[i & 1]]), budget=1)
            for i,k in enumerate(NAMES)]


def development():
    rows = real()
    variants = []
    for c in rows:
        variants.append(dict(c,budget=0))
        for i in range(4):
            for value in (None, c["row"][i]+1):
                x = deepcopy(c)
                x["row"][i] = value
                variants.append(x)
    for c in (rows[1],rows[3]):
        for i in range(4):
            x = deepcopy(c)
            x["link"][i] = None
            variants.append(x)
        x = deepcopy(c)
        x["link"][0] = None
        x["link"][2] = 991
        variants.append(x)
    return list({json.dumps(c,sort_keys=True):c for c in rows+variants}.values())


def run_one(fn,c):
    calls = []
    def restore(name):
        calls.append(name)
        if len(calls)>c["budget"]:
            raise AssertionError("excess restoration")
        return counters(c[name])
    cat = dict(zip(NAMES,map(counters,c["catalogue"]),strict=True))
    try:
        r=fn(cat,counters(c["row"]),restore if c["budget"] else None)
    except (KeyError,TypeError,ValueError) as exc:
        return ["error:"+type(exc).__name__,0,calls[0] if calls else "none"]
    mask=sum(BITS[k] for k in r.get("remaining",()))
    return [r["status"],mask,calls[0] if calls else "none"]


if __name__=="__main__":
    rows = development()
    print(json.dumps(dict(cases=rows,old=[run_one(baseline,c) for c in rows]),separators=(",",":")))
