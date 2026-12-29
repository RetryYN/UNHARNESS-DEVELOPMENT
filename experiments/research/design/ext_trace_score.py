"""Replay the frozen timings without installing external code."""
from statistics import median, mean
from ext_trace import METHODS, CASES, PLANS, check, choose, latency, predict_wave


def verify(frozen):
    check(frozen["before"].keys() == frozen["prediction"].keys() == CASES.keys())
    # The independent reference covers a single fork and join.
    def parallel(ends, cuts):
        return max(x-y for x,y in zip(ends,cuts))
    for key, spec in CASES.items():
        groups = frozen["before"][key]["keep"]
        check(len(groups)==7)
        for p in PLANS:
            times = [predict_wave(g,len(spec),p,parallel) for g in groups]
            for m in METHODS:
                stored = frozen["prediction"][key][m]
                check(stored["ns"][p]==round(median(t[m] for t in times),3))
                check(stored["choose"]==choose(stored["ns"],frozen["prediction"][key]["bytes"]))


def direction(before, after):
    return 1 if after <= .95*before else -1 if after >= 1.05*before else 0


def score(tickets, actual, keys, method):
    hit = correct = miss = short = 0
    errors, abs_ms = [], []
    for k in keys:
        times = actual[k]
        costs = tickets[k]["bytes"]
        pred = tickets[k][method]
        pick = pred["choose"]
        want = choose(times, costs)
        correct += pick == want
        miss += pick is None and want is not None
        short += pick is not None and times[pick] > .70*times["keep"]
        t = pred["ns"]
        for p in PLANS[1:]:
            obs = times["keep"] - times[p]
            delta = t["keep"] - t[p]
            err = abs(obs-delta)
            hit += direction(times["keep"],times[p]) == direction(t["keep"],t[p])
            abs_ms.append(err/1e6)
            if direction(times["keep"], times[p]) == 1:
                errors.append(100*err/obs)
    return dict(changes=len(abs_ms), correct=hit, mae_ms=round(mean(abs_ms),4),
                improved=len(errors), within20=sum(e<=20 for e in errors),
                median_pct=round(median(errors),3) if errors else None,
                cases=len(keys), lowest_cost=correct, missed=miss, failed_goal=short)


def analyze(tickets, results, omit=None):
    check(results.keys()==CASES.keys())
    actual = {}
    for k,spec in CASES.items():
        check(set(results[k])==set(PLANS))
        actual[k] = {}
        for p in PLANS:
            rounds = results[k][p]
            check(len(rounds)==11)
            actual[k][p] = median(latency(r,len(spec)) for i,r in enumerate(rounds) if i!=omit)
    report = {}
    for group,keys in (("all",list(CASES)),("single",[k for k,v in CASES.items() if len(v)==1]),
                       ("burst",[k for k,v in CASES.items() if len(v)>1])):
        report[group] = {m:score(tickets,actual,keys,m) for m in METHODS}
    return report,actual


def report(frozen, runs):
    verify(frozen)
    tickets = frozen["prediction"]
    out,actual = analyze(tickets,runs)
    out["actual"] = {k:dict(ns=t,choose=choose(t,tickets[k]["bytes"])) for k,t in actual.items()}
    out["sensitivity"] = [analyze(tickets,runs,i)[0]["all"] for i in range(11)]
    # Post-hoc scale check. Do not replace the absolute gain metric.
    base_drift = median(tickets[k]["existing"]["ns"]["keep"]/t["keep"]-1
                        for k,t in actual.items())
    rate = {"median_base_drift_pct": round(base_drift*100, 4)}
    for m in METHODS:
        err = []
        for k, t in actual.items():
            f = tickets[k][m]["ns"]
            for p in PLANS[1:]:
                if direction(t["keep"], t[p])==1:
                    predicted = 1 - f[p]/f["keep"]
                    observed = 1 - t[p]/t["keep"]
                    err.append(100*abs(predicted-observed)/observed)
        rate[m] = dict(n=len(err), median_pct=round(median(err),4) if err else None,
                       within20=sum(e<=20 for e in err))
    out["posthoc_rates"] = rate
    return out
