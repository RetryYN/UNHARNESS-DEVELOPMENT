"""Audit independent timing, decisions and abstentions."""
from collections import Counter
from statistics import median

import blind40 as trial
from blind40 import TEST, BASE, WIDTHS, LOADS, encode
import math38 as engine


def direction(g):
    return int(g>=.05)-int(g<=-.05)


def measure_pair(p0, p1, y0, y1):
    if min(p0, y0, y1) <= 0:
        raise ValueError("invalid timing")
    gain = (y0-y1)/y0
    forecast = (p0-p1)/p0
    return dict(time_error=abs(p1/y1-1), same=direction(forecast)==direction(gain),
                points=100*abs(forecast-gain), improved=gain >= .05,
                error=abs((p0-p1)-(y0-y1))/(y0-y1) if gain >= .05 else None)


def verdict(chosen, actual):
    best = engine.recommend(actual)
    if chosen is None:
        return "unavailable" if best is None else "missed"
    if actual[chosen] > 0.8*actual[BASE]:
        return "violation"
    return "minimum" if best == chosen else "excess"


def evaluate(subset, method, plans, observed, loads=LOADS):
    actions, pairs = Counter(), []
    for s in subset:
        actual = trial.values(observed[s]["samples"], TEST)
        p = plans[s]["guesses"][method]
        for n in loads:
            guess = {b:p[encode((n,b))] for b in WIDTHS}
            truth = {b:actual[n,b] for b in WIDTHS}
            choice = plans[s]["choices"][method][str(n)]
            if engine.recommend(guess) != choice:
                raise ValueError("decision mismatch")
            for b in WIDTHS:
                if b != BASE:
                    pairs.append(measure_pair(guess[BASE],guess[b],truth[BASE],truth[b]))
            actions["loads"] += 1
            actions["possible"] += engine.recommend(truth) is not None
            actions[verdict(choice,truth)] += 1
    errors = [v["error"] for v in pairs if v["improved"]]
    actions["correct"] = actions["minimum"] + actions["unavailable"]
    return dict(n=len(pairs), same=sum(v["same"] for v in pairs),
                improved=len(errors), within20=sum(e<=.2 for e in errors),
                gain_error_pct=round(100*median(errors),3) if errors else None,
                time_error_pct=round(100*median(v["time_error"] for v in pairs),3),
                rate_error_pp=round(median(v["points"] for v in pairs),3), actions=actions)


def score(evidence, plans, observed):
    if set(evidence)!=set(plans) or set(observed)!=set(plans):
        raise ValueError("different workloads")
    supported, rules = [], {}
    for name,r in plans.items():
        correct = observed[name]["correct"]
        flags = {k:r["rule"][k]==correct for k in ("design","code","selected")}
        if evidence[name]["requested"] != r["probes"]:
            raise ValueError("probe selection changed")
        if r["proposal"] is not None and flags["selected"]:
            if r["challenge"]["failed"] or r["proposal"] != r["choices"]["revised"]:
                raise ValueError("bad release")
            supported.append(name)
        rules[name]=flags
    methods = list(next(iter(plans.values()))["guesses"])
    def report(subset):
        return {m:evaluate(subset,m,plans,observed) for m in methods}
    ranges = {}
    for m in methods:
        by_case = {}
        for mode in ("interpolate","extrapolate"):
            members = []
            for s in plans:
                probes = plans[s]["random_probes" if m=="random" else "probes"]
                known = [n for n,b in trial.INITIAL] + ([] if m=="early" else [n for n,b in probes])
                for n in LOADS:
                    if ("interpolate" if min(known)<=n<=max(known) else "extrapolate") == mode:
                        members.append(evaluate([s],m,plans,observed,[n]))
            by_case[mode] = {k:sum(x[k] for x in members) for k in ("n","improved","within20")}
        ranges[m] = by_case
    return dict(rules=rules, supported=supported, held=len(LOADS)*(len(plans)-len(supported)),
                released=evaluate(supported,"revised",plans,observed) if supported else None,
                all=report(list(plans)), systems={s:report([s]) for s in plans}, ranges=ranges)
