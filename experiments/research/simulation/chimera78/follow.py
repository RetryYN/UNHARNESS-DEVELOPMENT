"""81. Optional second receipt comparison for previously unresolved branches."""
from collections import Counter
from fractions import Fraction
from itertools import combinations
from math import factorial, prod

from model import chimera, linear


def questions(row):
    for t, group in enumerate(row["groups"][:row["until"]],1):
        labels = [(e,i+1) for e in sorted(set(group)) for i in range(group.count(e))]
        for a,b in combinations(labels,2):
            if a[0]!=b[0]:
                yield t,a,b


def branches(row, qs):
    """A short, bounded decision tree. Answer columns carry actual event ordinals."""
    def draw(group, bag, path, rank, p):
        if not bag:
            seq = [path[sum(map(len,row["groups"][:i])):sum(map(len,row["groups"][:i+1]))]
                   for i in range(len(row["groups"]))]
            answers = tuple(rank[t,a] < rank[t,b] for t,a,b in qs)
            yield answers, linear(dict(row, groups=seq)), p
            return
        counts = Counter(bag)
        if "R" in counts:
            counts["R"] *= row["weight"]
        for e,w in sorted(counts.items()):
            rest = bag.replace(e,"",1)
            nth = row["groups"][group-1].count(e) - rest.count(e)
            following = group if rest else group+1
            todo = rest or (row["groups"][group] if group<len(row["groups"]) else "")
            yield from draw(following, todo, path+e, {**rank, (group,(e,nth)):len(path)},
                            p * Fraction(w,sum(counts.values())))
    yield from draw(1, row["groups"][0], "", {}, Fraction(1))


def split(states, col):
    return [[s for s in states if s[0][col] == answer] for answer in (True,False)]


def leaf(states):
    d = Counter()
    for _, outcome, p in states:
        d[outcome] += p
    total = sum(d.values())
    return dict(first={str(k):str(v/total) for k,v in sorted(d.items())})


def improve(states, qs, candidates):
    baseline = leaf(states)
    best = (sum(p for _,_,p in states), len(baseline["first"])*sum(p for _,_,p in states))
    chosen = baseline
    if len(baseline["first"]) > 1:
        for i in candidates:
            yes,no = split(states,i)
            if not yes or not no:
                continue
            costs = [(len({s[1] for s in subset}),sum(s[2] for s in subset))
                     for subset in (yes,no)]
            score = sum(p for size,p in costs if size>1),sum(size*p for size,p in costs)
            if score < best:
                best = score
                t,a,b = qs[i]
                chosen = dict(group=t,before=[list(a),list(b)],yes=leaf(yes),no=leaf(no))
    return chosen


def plan(row, *, limit=120):
    """Always preserve the first question and every previously settled branch."""
    result = chimera(row)
    q = result["query"]
    if not q:
        return dict(tree=dict(first=result["first"]), expanded=0, capped=False)
    old = dict(group=q["group"], before=q["before"],
               yes=dict(first=q["yes"]),no=dict(first=q["no"]))
    if q["unresolved"]=="0":
        return dict(tree=old, expanded=0,capped=False)
    n = prod(factorial(len(s))//prod(factorial(c) for c in Counter(s).values())
             for s in row["groups"])
    if n>limit:
        return dict(tree=old, expanded=0,capped=True)
    qs = list(questions(row))
    first = qs.index((q["group"],*map(tuple,q["before"])))
    states = list(branches(row,qs))
    if len(states)!=n or sum(s[2] for s in states)!=1 or leaf(states)["first"]!=result["first"]:
        raise ValueError("unpaired tree")
    for key,subset in zip(("yes","no"),split(states,first)):
        if leaf(subset) != old[key]:
            raise ValueError("first question changed")
        old[key] = improve(subset,qs,range(len(qs)))
    return dict(tree=old, expanded=n,capped=False)


def answer(tree, replies=()):
    """Advance only on observed Boolean replies. Stop at a leaf or a pending query."""
    for observed in replies:
        if type(observed) is not bool or "first" in tree:
            raise ValueError("unexpected answer")
        tree = tree["yes" if observed else "no"]
    if "first" in tree:
        return dict(status="certain" if len(tree["first"])==1 else "review", first=tree["first"])
    return dict(status="ask",group=tree["group"],before=tree["before"])
