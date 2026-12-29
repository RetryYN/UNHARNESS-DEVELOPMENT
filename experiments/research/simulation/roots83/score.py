"""Only the scoring side may see injection keys and oracle replay pairs."""
from collections import Counter
from hashlib import sha256
import json
import sys

import diagnose as d
from isolate import peel
import receiver


def grade_set(data, keys, limit):
    tables = {mode:Counter() for mode in d.STAGES}
    details, chain, losses = {}, Counter(), []
    for truth in keys:
        actual = data[truth]
        delta = receiver.effects(data,truth)
        active = tuple(k for k in receiver.FACTORS if delta.get(k))
        # The functional target is the earliest active block, or all local
        # multipliers changing billing or display in a flowing trace.
        if actual["attempts"]==0:
            target = tuple(k for k in active if k in ("shared","waiting","leak"))
        else:
            target = tuple(k for k in active if {"billed","signals"}.intersection(delta[k]))
        if actual!=d.CAT.outputs[truth]:
            raise ValueError(("receiver/model mismatch",truth))
        outcome = {}
        for mode in d.STAGES:
            reads = []
            def measure(k):
                reads.append(k)
                return actual[k]
            r = d.lookup(measure,mode,limit)
            if len(reads)!=len(set(reads)) or len(reads)>8:
                raise ValueError(("measurement budget",truth,mode,reads))
            choices = [c for c in d.assignments(r["pool"]) if len(c)<=limit]
            if truth not in choices:
                raise ValueError(("cut true assignment",truth,mode))
            front, profiles = (d.signatures(r["pool"],j) for j in (0,1))
            if target not in front or active not in profiles:
                raise ValueError(("root mislocalization",truth,mode,target,active))
            hit, unique = choices[0]==truth, len(choices)==1
            focused, visible = len(front)==1,len(profiles)==1
            used = len(reads)-3
            outcome[mode] = (hit,unique,focused,visible,used)
            old, was_unique, was_focused, was_visible, cost = outcome["previous"]
            tables[mode].update(rows=1,reads=used,first=hit,unique=unique,focus=focused,
                     visible=visible,lost_first=old and not hit,gained_first=hit and not old,
                     lost_unique=was_unique and not unique,lost_focus=was_focused and not focused,
                     lost_visible=was_visible and not visible,extra_cases=used>cost)
            if mode in ("focused","one_more","deep") and (
                    (old and not hit) or (was_unique and not unique) or
                    (was_focused and not focused) or (was_visible and not visible)):
                raise ValueError(("protected decision regressed",mode,truth))
            if mode=="boundary" and old and not hit:
                losses.append(d.old.label(truth))
            if mode=="previous":
                original = d.planner(limit).infer(actual.__getitem__,budget=3)
                if original["first"]!=choices[0] or (original["status"]=="unique")!=unique:
                    raise ValueError("baseline drift")
        pending = truth
        def isolate(k):
            nonlocal pending
            if k not in pending:
                raise ValueError(("wrong experiment",k))
            pending = tuple(x for x in pending if x!=k)
            return data[pending]
        experiment = peel(actual,isolate)
        if experiment.get("factors")!=truth:
            raise ValueError(("hidden assignment",truth,experiment))
        rounds = len(experiment["trace"])-1
        chain.update(rows=1, single_removals=len(delta), masked=len(active)<len(truth),
                     reprobes=rounds, fully_recovered=1)
        chain["rounds_"+str(rounds)] += 1
        if truth in (("restart","display"),("restart","notify"),("intake","restart","display"),
                     ("restart","display","late"),("restart","shared","leak","waiting"),
                     ("restart","charge","notify","display"),("shared","waiting")):
            details[d.old.label(truth)] = dict(effects=delta,experiment=experiment,
                stages={m:d.lookup(actual.__getitem__,m,limit)["seen"] for m in d.STAGES},
                location=d.explain(actual))
    return dict(scores=tables, intervention=chain, lost_by_reordering=losses,examples=details)


def revisit(data):
    """Reproduce 82's unrestricted scheduler. Measure only through the callback."""
    sys.path.insert(0,str(d.SIM/"chimera78"))
    from transfer82 import fit
    eng, decide, _ = fit(4,3)
    rows = {}
    detail = {}
    for strategy in ("previous","maximize"):
        table = Counter()
        for truth in eng.candidates:
            seen = {}
            def read(k):
                seen[k] = data[truth][k]
                return seen[k]
            previous = eng.infer(data[truth].__getitem__,budget=3)["first"]
            if strategy=="previous":
                initial = eng.infer(read,budget=3)["first"]
            else:
                initial = decide(read, False)[0]
            snapshot = dict(seen)
            pool = d.compatible(snapshot)
            front_before = d.signatures(pool,0)
            posterior, extra = d.narrow(seen,read,1,0)
            final = d.assignments(posterior)[0]
            control = dict(snapshot)
            if extra:
                key = next(k for k in d.old.FORWARD if len({d.PROFILES[i][k] for i in pool})>1)
                control[key] = data[truth][key]
            alt = d.compatible(control)
            if len(seen)!=len(control) or (initial==truth and final!=truth):
                raise ValueError("unpaired cost or lost old hit")
            table.update(rows=1, additional=len(extra), before=initial==truth,after=final==truth,
                         total_reads=len(seen)-3, baseline_harmed=previous==truth and final!=truth,
                         baseline_gain=previous!=truth and final==truth,
                         same_cost_first=d.assignments(alt)[0]==truth,
                         same_cost_focus=len(d.signatures(alt,0))==1,
                         focused=len(d.signatures(posterior,0))==1,
                         before_focus=len(front_before)==1)
            if previous==truth and initial!=truth:
                detail[d.old.label(truth)] = dict(before=d.old.label(initial), observed=snapshot,
                                extra=extra, after=d.old.label(final), original=front_before)
        rows[strategy]=table
    return dict(plans=rows,previous_losses=detail)


def main(extended):
    n = 10 if extended else 4
    data = receiver.capture(n)
    if d.old.FACTORS != receiver.FACTORS or len(data)!=(1024 if extended else 386):
        raise ValueError("unexpected coverage")
    report = dict(receiver_runs=2*len(data), sha256=sha256(json.dumps(
        [(list(c),r) for c,r in data.items()],sort_keys=True).encode()).hexdigest(),
        historical=grade_set(data,[c for c in data if len(c)<=4],4),revisit=revisit(data))
    if extended:
        report["additional"] = grade_set(data,[c for c in data if len(c)>4],10)
        report["all"] = grade_set(data,list(data),10)
    return report


if __name__=="__main__":
    print(json.dumps(main("--extended" in sys.argv),ensure_ascii=False,sort_keys=True,indent=2))
