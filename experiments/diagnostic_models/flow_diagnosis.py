"""Synthetic example, not acceptance. Derived from legacy F-017 / AT-22.

Replay a six-second queue simulation.
All inputs are synthetic. A virtual change is a forecast, never new evidence.
"""
import json
import sys
from collections.abc import Mapping
from pathlib import Path

from diagnosis import contrast, diagnose

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from modules.design_cycle.flow import simulate


RATES = {"healthy": (2, 2), "link": (1, 2), "receiver": (2, 1), "both": (1, 1)}
DEMAND = [2, 2, 2, 2, 0, 0]
BUFFER_MB = 2
# AT-43 compares these effects. +1 means more is better, -1 means less is better.
AT43_EFFECTS = {"sender_drop_mb": -1, "receiver_drop_mb": -1, "sender_peak_mb": -1,
                "receiver_peak_mb": -1, "dropped_mb": -1, "delivered_mb": 1}
COLUMNS = ["total", "delivered", "dropped", "pending"]


def _trial(model):
    run = simulate(model, {})
    summary = {"link_mb_s": model["links"][0]["capacity"], "receiver_mb_s": model["service"],
               "sender_peak_mb": run["queues"]["worker"]["peak"],
               "receiver_peak_mb": run["queues"]["store"]["peak"],
               "sender_drop_mb": run["queues"]["worker"]["dropped"],
               "receiver_drop_mb": run["queues"]["store"]["dropped"],
               "delivered_mb": run["delivered"], "dropped_mb": run["dropped"],
               "pending_mb": run["pending"], "peak_mb": run["peak"],
               "max_delivered_wait_s": run["max_delivered_wait_s"]}
    # Time starts at zero. The observable series omits topology and capacity.
    series = [[r[key] for key in COLUMNS] for r in run["timeline"]]
    return summary, series


def _compare(link, receiver):
    model = {"seconds": len(DEMAND), "sources": {"worker": DEMAND}, "buffer": BUFFER_MB,
             "links": [{"id": "report", "a": "worker", "b": "store", "capacity": link}],
             "sink": "store", "service": receiver}
    base, series = _trial(model)
    plans = {"none": base}
    # Set both fields each time. A single change must not inherit the previous one.
    for name, rates in (("link", (2, receiver)), ("receiver", (link, 2)), ("both", (2, 2))):
        model["links"][0]["capacity"], model["service"] = rates
        plans[name] = base if rates == (link, receiver) else _trial(model)[0]
    # Restore the changed configuration and replay from empty queues, not live recovery.
    model["links"][0]["capacity"], model["service"] = link, receiver
    plans["rollback"] = _trial(model)[0]
    return plans, series


def _same(value, expected):
    """Equal in type and value, item by item. == alone takes 2.0 and True for 2 and 1."""
    if type(value) is not type(expected):
        return False
    if isinstance(expected, dict):
        return value.keys() == expected.keys() and all(_same(value[k], v) for k, v in expected.items())
    if isinstance(expected, (list, tuple)):
        return len(value) == len(expected) and all(map(_same, value, expected))
    return value == expected


def compare_at43(before, after):
    """Compare each AT-43 effect. This is never an acceptance verdict.

    A record holds its acceptance ID, conditions and observed values. Without the
    current ID, the AT-43 conditions or a measured value, the effect is on hold.
    So is a damaged record: conditions must match in type, and a measured value is
    a finite number of zero or more.
    """
    def table(value):
        return dict(value.items()) if isinstance(value, Mapping) else {}

    def observed(record, rates):
        record = table(record)
        given = table(record.get("conditions"))
        pair = (given.get("link_mb_s"), given.get("receiver_mb_s"))
        current = (isinstance(record.get("acceptance"), str) and record["acceptance"] == "AT-43"
                   and _same(given.get("demand_mb_per_second"), DEMAND)
                   and _same(given.get("buffer_mb_per_queue"), BUFFER_MB)
                   and any(_same(pair, rate) for rate in rates))
        values = table(record.get("observed")) if current else {}
        return {key: value for key, value in values.items()
                if type(value) in (int, float) and 0 <= value < float("inf")}

    old = observed(before, [(1, 1)])
    new = observed(after, RATES.values())
    effects = {}
    for key, better in AT43_EFFECTS.items():
        a, b = old.get(key), new.get(key)
        if a is None or b is None:
            effects[key] = "hold:missing"
        elif a == b:
            effects[key] = "unchanged"
        else:
            effects[key] = "improved" if (b > a) == (better > 0) else "worsened"
    return effects


def report():
    changes, predictions = {}, {}
    for name, (link, receiver) in RATES.items():
        plans, timeline = _compare(link, receiver)
        base = plans["none"]
        changes[name] = plans
        predictions[name] = {"timeline_mb": timeline, "sender_drop_mb": base["sender_drop_mb"],
                             "receiver_drop_mb": base["receiver_drop_mb"],
                             "link_trial_drop_mb": plans["link"]["dropped_mb"]}

    # Hand-derived counters, independent of simulate(). A missing counter is not zero.
    loss = [[2, 1, 0, 1], [4, 2, 0, 2], [6, 3, 1, 2], [8, 4, 2, 2], [8, 5, 2, 1], [8, 6, 2, 0]]
    control = [[n, n, 0, 0] for n in (2, 4, 6, 8, 8, 8)]
    cases = {"control": (control, 0, 0), "aggregate": (loss, None, None),
             "sender_loss": (loss, 2, 0), "receiver_loss": (loss, 0, 2)}
    results = {case: diagnose(predictions, {"timeline_mb": series, "sender_drop_mb": sender,
                                          "receiver_drop_mb": receiver, "link_trial_drop_mb": None})
               for case, (series, sender, receiver) in cases.items()}
    # Only the observed section counters distinguish these two loss locations.
    fields = ("sender_drop_mb", "receiver_drop_mb")
    observed = [{k: results[name]["observed"][k] for k in fields}
                for name in ("sender_loss", "receiver_loss")]
    coverage = contrast(observed, [predictions["link"], predictions["receiver"]])
    return {"section_coverage": coverage,
            "scope": "synthetic example, not acceptance; derived from legacy F-017/AT-22; see UH-32..35 / F-032..035 / AT-41..44",
            "demand_mb_per_second": DEMAND,
            "buffer_mb_per_queue": BUFFER_MB, "timeline_columns": COLUMNS,
            "predictions": predictions, "diagnoses": results, "changes": changes}


if __name__ == "__main__":
    print(json.dumps(report(), indent=2, allow_nan=False))
