"""A measurement-stability follow-up. Use the same probe model and parameters."""
from hashlib import sha256
from itertools import product
import json
import random
from statistics import median

import blind40 as trial
import probe40 as probe
from score40 import measure_pair

LABELS = ("sequence7","shuffle7","shuffle21")
REPS = 21


def digest(obj):
    return sha256(json.dumps(obj,separators=(",",":"),sort_keys=True).encode()).hexdigest()


def capture(calibrate):
    import runner40
    import tasks40
    desc = {x["id"]:x for x in runner40.cases()+tasks40.cases()}
    keys = list(product(sorted(desc), probe.TRAIN if calibrate else probe.TEST))
    rng = random.Random(40601 if calibrate else 40602)
    # Mix groups of seven consecutive calls into the schedule of single repetitions.
    bundled = {k:rng.randrange(REPS) for k in keys} if calibrate else {}
    result = {}
    for s,d in desc.items():
        if calibrate:
            result[s] = dict(source=d["source"],text=d["text"],samples={},bundled={})
        else:
            result[s] = dict(correct=[d["count"],d["batch"]],samples={})
    for i in range(REPS):
        jobs = [(s,p,1) for s,p in keys]+[(s,p,7) for (s,p),v in bundled.items() if i==v]
        rng.shuffle(jobs)
        for s,p,num in jobs:
            lib = runner40 if s in "ABCD" else tasks40
            values = lib.measure(s,*p,num)
            if len(values)!=num or any(type(x) is not int or x<=0 for x in values):
                raise ValueError("invalid clock")
            target = "bundled" if num==7 else "samples"
            result[s][target].setdefault(trial.encode(p),[]).extend(values)
    return result


def predict(raw, label):
    if label not in LABELS:
        raise ValueError("unknown schedule")
    subset = {}
    for s,r in raw.items():
        points = r["bundled" if label=="sequence7" else "samples"]
        take = REPS if label=="shuffle21" else 7
        if set(points)!=set(map(trial.encode,probe.TRAIN)) or min(map(len,points.values()))<take:
            raise ValueError("incomplete calibration")
        subset[s] = dict(source=r["source"], text=r["text"],
                         samples={k:v[:take] for k,v in points.items()})
    return probe.predict(subset)


def repeatability(obs):
    # Independently split the evaluation runs; later block is the denominator.
    errors = []
    for row in obs.values():
        for n in probe.LOADS:
            def sample(b):
                seq = row["samples"][trial.encode((n,b))]
                if len(seq)!=REPS:
                    raise ValueError("incomplete evaluation")
                return median(seq[:7]), median(seq[-7:])
            a0,b0 = sample(probe.BASE)
            for i in probe.TARGETS:
                a1,b1 = sample(i)
                e = measure_pair(a0,a1,b0,b1)["error"]
                if e is not None:
                    errors.append(e)
    return dict(improved=len(errors),within20=sum(x<=.2 for x in errors))


def reload_keys(obj):
    return json.loads(json.dumps(obj))


def score(raw, locked, obs):
    out = {}
    for label in LABELS:
        pred = predict(raw,label)
        if digest(pred)!=locked[label]:
            raise ValueError("forecast changed")
        out[label]=probe.score(reload_keys(pred),obs)
        out[label]["baseline"]=drift(reload_keys(pred),obs)
    return dict(schedules=out, split=repeatability(obs))


def drift(plans,obs):
    errors = []
    for s,r in plans.items():
        for n in probe.LOADS:
            expected = r["predictions"]["separated"][str(n)]["times"][str(probe.BASE)]
            actual = median(obs[s]["samples"][trial.encode((n,probe.BASE))])
            errors.append(abs(expected/actual-1))
    return dict(count=len(errors), over20=sum(x>.20 for x in errors),
                median_pct=round(100*median(errors),3))
