"""90. Enumerate the same unknown message order across all four alternatives."""
from collections import Counter
from itertools import combinations, groupby, permutations, product
import json
import sys
import engine86 as base


def rank(messages):
    seen = Counter()
    positions = {}
    for i,(t,e) in enumerate(messages):
        seen[t,e] += 1
        positions[t, e+str(seen[t,e])] = i
    return positions


def answer(messages, question):
    t,a,b = question
    pos = rank(messages)
    return pos[t,a] < pos[t,b]


def orders(messages, until):
    groups, qs = [], []
    for t, entries in groupby(sorted(messages), key=lambda p:p[0]):
        if t > until:
            break
        batch = tuple((t,e) for _,e in entries)
        groups.append(sorted(set(permutations(batch))))
        labels = [e for _,e in rank(batch)]
        qs.extend([t,a,b] for a,b in combinations(labels,2) if a[0]!=b[0])
    return product(*groups), qs


def outcomes(d, fixed):
    # All variants see identical exogenous events. F is a receipt before the
    # batch at that second. The new retry is a barrier after the deadline batch.
    orders_iter, qs = orders(d["messages"], d["until"])
    counts, sides = Counter(), [Counter() for _ in qs]
    for batches in orders_iter:
        messages = [e for batch in batches for e in batch]
        trial = dict(d, messages=messages)
        starts = tuple(base.first(trial, fixed[i//2][-1], i%2, True) for i in range(4))
        counts[starts] += 1
        pos = rank(messages)
        for j,(t,a,b) in enumerate(qs):
            if pos[t,a] < pos[t,b]:
                sides[j][starts] += 1
    return counts, qs, sides


def select(counts):
    return min(counts, key=lambda v:(-counts[v], tuple(60 if x is None else x for x in v)))


def rows(fixed, starts):
    return {a:fixed[i//2]+[t] for i,(a,t) in enumerate(zip(base.ACTIONS,starts,strict=True))}


def describe(fixed, counts):
    m = select(counts)
    return dict(starts=list(m), action=base.choice(rows(fixed,m)), support=counts[m],
                possibilities=counts.total(), unique=len(counts)==1)


def predict(d):
    base.validate(d)
    fixed = []
    for gain in (False,True):
        flow = base.flow(d,gain)
        fixed.append([flow[k] for k in base.design.FLOW])
    counts, qs, sides = outcomes(d, fixed)
    result = dict(flow=fixed, top=describe(fixed,counts), ask=None, execution_authorized=False)
    if len(counts)==1:
        return result
    # Prefer a comparison that resolves every field. Break ties by expected
    # hits, then lexicographic question order. Preserve both branches.
    best = (0,max(counts.values()))
    for q,yes in zip(qs,sides,strict=True):
        no = counts-yes
        parts = [yes,no]
        merit = (sum(c.total() for c in parts if len(c)==1), sum(max(c.values()) for c in parts))
        if merit > best:
            best = merit
            result.update(ask=q, yes=describe(fixed,yes), no=describe(fixed,no))
    return result


def propose(d):
    report = predict(d)
    top = report["top"]
    detail = rows(report["flow"],top["starts"])
    return dict(status="certain" if top["unique"] else "review",
                possible_orders=top["possibilities"], matching_orders=top["support"],
                candidate=top["action"], compare=report["ask"], execution_authorized=False,
                variants={a:dict(zip(base.FIELDS,v,strict=True)) for a,v in detail.items()})


if __name__=="__main__":
    print(json.dumps(propose(json.load(sys.stdin)),indent=2))
