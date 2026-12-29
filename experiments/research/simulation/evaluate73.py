"""Offline evaluation. Review controls are synthetic, without external judgments."""
import argparse
from collections import Counter, defaultdict
import json
from math import fsum

from infer73 import Engine, FIELDS, STRATEGIES, label, worlds
from rx60 import observe


def read(c):
    row = observe("test", (list(c), 0), False)
    return {k: row[k] for k in FIELDS}


def loss(engine, c, result):
    """First exclusion, or distinguish a final tie from incomplete probing."""
    if c not in engine.outputs:
        return "outside"
    for step, pool in result["stage"]:
        if c not in pool:
            return step
    if result["first"] == c:
        return "hit"
    if engine.outputs[c] == engine.outputs[result["first"]]:
        return "indistinguishable"
    return "budget"


def tally(engine, trials, **options):
    counts, cuts, modes = Counter(), Counter(), Counter()
    bands = defaultdict(Counter)
    for c, row in trials.items():
        result = engine.infer(row.__getitem__, **options)
        cuts[loss(engine, c, result)] += 1
        modes[result["mode"]] += 1
        counts["reads"] += len(result["seen"]) - 3
        counts["plan_nodes"] += result["planning_nodes"]
        counts["kept"] += c in result["distribution"]
        hit = result["first"] == c
        counts["first"] += hit
        counts[result["status"]] += 1
        counts["wrong_unique"] += result["status"] == "unique" and not hit
        if result["distribution"]:
            p = result["distribution"][result["first"]]
            band = bands["1" if p == 1 else "0.5-<1" if p >= .5 else "<0.5"]
            band["n"] += 1
            band["sum_p"] += p
            band["hit"] += hit
    return dict(counts=counts, loss=cuts, modes=modes, confidence=dict(bands))


def intervention(engine, trials):
    counts = Counter()
    errors = defaultdict(list)
    for c, row in trials.items():
        result = engine.infer(row.__getitem__)
        for factor in c:
            # A new receiver per removal. Use observed outcomes, not model deltas.
            off = read(tuple(f for f in c if f != factor))
            pred = engine.intervention(result, factor)
            counts["runs"] += 1
            counts["changed"] += off != row
            if pred is None:
                counts["no_prediction"] += 1
                continue
            group = result["status"]
            err = sum(abs(pred["mean"][k] - (off[k] - row[k])) for k in FIELDS)
            errors[group].append(err)
            counts[group+"_exact"] += err < 1e-9
            counts[group+"_n"] += 1
            counts["exact_changed"] += off != row and err < 1e-9
            counts["exact"] += err < 1e-9
    return dict(counts=counts, mean_abs_per_field={
        k: fsum(v)/len(v)/len(FIELDS) for k,v in errors.items()})

def key(values):
    return tuple(sorted(values.items()))


def synthetic_reviews(engine, wider, trials):
    """A deterministic baseline. No human or model judgments are loaded."""
    rows = {}
    for row in trials.values():
        result = engine.infer(row.__getitem__)
        seen = result["seen"]
        if result["status"] == "unique" or key(seen) in rows:
            continue
        pool = [h for h,out in wider.outputs.items() if all(out[k] == v for k,v in seen.items())]
        code = str(len(rows))
        rows[key(seen)] = dict(id=code, seen=seen,
            candidates={label(h):round(p,6) for h,p in result["distribution"].items()},
            check=dict(id=code, guess=label(pool[0]), hold=len(pool)>1, probe="観測上は区別不能"))
    return list(rows.values())


def ai_comparison(engine, wider, trials, reviews=None):
    if reviews is None:
        reviews = synthetic_reviews(engine, wider, trials)
    by_seen = {key(q["seen"]): q for q in reviews}
    if len(by_seen) != len(reviews):
        raise ValueError("duplicate question")
    counts, answered = Counter(), {}
    for c, row in trials.items():
        result = engine.infer(row.__getitem__)
        seen = result["seen"]
        # Compare expanded hypotheses using exactly the same measurements.
        matches = [h for h,out in wider.outputs.items() if all(out[k] == v for k,v in seen.items())]
        guess = label(result["first"]) if result["distribution"] else None
        hold = False
        counts["math"] += guess == label(c)
        counts["wider_first"] += matches[0] == c
        counts["wider_unique"] += len(matches) == 1
        if result["status"] != "unique":
            q = by_seen[key(seen)]
            if q["candidates"] != {label(h):round(p,6) for h,p in result["distribution"].items()}:
                raise ValueError(q["id"])
            check = q["check"]
            guess, hold = check["guess"], check["hold"]
            if guess not in {label(h) for h in matches} or q["id"] != check["id"]:
                raise ValueError(q["id"])
            answered[q["id"]] = len(matches)
            counts["reviewed"] += 1
            counts["ai_gain"] += guess == label(c) and c != result["first"]
            counts["ai_loss"] += guess != label(c) and c == result["first"]
        counts["ai_first"] += guess == label(c)
        counts["held"] += hold
        if not hold:
            counts["accepted_correct" if guess == label(c) else "accepted_wrong"] += 1
    return dict(counts=counts, wider_options_per_question=answered)


def experiment():
    engine, wider, prior = Engine(), Engine(3), Engine(ratio=.1)
    rows = {c: read(c) for c in worlds(3)}
    if rows != wider.outputs:
        raise RuntimeError("receiver differs from simulation")
    report = {}
    for group, triples in [("basic",False), ("outside",True)]:
        trials = {c:r for c,r in rows.items() if (len(c)==3) == triples}
        runs = {m: tally(engine, trials, mode=m) for m in (*STRATEGIES, "auto")}
        runs["cut"] = tally(engine, trials, width=2)
        runs["initial"] = tally(engine, trials, budget=0)
        runs["full"] = tally(engine, trials, budget=7)
        runs["simple_prior"] = tally(prior, trials)
        runs["expanded"] = tally(wider, trials)
        runs["expanded_full"] = tally(wider, trials, budget=7)
        runs["synthetic_review"] = ai_comparison(engine, wider, trials)
        runs["off"] = intervention(engine, trials)
        report[group] = runs
    return report


def trace(target, limit=2, budget=2, mode="auto", width=None):
    c = next((c for c in worlds(3) if label(c) == target), None)
    if c is None:
        raise ValueError("use a canonical scenario label, e.g. notify+late")
    engine = Engine(limit)
    result = engine.infer(read(c).__getitem__, mode, budget, width)
    return dict(test=target, scored_stage=loss(engine,c,result), **engine.explain(result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--trace")
    parser.add_argument("--limit", type=int, choices=[2,3], default=2)
    parser.add_argument("--budget", type=int, choices=range(8), default=2)
    parser.add_argument("--mode", choices=(*STRATEGIES,"auto"), default="auto")
    parser.add_argument("--width", type=int)
    args = parser.parse_args()
    output = (trace(args.trace, args.limit, args.budget, args.mode, args.width)
              if args.trace else experiment())
    print(json.dumps(output, ensure_ascii=False, indent=2))
