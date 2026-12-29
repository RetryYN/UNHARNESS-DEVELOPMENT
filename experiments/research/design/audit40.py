"""Post-hoc audit. Constant decisions and cross-load reuse of slopes."""
from collections import Counter
from math import log2
from statistics import median

import blind40 as trial
from doc36 import count
from math38 import recommend
import probe40 as probe
import repeat40 as repeat
from score40 import verdict


def constants(observed, loads, targets):
    rows = [{b:median(row["samples"][trial.encode((n,b))]) for b in (4,*targets)}
            for row in observed.values() for n in loads]
    return dict(choices=Counter(recommend(row) for row in rows),
                always_improves=sum((row[4]-row[b])/row[4]>=.05 for row in rows for b in targets),
                comparisons=len(rows)*len(targets),
                fixed={b:Counter(verdict(b,row) for row in rows) for b in targets})


def reuse(raw, method, relative):
    plans = probe.predict(raw)
    for s,r in plans.items():
        log = method=="structural" and r["merge"]
        def work(n):
            k = count(n,4)
            return log2(k) if log else k
        def time(n,b):
            return median(raw[s]["samples"][trial.encode((n,b))])
        # For a new load use its measured baseline, but never use its probe.
        effects = {}
        for n in probe.LOADS:
            q = (time(n,4)-time(n,16))/probe.difference(n,16,log)
            effects[n] = q*work(n)/time(n,4) if relative else q
        for n,entry in r["predictions"][method].items():
            e = median(v for other,v in effects.items() if other!=n)
            q = e*time(n,4)/work(n) if relative else e
            times = {b:round(time(n,4)-q*probe.difference(n,b,log),4)
                     for b in (4,*probe.TARGETS)}
            entry.update(probe=None,times=times,plan=recommend(times) if min(times.values())>0 else None)
    return repeat.reload_keys(plans)


def audit(raw, obs):
    own = repeat.reload_keys(probe.predict(raw))
    out = dict(constants=constants(obs,probe.LOADS,probe.TARGETS),drift=repeat.drift(own,obs))
    for method in ("separated","structural"):
        out[method] = {}
        for name,plans in (("own",own),("price",reuse(raw,method,False)),
                           ("share",reuse(raw,method,True))):
            out[method][name] = probe.evaluate(plans,obs,method,"ABCDEF")
    return out
