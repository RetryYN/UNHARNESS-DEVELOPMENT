"""Allocate a bounded number of checks before opening any outcome."""
from selection32 import digest, require

# False adoption, missed opportunity, per-check cost, fraction of wrong
# decisions a check corrects. All values are scenario assumptions.
SCENARIOS = {
    "base": (4, 1, .20, 1),
    "equal": (1, 1, .20, 1),
    "miss_costly": (1, 4, .20, 1),
    "expensive": (4, 1, .60, 1),
    "imperfect": (4, 1, .20, .8),
}


def decide(rows, name, seed, scenario):
    fp, fn, cost, sensitivity = SCENARIOS[scenario]
    limit = len(rows)//10
    probabilities = {k:r[-1]/84 for k,r in rows.items()}
    require(all(0 <= p <= 1 for p in probabilities.values()))
    predicted = {k:r[1][r[-2]] for k,r in rows.items()}
    point = {k for k,g in predicted.items() if g >= .05}
    beneficial = {k for k,p in probabilities.items() if (1-p)*fp <= p*fn}
    at_risk = {k:min(p*fn, (1-p)*fp) for k,p in probabilities.items()}
    order = sorted(rows, key=lambda k:digest(["checks34", name, seed, k]))
    random = set(order[:limit])
    near = set(sorted(order, key=lambda k:abs(predicted[k]-.05))[:limit])
    by_value = sorted(order, key=lambda k:-at_risk[k])[:limit]
    worthwhile = {k for k in by_value if sensitivity*at_risk[k] > cost}
    return {
        "skip": (set(), set()), "accept": (set(rows), set()),
        "point": (point, set()), "point_near": (point, near),
        "cost": (beneficial, set()), "random": (beneficial, random),
        "near": (beneficial, near), "risk": (beneficial, set(by_value)),
        "net": (beneficial, worthwhile),
    }
