"""Compare input groups with a synthetic fixed startup cost and a size-dependent cost."""
from statistics import median

from serial_lab import env, ensure, load, order
from delta_score import compare as assess, summarize


GROUPS = ["features","docs","tools","cycle","reports","rest"]


def group(name):
    for prefix,key in zip(("docs/design/features/","docs/","tools/","modules/design_cycle/","reports/"),
                          GROUPS[:-1],strict=True):
        if name.startswith(prefix):
            return key
    return "rest"


def costs():
    local = load("forecast.json")["coefficients"]["N"][0]
    return .003, local


def predict(prior):
    unit,local = costs()
    out = {}
    ensure(list(prior)==GROUPS)
    for key,record in prior.items():
        count,size,_ = record["oracle"].split()
        ensure(len(record["before"])==5 and min(record["before"])>0)
        before = median(record["before"])
        out[key] = dict(historical=int(count)*unit,local=before-local["fixed"]-local["io"]*int(size)/1024)
    return out


def run(prepare):
    prior, trials = {}, {}
    for i, key in enumerate(GROUPS):
        count, kb = 8*(i+1), 24+16*i
        base = .009 + .000006*count*kb
        old, new = base + count*.003, base + .003
        prior[key] = dict(oracle=f"{count} {count*kb*1024} synthetic", before=[old]*5)
        trials[key] = [[[i, (old, new)[i]] for i in ids] for ids in order(key, "field", 12, 2)]
    if prepare:
        return dict(environment=env(), prior=prior, predictions=predict(prior))
    return trials


def score():
    fixed = load("field-forecast.json")
    observations = load("field-runs.json")
    ensure(predict(fixed["prior"])==fixed["predictions"] and list(observations)==GROUPS)
    rows = {}
    for key,groups in observations.items():
        for ids,row in zip(order(key,"field",12,2),groups,strict=True):
            ensure(ids==[i for i,t in row] and all(t>0 for i,t in row))
        real = [median(t for row in groups for i,t in row if i==idx) for idx in (0,1)]
        prior = median(fixed["prior"][key]["before"])
        rows[key] = dict(actual_ms=real,**{m:assess(prior,p,real[0],real[1])
                                             for m,p in fixed["predictions"][key].items()})
    return dict(rows=rows,**{m:summarize([r[m] for r in rows.values()]) for m in ("historical","local")})
