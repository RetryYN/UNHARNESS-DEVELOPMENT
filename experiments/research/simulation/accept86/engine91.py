"""91. Compare two scheduling policies with a tagged receipt and hidden order."""
from collections import Counter
import json
import sys

import engine86 as base
import joint90 as joint
from flow import _inputs, _plan


def head(model, event):
    """Track the first MB from relay at t=10 as its rank in one FIFO.

    Only queue lengths and one rank are required. A reroute can reverse the
    arrival order of two parts of a batch. A dropped head never reappears.
    This model is restricted to the integer UNHARNESS pack.
    """
    sink, service, limit, seconds, start, end, switch, scope, links, failed, nodes, sources = _inputs(model,event)
    normal = _plan(sink,links,set(),nodes,sources)
    cut = _plan(sink,links,failed,nodes,sources)
    length = dict.fromkeys(nodes,0)
    at, rank = None, 0
    for t in range(seconds):
        active = bool(failed) and start <= t < end
        plan = cut if active else normal
        for key,profile in sources.items():
            if key=="relay" and t==10:
                at, rank = key, length[key]+1
            length[key] += profile[t%len(profile)]
        for n in plan.order:
            dest = None
            if n==sink:
                rate = service
            elif n in plan.egress and not (active and t<start+switch and
                    (scope=="all" or normal.edges[n]!=cut.edges[n])):
                dest,_,rate = plan.egress[n]
            else:
                rate = 0
            take = min(rate,length[n])
            if at==n:
                if rank<=take:
                    if dest is None:
                        return t
                    at,rank = dest, length[dest]+rank
                else:
                    rank -= take
                    if rank>limit:
                        return None
            length[n] = min(limit,length[n]-take)
            if dest is not None:
                length[dest] += take
    return None


def before_revoke(events):
    """A pending retry may wait until a withdrawal, never across it."""
    result = []
    epoch = 0
    for t,event in events:
        if event == "V":
            epoch += 1
        result.append((t,epoch,event=="R",event))
        if event == "V":
            epoch += 1
    return [(t,event) for t,_,_,event in sorted(result,key=lambda row:row[:3])]


def resolve(d, deferred=False, ordered=False, *, protect=False):
    base.validate(d)
    if type(deferred) is not bool or type(ordered) is not bool:
        raise ValueError("choose the ordering policy explicitly")
    if type(protect) is not bool or (protect and not deferred):
        raise ValueError("withdrawal guard requires delayed retries")
    fixed = []
    for change in (False, True):
        m,e = base.parameters(d,change)
        row = base.design.predict(m,e)
        row["relay10_at"] = head(m,e)
        fixed.append([row[k] for k in base.design.FLOW])
    if ordered:
        seqs = [(tuple(tuple(v) for v in sorted(d["messages"],key=lambda v:v[0])),)]
    else:
        seqs,_ = joint.orders(d["messages"],d["until"])
    counts = Counter()
    for batches in seqs:
        events = [v for group in batches for v in group]
        if protect:
            events = before_revoke(events)
        elif deferred:
            events.sort(key=lambda v:(v[0],v[1]=="R"))
        variant = dict(d,messages=events)
        starts = tuple(base.first(variant, fixed[i//2][-1], i%2, True) for i in range(4))
        counts[starts] += 1
    return fixed, counts


def propose(d, deferred=False, ordered=False, *, protect=False):
    fixed, counts = resolve(d, deferred, ordered, protect=protect)
    top = joint.describe(fixed,counts)
    options = joint.rows(fixed,top["starts"])
    choices = Counter()
    alternatives = []
    for starts,n in counts.items():
        action = base.choice(joint.rows(fixed,starts))
        choices[action] += n
        alternatives.append(dict(starts=list(starts),action=action,orders=n))
    return dict(policy="before_revoke" if protect else "retry_last" if deferred else "as_received",
                status="certain" if top["unique"] else "review", execution_authorized=False,
                action_if_unique=next(iter(choices)) if len(choices)==1 else None,
                candidate=top["action"], matching_orders=top["support"],
                possible_orders=top["possibilities"], action_counts=dict(choices),
                starts_by_action=list(base.ACTIONS), alternatives=alternatives,
                variants={a:dict(zip(base.FIELDS,v,strict=True)) for a,v in options.items()})


if __name__=="__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--ordered",action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--retry-last",action="store_true")
    mode.add_argument("--before-revoke",action="store_true")
    args = parser.parse_args()
    result = propose(json.load(sys.stdin),args.retry_last or args.before_revoke,
                     args.ordered,protect=args.before_revoke)
    print(json.dumps(result,indent=2))
