"""Compare coverage ties on fixed input domains. Scores are read only after selection."""
import argparse
from collections import Counter
from itertools import permutations, product
import json

from replay69 import DOMAIN, FIELDS, inputs, projected, read

AXES = tuple(range(len(FIELDS)))
# The pair (issue, MERGED) is reserved for the malformed-input trial of 69.
KEYS = tuple(k for k in product(*DOMAIN) if k[:2] != ("issues", "MERGED"))


def contrasts(before):
    """Start with old approvals and valid neighbours that differ only in kind."""
    approved = [x for x in KEYS if before[x] == "allowed"]
    seeds = dict.fromkeys(approved)
    for x in approved:
        for kind in DOMAIN[0]:
            other = (kind,) + x[1:]
            if other in KEYS:
                seeds[other] = None
    return tuple(seeds)


def plan(strength, order, seeds=(), limit=None):
    """Select a prefix without access to observed outcomes."""
    if limit is not None and (limit < len(seeds) or limit < 1):
        raise ValueError("insufficient budget")
    if strength not in (2, 3, 4) or tuple(sorted(order)) != AXES:
        raise ValueError("invalid strength or axis permutation")
    if len(set(seeds)) != len(seeds) or not set(seeds) <= set(KEYS):
        raise ValueError("invalid seed")
    candidates = sorted(KEYS, key=lambda x: tuple(DOMAIN[j].index(x[j]) for j in order))
    covers = {x: projected([x], strength) for x in KEYS}
    unseen = set().union(*covers.values())
    rounds = []
    while unseen and (limit is None or len(rounds) < limit):
        forced = len(rounds) < len(seeds)
        if forced:
            winner = seeds[len(rounds)]
            top = ()
        else:
            gains = {k: len(covers[k] & unseen) for k in candidates}
            best = max(gains.values())
            top = tuple(k for k in candidates if gains[k] == best)
            winner = top[0]
        fresh = covers[winner] & unseen
        candidates.remove(winner)
        unseen -= fresh
        # Audit only. Reveals the first irreversible loss under the greedy rule.
        zero = tuple(k for k in candidates if not (covers[k] & unseen))
        rounds.append(dict(chosen=winner, top=top, gain=len(fresh), zero=zero,
                           remaining=len(unseen), scored=0 if forced else len(candidates)+1))
    return rounds


def status(steps, candidate):
    lost, selected, zero = [], None, None
    for i, step in enumerate(steps, 1):
        if step["chosen"] == candidate:
            selected = i
            break
        if candidate in step["top"]:
            lost.append(i)
        if candidate in step["zero"]:
            zero = i
            break
    if selected:
        reason = "picked"
    elif zero:
        reason = "zero_gain"
    else:
        reason = "budget"
    # Zero gain on the final pick is different from an already redundant input.
    stage = reason
    if zero:
        if zero < len(steps):
            stage = "zero_before_stop"
        else:
            stage = "zero_at_limit" if steps[-1]["remaining"] else "zero_at_cover"
    return dict(selected=selected, zero_after=zero, tied_not_picked=lost,
                reason=reason, stage=stage)


def trial(table, strength, order, seeds=(), limit=None, detailed=False):
    steps = plan(strength, order, seeds, limit)
    scored = sum(s["scored"] for s in steps)
    result = dict(tests=len(steps), remaining=steps[-1]["remaining"], scored=scored,
                  comparisons=sum(max(0, s["scored"]-1) for s in steps),
                  stop="budget" if steps[-1]["remaining"] else "covered")
    changed = []
    for k in KEYS:
        earlier, later = table[k]["before"][1], table[k]["after"][1]
        if earlier != later:
            changed.append(dict(row=k, before=earlier, after=later, **status(steps, k)))
    result["changes"] = changed
    if detailed:
        for row in changed:
            unseen = projected([row["row"]], strength)
            row["gain_after"] = []
            for step in steps:
                unseen -= projected([step["chosen"]], strength)
                row["gain_after"].append(len(unseen))
                if not unseen:
                    break
        result.update(order=[FIELDS[i] for i in order], strength=strength, seeds=seeds,
                      rounds=[{k: v for k, v in s.items() if k != "zero"} for s in steps])
    return result


def histogram(values):
    return dict(sorted(Counter(values).items()))


def summarize(trials):
    rows = [t["changes"] for t in trials]
    target = [next(x for x in case if x["before"] == "allowed" and x["after"] == "denied")
              for case in rows]
    all_rows = [x for case in rows for x in case]
    return dict(orders=len(trials), tests=histogram(t["tests"] for t in trials),
                comparisons=histogram(t["comparisons"] for t in trials),
                scored=histogram(t["scored"] for t in trials),
                stop=histogram(t["stop"] for t in trials),
                remaining=histogram(t["remaining"] for t in trials),
                target=histogram(x["reason"] for x in target),
                target_stages=histogram(x["stage"] for x in target),
                target_zero_after=histogram(x["zero_after"] for x in target if x["zero_after"]),
                target_selected=histogram(x["selected"] for x in target if x["selected"]),
                target_last_tie=histogram(x["tied_not_picked"][-1] for x in target
                                          if not x["selected"] and x["tied_not_picked"]),
                change_rows=histogram(x["reason"] for x in all_rows),
                change_stages=histogram(x["stage"] for x in all_rows),
                detected_per_order=histogram(sum(bool(x["selected"]) for x in case) for case in rows))


def report(table):
    seeds = contrasts({k: table[k]["before"][1] for k in KEYS})
    out = {}
    for strength in (2, 3, 4):
        trials = [trial(table, strength, p) for p in permutations(AXES)]
        out["cover_" + str(strength)] = summarize(trials)
        if strength == 3:
            out["cover_3_exactly_16"] = summarize([t for t in trials if t["tests"] == 16])
    for name, initial in [("plain", ()), ("seeded", seeds)]:
        out[name + "_3_limit_16"] = summarize(
            [trial(table, 3, p, initial, 16) for p in permutations(AXES)])
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--order", help="permutation of 01234 or all, prints one JSON record per order")
    ap.add_argument("--strength", choices=(2, 3, 4), type=int, default=3)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--seeded", action="store_true")
    args = ap.parse_args()
    table = inputs(read("matrix69"))
    if args.order is None:
        if args.limit is not None or args.seeded or args.strength != 3:
            ap.error("use --order to specify a custom trial")
        print(json.dumps(report(table), indent=2))
        return
    if args.order != "all" and sorted(args.order) != list("01234"):
        ap.error("order must permute 01234")
    orders = permutations(AXES) if args.order == "all" else [tuple(map(int, args.order))]
    seeds = contrasts({k: table[k]["before"][1] for k in KEYS}) if args.seeded else ()
    for order in orders:
        print(json.dumps(trial(table, args.strength, order, seeds, args.limit, detailed=True)))


if __name__ == "__main__":
    main()
