"""78–80: point replay and a separate order-aware hybrid. No actuation."""
from collections import Counter, defaultdict
from fractions import Fraction
from itertools import combinations
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cross77"))
import forecast77

FLAGS = {"F":1, "P":2, "C":4, "D":8}
ALPHABET = set("FPCXYRDV")


def validate(row):
    if not isinstance(row, dict) or set(row) != {"groups", "spare", "until", "weight"}:
        raise ValueError("unpaired or missing fields")
    groups = row["groups"]
    if (type(groups) is not list or not groups or
            any(type(s) is not str or not 1 <= len(s) <= 4 or set(s)-ALPHABET for s in groups)
            or sum(map(len, groups)) > 11 or type(row["spare"]) is not bool
            or type(row["until"]) is not int or not 1 <= row["until"] <= len(groups)
            or type(row["weight"]) is not int or row["weight"] not in (1, 3)):
        raise ValueError("input outside bounded replay")
    return groups


def linear(row, *, expiry=True, revoke=True):
    """78. For ties this is a point assumption about receipt order."""
    groups = validate(row)
    slot, seen = row["spare"], set()
    for t, batch in enumerate(groups, 1):
        if expiry and t > row["until"]:
            break
        for event in batch:
            if event == "D":
                slot = True
            if event == "V" and revoke:
                slot = False
            seen.add(event)
            if (event == "R" and "F" in seen and
                    forecast77.book("P" in seen, "C" in seen, slot)):
                return t
    return 0


def _paths(row, query=None):
    """Carry mass by evidence bits, first start, probe answer and remaining multiset."""
    layer = {(8 * row["spare"], 0, None): Fraction(1)}
    expansions = 0
    for t, batch in enumerate(row["groups"], 1):
        partial = {(bits, first, answer, "".join(sorted(batch))):mass
                   for (bits, first, answer), mass in layer.items()}
        for _ in batch:
            after = defaultdict(Fraction)
            for (bits, first, answer, bag), mass in partial.items():
                weights = Counter(bag)
                if "R" in weights:
                    weights["R"] *= row["weight"]
                total = sum(weights.values())
                for e, w in weights.items():
                    expansions += 1
                    next_answer = answer
                    if query and t == query[0] and answer is None:
                        occurrence = (e, batch.count(e) - bag.count(e) + 1)
                        if occurrence in query[1:]:
                            next_answer = occurrence == query[1]
                    flags = (bits & ~8) if e == "V" else bits | FLAGS.get(e, 0)
                    start = first
                    if e == "R" and not first and t <= row["until"] and bits == 15:
                        start = t
                    key = flags, start, next_answer, bag.replace(e, "", 1)
                    after[key] += mass * Fraction(w, total)
            partial = after
        layer = {(bits, first, a):p for (bits, first, a, _), p in partial.items()}
    result = defaultdict(Counter)
    for (_, first, answer), p in layer.items():
        result[answer][first] += p
    if sum(sum(d.values()) for d in result.values()) != 1:
        raise ArithmeticError("lost mass")
    return result, expansions


def _format(d):
    total = sum(d.values())
    return {str(t):str(p / total) for t,p in sorted(d.items())}


def _probe(row, outcomes, repeats):
    """One yes/no check about two receipt positions, never the answer itself."""
    best, chosen, work = (1, len(outcomes)), None, 0
    for t, batch in enumerate(row["groups"][:row["until"]], 1):
        labels = [(e,i+1) for e in sorted(set(batch))
                  for i in range(batch.count(e) if repeats else 1)]
        for a,b in combinations(labels, 2):
            if a[0] == b[0]:
                continue
            branches, n = _paths(row, (t,a,b))
            work += n
            if set(branches) != {True,False}:
                raise ArithmeticError("non-discriminating question")
            unresolved = sum(sum(d.values()) for d in branches.values() if len(d) > 1)
            size = sum(sum(d.values()) * len(d) for d in branches.values())
            if (unresolved,size) < best:
                best = unresolved,size
                chosen = dict(group=t, before=[list(a),list(b)], unresolved=str(unresolved),
                              yes=_format(branches[True]), no=_format(branches[False]))
    return chosen, work


def chimera(row, *, probe=True, fast=True, repeats=True):
    """79. A weight ranks compatible paths but never drops one."""
    groups = validate(row)
    if fast and all(len(s) == 1 for s in groups):
        d, work = {linear(row):Fraction(1)}, 0
    else:
        paths, work = _paths(row)
        d = paths[None]
    question, extra = _probe(row, d, repeats) if probe and len(d) > 1 else (None, 0)
    return dict(possible=sorted(d), first=_format(d), p_start=str(1 - d.get(0, Fraction(0))),
                status="review" if len(d)>1 else ("start" if 0 not in d else "hold"),
                query=question, work=dict(transitions=work, query_transitions=extra))


def force_one(result):
    """Ablation: report only a most likely first-start group. Prefer 0 on ties."""
    return min(result["possible"], key=lambda t:(-Fraction(result["first"][str(t)]), t))
