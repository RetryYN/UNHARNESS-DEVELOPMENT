"""Exact finite DTMC via stormpy 2.0.0, independent of PRISM input files."""
from fractions import Fraction
import json
import stormpy as storm

# The first state with R must satisfy the guard. A later exit cannot rescue R.
GUARDS = {
    "starts": 'P=? [ !"R" U ("R" & "slot" & "F" & "P" & "C_current") ]',
    "mutant": 'P=? [ !"R" U ("R" & "slot" & "F" & "P") ]',
}


def model(retry_weight, live, slot):
    # Each bit records a delivered message, including stale child notifications.
    bits = {1: "F", 2: "P", 4: "C_current", 8: "R"}
    labels = storm.models.StateLabeling(16)
    for name in ["init", "slot", *bits.values()]:
        labels.add_label(name)
    labels.add_label_to_state("init", 0)
    matrix = storm.datastructures.SparseMatrixBuilder[storm.Rational](16, 16, 33)
    for seen in range(16):
        if slot:
            labels.add_label_to_state("slot", seen)
        pending = {}
        for bit, name in bits.items():
            if not seen & bit:
                pending[seen | bit] = retry_weight if name == "R" else 1
            elif live or name != "C_current":
                labels.add_label_to_state(name, seen)
        if not pending:
            pending[seen] = 1
        total = sum(pending.values())
        for target, weight in sorted(pending.items()):
            matrix.add_next_value(seen, target, storm.Rational(weight) / storm.Rational(total))
    parts = storm.models.SparseModelComponents[storm.Rational](matrix.build(), labels)
    return storm.models.SparseDtmc[storm.Rational](parts)


def probability(chain, query):
    exact = storm.model_checking(chain, storm.parse_property(query)).get_value(0)
    # Preserve the exact fraction until the final conversion to nearest float.
    return float(Fraction(str(exact)))


def run():
    results = {}
    for scenario, weight in (("uniform", 1), ("early_retry", 3)):
        results[scenario] = {}
        for age in ("live", "stale"):
            for capacity in ("slot", "full"):
                chain = model(weight, age == "live", capacity == "slot")
                results[scenario][f"{age}_{capacity}"] = {
                    key: probability(chain, query)
                    for key, query in GUARDS.items()
                }
    return results


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
