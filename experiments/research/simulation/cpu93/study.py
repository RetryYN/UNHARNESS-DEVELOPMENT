"""93-95. CPU multipliers. Unit for timings is ns including the fixture multiplier."""
from collections import defaultdict
from fractions import Fraction
from itertools import product
import json
from math import log,exp
from pathlib import Path
from statistics import median
import sys

HERE=Path(__file__).resolve().parent
SIM=HERE.parent
ROOT = SIM.parent
sys.path[:0] = [str(SIM / "accept86"), str(ROOT / "design"),
                str(ROOT / "lean45/minimum"), str(ROOT / "lean45/order"),
                str(ROOT.parent / "cpu_capacity")]
import cpu86 as old
from cpu86 import TASKS,WIDTHS,key,medians,summary,hit
from adaptive import radius

CAL=(2203,4603,9109,18013,31013,51001)
TEST=(3011,6247,12973,24593,38189,45307)


INPUTS = None
FILES = {
    "../accept86/cpu-pred": "cpu-pred", "../accept86/cpu-obs": "cpu-obs",
    **{k: k for k in ("cal93", "observed", "forecast", "bundles", "bundle-obs",
                       "follow-plan", "follow-cpu", "follow-bundles")},
}


def command(argv):
    import argparse
    global INPUTS
    parser = argparse.ArgumentParser()
    parser.add_argument("action")
    parser.add_argument("--inputs", type=Path, help="local JSON panel, without synthetic fallback")
    args = parser.parse_args(argv)
    INPUTS = args.inputs
    if INPUTS is not None and not INPUTS.is_dir():
        parser.error("expected a local input directory")
    if args.action in {"history", "forecast", "plan", "score", "portfolio"}:
        print("Input: local JSON" if INPUTS else "Input: synthetic (no machine measurements)",
              file=sys.stderr)
    return args.action


def read(name):
    if INPUTS is not None:
        path = (INPUTS / (FILES[name] + ".json")).resolve(strict=True)
        if not path.is_relative_to(INPUTS.resolve()):
            raise ValueError("unexpected input path")
        return json.loads(path.read_bytes())
    from synthetic import sample
    return sample(name, sys.modules[__name__])


def anchors():
    p=read("../accept86/cpu-pred")
    train=medians(p["calibration"],old.CAL)
    obs=medians(read("../accept86/cpu-obs")["samples"],old.TEST)
    return train,obs


def upper(pairs):
    # Retrospective ceiling only: maximize hit count over a single multiplier.
    ratios=[Fraction(y,p) for p,y in pairs]
    return max(sum(4*r<=5*x<=6*r for r in ratios) for x in (4*r/5 for r in ratios))


def delta(values,s,n):
    return values[key(s,n,12)]-values[key(s,n,4)]


def history():
    samples=read("../accept86/cpu-obs")["samples"]
    pred=read("../accept86/cpu-pred")["cpu_ns"]
    actual=medians(samples,old.TEST)
    first={k:median(v[:3]) for k,v in samples.items()}
    last={k:median(v[-3:]) for k,v in samples.items()}
    scatter={k:round(median(abs(t-actual[k]) for t in v)/actual[k],6) for k,v in samples.items()}
    groups=defaultdict(list)
    for i in pred:
        groups[i.rsplit("/",1)[0]].append(i)
    by_group=0
    others={}
    for ids in groups.values():
        by_group+=upper([(pred[i],actual[i]) for i in ids])
        for i in ids:
            others[i]=pred[i]*median(actual[j]/pred[j] for j in ids if i!=j)
    keys=list(samples)
    return dict(single_x_ceiling=upper([(pred[i],actual[i]) for i in keys]),
                per_load_ceiling=by_group,
                point=sum(hit(pred[k],actual[k]) for k in keys),
                stable=sum(hit(first[k],last[k]) for k in keys),
                stable_misses=sum(hit(first[k],last[k]) and not hit(pred[k],actual[k]) for k in keys),
                stable_delta=sum(hit(delta(first,s,n),delta(last,s,n)) for s,n in product(TASKS,old.TEST)),
                quarter_x=[median(actual[k]/pred[k] for k in keys[j:j+48]) for j in range(0,192,48)],
                mad_ratio={str(n):median(scatter[key(s,n,w)] for s,w in product(TASKS,WIDTHS)) for n in old.TEST},
                other_widths=compare(pred,others,actual))


def baseline(s,n,train):
    rows={w:[train[key(s,m,w)] for m in old.CAL] for w in WIDTHS}
    pairs=list(zip(rows[4],rows[12],strict=True))
    center=old.line([(a+b)/2 for a,b in pairs])(n)
    change=old.line([b-a for a,b in pairs])(n)
    return {2:round(old.line(rows[2])(n)),4:round(center-change/2),
            12:round(center+change/2),48:round(old.line(rows[48])(n))}


def level(s,n,w,history):
    # Same workload, same width, four nearest sizes by log distance.
    nearest=sorted(old.CAL+old.TEST,key=lambda m:abs(log(m/n)))[:4]
    return round(n*median(history[key(s,m,w)]/m for m in nearest))


def forecast():
    train,obs=anchors()
    known=train|obs
    read_orig=read('../accept86/cpu-pred')['cpu_ns']
    for s,n in product(TASKS,old.TEST):
        for w,t in baseline(s,n,train).items():
            if t!=read_orig[key(s,n,w)]:
                raise ValueError("baseline mismatch")
    cal=medians(read("cal93"),CAL)
    multipliers={}
    for s in TASKS:
        errors=[abs(log(cal[key(s,n,w)]/level(s,n,w,known))) for n,w in product(CAL,WIDTHS)]
        factor=exp(radius(errors))
        multipliers[s]=[1/factor,factor]
    original,mid,low,high={},{},{},{}
    for s,n in product(TASKS,TEST):
        base=baseline(s,n,train)
        lo,hi=multipliers[s]
        for w in WIDTHS:
            i=key(s,n,w)
            original[i]=base[w]
            mid[i]=level(s,n,w,known)
            low[i],high[i]=mid[i]*lo,mid[i]*hi
    return dict(original=original,mid=mid,low=low,high=high,x=multipliers)


def compare(base,new,actual):
    before={k:hit(base[k],v) for k,v in actual.items()}
    after={k:hit(new[k],v) for k,v in actual.items()}
    return dict(before=summary(list(before.values())),after=summary(list(after.values())),
                fixed=sum(after[k] and not before[k] for k in actual),
                regressed=sum(before[k] and not after[k] for k in actual))


def differences(vals):
    return {s+"/"+str(n):delta(vals,s,n) for s,n in product(TASKS,TEST)}


def score():
    p=read("forecast")
    if p!=forecast():
        raise ValueError("forecast changed")
    actual=medians(read("observed"),TEST)
    b,m,lo,hi=[p[k] for k in ("original","mid","low","high")]
    inside={i:lo[i]<=v<=hi[i] for i,v in actual.items()}
    # Worst-case endpoints for a difference. Bounds do not assume perfect correlation.
    diffbands=[]
    for s,n in product(TASKS,TEST):
        l,r=key(s,n,4),key(s,n,12)
        diffbands.append((lo[r]-hi[l],hi[r]-lo[l],actual[r]-actual[l]))
    strata={}
    for s in TASKS:
        ids=[i for i in actual if i.startswith(s+"/")]
        strata[s]=dict(point=sum(hit(m[i],actual[i]) for i in ids),
                       covered=sum(inside[i] for i in ids),x=p["x"][s],
                       over=sum(actual[i]>hi[i] for i in ids))
    return dict(point=compare(b,m,actual),delta=compare(*map(differences,(b,m,actual))),
                interval=summary(list(inside.values())),per_workload=strata,
                above=sum(actual[i]>hi[i] for i in actual),
                median_full_width=median((hi[i]-lo[i])/m[i] for i in m),
                delta_interval=summary([l<=y<=r for l,r,y in diffbands]),
                delta_cross_zero=sum(l<=0<=r for l,r,y in diffbands))


if __name__=="__main__":
    cmd = command(sys.argv[1:])
    if cmd=="calibrate":
        data=old.collect(CAL,9301)
    elif cmd=="observe":
        data=old.collect(TEST,9401)
    else:
        data={"history":history,"forecast":forecast,"score":score}[cmd]()
    print(json.dumps(data,separators=(",",":"),allow_nan=False))
