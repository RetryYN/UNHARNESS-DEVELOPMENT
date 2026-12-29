"""Fit on calibration and probes. The separate evaluation stage opens no model data."""
from itertools import product
import json
from pathlib import Path
import random
from statistics import median

import code37
import doc36
import math38 as engine

INITIAL = list(product((128,512,1024),(1,8,32)))
POOL = list(product((67,263,777,1601,2501,3841),(2,5,13,27,61,117)))
LOADS = (97,191,389,769,1027,1537,2053,3071)
WIDTHS = (1,2,4,6,12,24,48,96,128)
TEST = list(product(LOADS,WIDTHS))
BASE = 4
REPS = 7


def encode(p):
    return f"{p[0]}/{p[1]}"


def read(folder, name):
    return json.loads((Path(folder)/f"{name}.json").read_text())


def capture(systems, points, seed):
    from runner40 import measure
    if len(points) != len(set(points)):
        raise ValueError("repeated point")
    all_jobs = list(product(systems,points))
    random.Random(seed).shuffle(all_jobs)
    records = {s:{} for s in systems}
    for s,(n,b) in all_jobs:
        values = measure(s,n,b,REPS)
        if len(values)!=REPS or not all(type(v) is int and v>0 for v in values):
            raise ValueError("invalid clock sample")
        records[s][encode((n,b))] = values
    return records


def values(records, points):
    return {p:median(records[encode(p)]) for p in points}


def extract(text, source):
    doc = doc36.batch_rule(text)
    code = code37.batch_rule(source)
    selected = engine.agree(doc, code)
    return dict(design=doc, code=code, selected=selected,
                relation=f"ceil({selected[0]}/{selected[1]})" if selected else None)


def branch(model):
    return {encode(p):round(engine.predict(model,p), 4) for p in TEST}


def forecast(system, desc, seed_data, pool_data):
    from sklearn.ensemble import ExtraTreesRegressor
    rule = extract(desc["text"],desc["source"])
    initial = values(seed_data, INITIAL)
    models = engine.compete(initial)
    active = engine.challenge(models,POOL,4)
    random_probes = random.Random(3940).sample(POOL,4)
    selected = engine.revise(initial,models,values(pool_data,active))
    control = engine.revise(initial,models,values(pool_data,random_probes))
    data = {**initial, **values(pool_data,active)}
    fixed = engine.fit(data, ("one","n","calls"))
    tree = ExtraTreesRegressor(n_estimators=64, random_state=40, n_jobs=1)
    tree.fit(list(data),list(data.values()))
    guesses = dict(early=branch(models[0]["formula"]),
                   retuned=branch(engine.fit(data, models[0]["terms"])),
                   fixed=branch(fixed), random=branch(control["formula"]),
                   revised=branch(selected["formula"]),
                   tree={encode(p):round(float(v),4) for p,v in zip(TEST,tree.predict(TEST),strict=True)})
    plans = {m:{str(n):engine.recommend({b:pred[encode((n,b))] for b in WIDTHS})
                for n in LOADS} for m,pred in guesses.items()}
    # Numeric simulation is kept as a separate diagnostic when extraction or fit fails.
    eligible = bool(rule["selected"]) and not selected["failed"]
    return dict(id=system, rule=rule, probes=active, random_probes=random_probes,
                first=models[0], fixed=fixed, challenge=selected, control=control,
                proposal=plans["revised"] if eligible else None, choices=plans, guesses=guesses)


def assemble(evidence):
    return {s:forecast(s, row["input"],row["initial"],row["pool"]) for s,row in evidence.items()}


def load_descriptions():
    import runner40
    items = runner40.cases()
    if len(items) != len(set(x["id"] for x in items)):
        raise ValueError("duplicate system")
    return {d["id"]:d for d in items}


def calibrate(systems):
    initial = capture(systems,INITIAL,3800)
    # Commit to the active probe list before collecting any of the alternatives.
    requested = {s:engine.challenge(engine.compete(values(initial[s],INITIAL)),POOL,4)
                 for s in systems}
    pool = capture(systems,POOL,3900)
    return {s:dict(input={k:row[k] for k in ("text","source")}, initial=initial[s],
                   requested=requested[s],pool=pool[s]) for s,row in systems.items()}
