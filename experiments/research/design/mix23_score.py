"""Score recorded combination trials. The current execution is never timed here."""
from statistics import median

from delta_score import compare, summarize
from mix23 import CASES, METHODS, PLANS, check, frozen, orders
from serial_score import selection_summary


def validate(trials):
    check(trials.keys() == CASES.keys())
    for key, rounds in trials.items():
        for row, order in zip(rounds, orders(key), strict=True):
            check([p for p, ns in row] == order)
            check(all(type(ns) is int and ns > 0 for p, ns in row))


def median_times(trials, omit=None):
    return {k: {p: median(t for i, row in enumerate(rounds) if i != omit
                          for name, t in row if name == p) / 1e6 for p in PLANS}
            for k, rounds in trials.items()}


def assess(tickets, actual):
    out = {}
    for m in METHODS:
        picks, chosen, combined = [], [], {}
        for key, ticket in tickets.items():
            pred = ticket[m]
            times = actual[key]
            before = times["keep"]
            best = min(times, key=times.get)
            pick = pred["pick"]
            picks.append(dict(index=PLANS.index(pick), best=best, exact=pick == best,
                              regret_pct=100 * (times[pick]/times[best] - 1),
                              saved_pct=100 * (1 - times[pick]/before),
                              possible_pct=100 * (1 - times[best]/before)))

            def contrast(plan):
                return compare(ticket["base_ms"], pred["ms"][plan], before, times[plan])

            if pick != "keep":
                chosen.append(contrast(pick))
            combined[key] = [contrast("CI"), contrast("CV")]
        selection = selection_summary(picks)
        selection["false_positive"] = selection["chosen"] - selection["shorter"]
        out[m] = dict(selection=selection,
                      chosen=summarize(chosen),
                      combined=summarize([row for pair in combined.values() for row in pair]))
        for group, repeated in (("distinct", False), ("repeated", True)):
            out[m][group] = summarize([row for key, pair in combined.items()
                                       if (CASES[key][1] != CASES[key][2]) == repeated
                                       for row in pair])
    return out


def exploratory(tickets, actual):
    """Post-hoc sensitivity only. Never change the fixed predictions or scoring."""
    pct_vs_single = {}
    alternatives = {}
    for name in ("uncapped", "product"):
        exact = within = 0
        comparisons = []
        for key, ticket in tickets.items():
            base = ticket["base_ms"]
            times = actual[key]
            pick = ticket["overlap"]["pick"]
            if pick in ("CI", "CV"):
                single = min(times[p] for p in ("keep", "C", "I", "V"))
                pct_vs_single[key] = 100 * (1 - times[pick]/single)
            gain = dict(ticket["add"]["ms"])
            for p in ("I", "V"):
                joint = "C" + p
                if name == "uncapped":
                    gain[joint] = ticket["raw_add_ms"][joint]
                else:
                    gain[joint] = base - (base - gain["C"]) * (base - gain[p]) / base
                comparisons.append(compare(base, gain[joint], times["keep"], times[joint]))
            best = max(PLANS, key=gain.get)
            chosen = best if gain[best] >= .05 * base else "keep"
            exact += chosen == min(times, key=times.get)
            within += times[chosen] <= 1.05 * min(times.values())
        alternatives[name] = dict(exact=exact, within5=within,
                                  shorter=summarize(comparisons)["shorter"])
    return dict(versus_single_pct=pct_vs_single, alternatives=alternatives)


def score(old, baseline, trials):
    tickets = frozen(old, baseline)["predictions"]["rows"]
    validate(trials)
    current = median_times(trials)
    result = assess(tickets, current)
    result["actual_ms"] = current
    result["exploratory"] = exploratory(tickets, current)
    result["capped"] = sum(value > row["base_ms"]
                           for row in tickets.values() for value in row["raw_add_ms"].values())
    sensitivity = []
    for i in range(9):
        part = assess(tickets, median_times(trials, omit=i))
        sensitivity.append({m: dict(shorter=part[m]["combined"]["shorter"],
                                    within5=part[m]["selection"]["within5"],
                                    exact=part[m]["selection"]["exact"]) for m in METHODS})
    result["omit_round"] = sensitivity
    return result
