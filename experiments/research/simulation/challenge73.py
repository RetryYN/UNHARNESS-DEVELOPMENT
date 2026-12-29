"""Exploratory checks after the primary run. Follow-up decisions are synthetic examples."""
import argparse
from collections import Counter
import json

from evaluate73 import key, read, tally, synthetic_reviews
from infer73 import Engine, FIELDS, FACTORS, STRATEGIES, label, worlds

PROBES = {"配信件数":"delivered", "試行回数":"attempts",
          "古い終了証跡の件数":"stale", "未解放の予約件数":"pending", "観測上は区別不能":None}


def compatible(model, seen):
    return tuple(c for c, row in model.outputs.items() if
                 all(row[k] == v for k,v in seen.items()))


def signature(model, h, disabled):
    off = tuple(x for x in h if x not in disabled)
    return tuple(model.outputs[off][k] for k in FIELDS)


def choose_off(model, pool, disabled):
    # Choose the most distinct outcomes, before the controlled rerun.
    def splits(f):
        return len({signature(model, h, disabled | {f}) for h in pool})

    best = max(FACTORS, key=splits)
    return best if splits(best) > 1 else None


def isolate(model, pool, rerun, budget=2):
    """An experiment may switch a factor off without knowing if it was present."""
    steps, disabled = [], set()
    while len(pool) > 1 and len(steps) < budget:
        f = choose_off(model, pool, disabled)
        if f is None:
            break
        disabled.add(f)
        row = rerun(frozenset(disabled))
        observed = tuple(row[k] for k in FIELDS)
        pool = tuple(h for h in pool if signature(model, h, disabled) == observed)
        steps.append(dict(disabled=f, measured=row, left=list(map(label,pool))))
    return pool, steps


def measurement(engine, pool, field, row):
    if field is None:
        return pool
    return tuple(h for h in pool if engine.outputs[h][field] == row[field])


def follow_up(small, wide, trials, questions):
    counts = Counter()
    for c,row in trials.items():
        result = small.infer(row.__getitem__)
        pool = tuple(result["distribution"])
        broader = compatible(wide, result["seen"])
        if len(pool) == 1:
            counts["unique"] += 1
            counts["stable"] += len(broader) == 1
            counts["reopened"] += len(broader) > 1
        else:
            check = questions[key(result["seen"])]
            field = PROBES[check["probe"]] if check["hold"] else None
            if field in result["seen"]:
                raise ValueError("duplicate probe")
            for name, probe in [("ai", field), ("math", small.next_field(pool,result["mode"],2))]:
                survivors = measurement(small, pool, probe, row)
                counts[name+"_reads"] += probe is not None
                counts[name+"_unique_correct"] += survivors == (c,)
                counts[name+"_unique_wrong"] += len(survivors)==1 and survivors[0]!=c
                counts[name+"_first"] += bool(survivors) and survivors[0]==c
            extra = measurement(wide, broader, field, row)
            counts["wider_with_ai_unique"] += extra == (c,)
            counts["wider_before_unique"] += broader == (c,)
    return counts


def active(model, trials):
    counts, first, second = Counter(), Counter(), Counter()
    for c,row in trials.items():
        pool = compatible(model, row)
        counts["n"] += 1
        counts["passive_unique"] += len(pool) == 1
        counts["passive_wrong"] += len(pool) == 1 and pool[0] != c
        counts["passive_ambiguous"] += len(pool) > 1
        counts["passive_empty"] += not pool

        def rerun(disabled):
            return read(tuple(f for f in c if f not in disabled))

        survivors, steps = isolate(model, pool, rerun)
        counts["final_identified"] += survivors == (c,)
        counts["final_wrong"] += len(survivors) == 1 and survivors[0] != c
        counts["final_empty"] += not survivors
        counts["reruns"] += len(steps)
        counts["identified_by_one"] += survivors == (c,) and len(steps) <= 1
        if steps:
            first[steps[0]["disabled"]] += 1
        if len(steps)>1:
            second[steps[1]["disabled"]] += 1
    return dict(counts=counts, first=first, second=second)


def inactive(model,trials):
    counts = Counter()
    for c,row in trials.items():
        result = model.infer(row.__getitem__)
        for f in set(FACTORS)-set(c):
            pred = model.intervention(result,f)
            counts["n"] += 1
            if pred is None:
                counts["missing"] += 1
            else:
                counts["positive_probability"] += pred["change_probability"] > 0
                counts["nonzero_mean"] += any(abs(x)>1e-9 for x in pred["mean"].values())
    return counts


def experiment():
    small, wide = Engine(), Engine(3)
    questions = synthetic_reviews(small, wide, wide.outputs)
    checks = {key(q["seen"]): q["check"] for q in questions}
    for q in questions:
        pool = compatible(wide, q["seen"])
        if (q["check"]["guess"],q["check"]["hold"]) != (label(pool[0]),len(pool)>1):
            raise ValueError(q["id"])
    out = {}
    combined = {}
    for keyname, triple in (("basic",False),("outside",True)):
        trials = {c:read(c) for c in worlds(3) if (len(c)==3)==triple}
        combined.update(trials)
        out[keyname] = dict(queries=follow_up(small,wide,trials,checks),
                            two=active(small,trials), three=active(wide,trials),
                            inactive=inactive(small,trials))
    out["expanded_budget3"] = {mode:tally(wide,combined,mode=mode,budget=3)
                               for mode in (*STRATEGIES,"auto")}
    stress = {c: read(c) for c in worlds(4) if len(c)==4}
    out["stress4"] = active(wide,stress)
    return out


def diagnose(measure, rerun=None):
    """Keep model-relative certainty separate from stability to a larger scope."""
    small, wide = Engine(), Engine(3)
    result = small.infer(measure)
    summary = small.explain(result)
    seen = {k:v for k,v in result["seen"].items() if v is not None}
    broader = compatible(wide, seen)
    summary["review_before_expansion"] = summary.pop("review")
    summary["expanded"] = list(map(label, broader))
    summary["review"] = result["status"] != "unique" or len(broader) != 1
    if result["status"] == "missing":
        summary["next"] = "recover_missing_data"
        return summary
    if not summary["review"]:
        summary["next"] = "check_model_scope"
        return summary

    row = dict(seen)
    for k in FIELDS:
        if k not in row:
            row[k] = measure(k)
    if any(v is None for v in row.values()):
        summary["next"] = "recover_missing_data"
        return summary
    pool = compatible(wide, row)
    summary["all_readings"] = row
    summary["after_all_fields"] = list(map(label,pool))
    if len(pool) > 1:
        summary["suggest_off"] = choose_off(wide, pool, set())
    if rerun is not None:
        pool, steps = isolate(wide, pool, rerun)
        summary["reruns"] = steps
    summary["remaining"] = list(map(label,pool))
    summary["next"] = ("check_model_scope" if len(pool)==1 else
                       "review_unmodeled" if not pool else "review_intervention")
    return summary


def demo(name):
    c = next((c for c in worlds(4) if label(c)==name), None)
    if c is None:
        raise ValueError("use a canonical scenario label, e.g. notify+shared")
    return diagnose(read(c).__getitem__, lambda disabled: read(tuple(f for f in c if f not in disabled)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--case")
    args = parser.parse_args()
    print(json.dumps(demo(args.case) if args.case else experiment(), ensure_ascii=False, indent=2))
