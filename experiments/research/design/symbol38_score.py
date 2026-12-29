"""Compare only the committed forecasts; check identical historical controls."""
from pathlib import Path
import json
from statistics import mean

from symbol38 import NEW, RUNS, digest, gain, hit, inputs, require, untouched
from selection32_score import category


def evaluate(plan, rows, targets, reference):
    truth = [gain(float(rows[k]),float(rows[r]),-1)
             for k,r in zip(targets,plan["roots"],strict=True)]
    totals = {}
    for label, method in plan["selected"].items():
        pred = plan["predictions"][method]
        totals[label] = dict(method=method, validation=plan["valid_hits"][method],
                             hits=sum(hit(p,t) for p,t in zip(pred,truth,strict=True)),
                             direction=sum(category(p)==category(t) for p,t in zip(pred,truth,strict=True)))
    baseline = reference["hits"]
    require(len(truth)==baseline["n"] and sum(t >= .05 for t in truth)==baseline["improved"])
    require(totals["base5"]["hits"]==baseline["local5"] and
            totals["base5"]["direction"]==baseline["direction5"] and
            totals["base5"]["method"]==reference["selected"][0])
    totals["hand7"] = dict(method=reference["selected"][1], hits=baseline["local7"],
                           direction=baseline["direction7"])
    return dict(eligible_validation=plan["n_valid"], methods=totals)


def score(folder, out, steps_lock):
    locked = json.loads((Path(out)/"frozen.json").read_text())
    prior = json.loads((Path(out)/"steps-results.json").read_text())
    results = {}
    for name in NEW:
        sha, rows, groups, _ = inputs(folder, name, steps_lock)
        targets = untouched(name,groups)
        require(digest(targets)==locked[name]["test"] and sha==locked[name]["source"])
        reports = []
        for seed in range(RUNS):
            plan = json.loads((Path(out)/f"{name}-{seed}.json").read_text())
            require(digest(plan)==locked[name]["plans"][seed])
            reports.append(evaluate(plan,rows,targets,prior[name][seed]))
        results[name] = dict(n=len(targets), improved=prior[name][0]["hits"]["improved"],
                             average={m:mean(r["methods"][m]["hits"] for r in reports)
                                      for m in reports[0]["methods"]}, runs=reports)
    return results
