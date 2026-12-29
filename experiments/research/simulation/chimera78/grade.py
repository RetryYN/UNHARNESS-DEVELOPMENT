"""Paired comparison. Holdout membership and scoring are fixed before replay."""
from collections import Counter
from fractions import Fraction
from hashlib import sha256
from itertools import combinations
from pathlib import Path
import json

import model
from receipt import observe

HERE = Path(__file__).resolve().parent
HOLD = "a046228d32c4fb2723eb129d41bcfe398cff4a0e425b7e523bde4c796dcc9942"


def rows(name):
    raw = (HERE / (name+".json")).read_bytes()
    if name == "holdout" and sha256(raw).hexdigest() != HOLD:
        raise ValueError("holdout changed")
    return json.loads(raw)


def summarize(paths):
    d = Counter()
    for _, first, mass in paths:
        d[first] += mass
    return d


def normalized(d):
    return {str(t):str(p/sum(d.values())) for t,p in sorted(d.items())}


def earlier(batch, left, right):
    def pos(label):
        return [i for i,event in enumerate(batch) if event==label[0]][label[1]-1]
    return pos(left) < pos(right)


def recheck(row, paths, result):
    """Evaluate actual outcomes of both answers, also compare the first available pair."""
    initial = len(result["possible"])
    probe = result["query"]
    if initial == 1:
        if probe:
            raise ValueError("unneeded question")
        return Fraction(0), Fraction(0), 0
    options = []
    for i, batch in enumerate(row["groups"][:row["until"]]):
        labels = sorted((c,batch[:k+1].count(c)) for k,c in enumerate(batch))
        for a,b in combinations(labels,2):
            if a[0]==b[0]:
                continue
            outcomes = [summarize([item for item in paths if
                        earlier(item[0][i],a,b) == answer])
                        for answer in (True, False)]
            risk = sum(sum(d.values()) for d in outcomes if len(d)>1)
            size = sum(sum(d.values())*len(d) for d in outcomes)
            q = dict(group=i+1, before=[list(a),list(b)], yes=normalized(outcomes[0]),
                     no=normalized(outcomes[1]), unresolved=str(risk))
            options.append((risk, size, q))
    first = options[0][0] if options else 1
    best = min([(1,initial,None), *options], key=lambda r:r[:2])
    if best[2] != probe:
        raise ValueError(("question mismatch", row, best[2], probe))
    decided = 0
    if probe:
        for path, truth, _ in paths:
            a,b = probe["before"]
            batch = path[probe["group"]-1]
            support = probe["yes" if earlier(batch,a,b) else "no"]
            if str(truth) not in support:
                raise ValueError("discarded outcome")
            decided += len(support) == 1
    return first, best[0], decided


def grade(inputs, refs):
    if refs["input"] != digest(inputs):
        raise ValueError("unpaired reference")
    counts = Counter()
    loss = Counter()
    evidence = []
    for i,(row, spin, storm) in enumerate(zip(inputs, refs["spin"], refs["storm"], strict=True)):
        direct = model.linear(row)
        result = model.chimera(row)
        forced = model.force_one(result)
        reversed_row = dict(row,groups=[s[::-1] for s in row["groups"]])
        if model.chimera(reversed_row) != result:
            raise ValueError(("display-order dependency",i))
        paths = list(observe(row))
        truth = summarize(paths)
        if not (sum(truth.values())==1 and result["first"]==normalized(truth)
                and sorted(truth)==spin==result["possible"]
                and 1-truth[0]==Fraction(storm)==Fraction(result["p_start"])):
            raise ValueError(("oracle disagreement",i,spin,storm,result,truth))
        first, chosen, resolved = recheck(row, paths, result)
        modes = len(truth)
        original = model.chimera(row, repeats=False)["query"]
        initial_risk = Fraction(original["unresolved"]) if original else int(modes>1)
        if chosen > initial_risk:
            raise ValueError("lost a better question")
        counts.update(improved_repeat=int(chosen<initial_risk), rows=1, schedules=len(paths), unique=int(modes==1), ambiguous=int(modes>1),
                      start_or_hold=int(0 in truth and modes>1), time_only=int(0 not in truth and modes>1),
                      always=int(0 not in truth), never=int(list(truth)==[0]),
                      display_changes=int(direct!=model.linear(reversed_row)), probes=int(bool(result["query"])),
                      fully_resolved=int(modes>1 and chosen==0), decided_after=int(modes==1 or chosen==0),
                      certain_before_paths=len(paths) if modes==1 else 0, additional_paths=resolved,
                      safe_after_paths=len(paths) if modes==1 else resolved,
                      unresolved_paths=0 if modes==1 else len(paths)-resolved)
        loss.update(first_pair=first, first_occurrences=initial_risk, chosen_pair=chosen, linear=1-truth[direct],
                    forced=1-truth[forced], no_question=int(modes>1))
        # Each completed path is tested once, independently of its probability.
        for path, actual, _ in paths:
            exact = dict(row,groups=list(path))
            plain = model.linear(exact)
            # Extrapolate the 77 convention on these new inputs, explicitly ignoring V and expiry.
            old = model.linear(exact, revoke=False, expiry=False)
            only_v = model.linear(exact, expiry=False)
            flat = list("".join(path))
            deadlines = sum(len(b) for b in path[:row["until"]])
            singles = dict(row,groups=flat,until=deadlines)
            instant, = model.chimera(singles)["possible"]
            tick_of = [0]+[t for t,b in enumerate(path,1) for _ in b]
            if plain!=actual or tick_of[instant]!=actual:
                raise ValueError(("exact order",path,actual,plain))
            counts.update(projected_wrong=int(old!=actual), after_revocation_wrong=int(only_v!=actual),
                          direct_wrong=int(plain!=actual), correct_to_wrong=int(old==actual and plain!=actual),
                          wrong_to_correct=int(old!=actual and plain==actual),
                          linear_point_wrong=int(direct!=actual), forced_wrong=int(forced!=actual),
                          forced_harmed=int(direct==actual and forced!=actual),
                          forced_rescued=int(direct!=actual and forced==actual))
        evidence.append(dict(index=i, paths=len(paths), display=direct, mode=forced,
                             first=result["first"], query=result["query"]))
    return dict(counts=dict(counts), expected_per_row={k:round(float(v/len(inputs)),6)
                for k,v in loss.items()}, records=evidence)


def digest(data):
    return sha256(json.dumps(data,sort_keys=True,separators=(",",":")).encode()).hexdigest()


def external(inputs):
    import spin78
    import storm78
    return dict(input=digest(inputs), spin=spin78.run(inputs), storm=storm78.run(inputs))
