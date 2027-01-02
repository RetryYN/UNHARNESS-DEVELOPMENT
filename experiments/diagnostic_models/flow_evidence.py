"""Reproduce individual synthetic observations. No product acceptance verdicts."""
from copy import deepcopy

from flow_diagnosis import BUFFER_MB, DEMAND, RATES, _same, diagnose, report


def _observations(run):
    predictions = run["predictions"]
    plans = run["changes"]["both"]
    losses = {name: item["dropped_mb"] for name, item in plans.items()}
    # These are independent probes, not a count of the proposed tests.
    cases = {"missing": {"sender_drop_mb": None},
             "conflict": {"sender_drop_mb": 2, "receiver_drop_mb": 2}}
    return {
        "AT-41": predictions,
        "AT-42": {key: run[key] for key in ("diagnoses", "section_coverage")},
        "AT-43": {"plans": plans,
                  "all_zero_loss": [k for k in ("none", "link", "receiver", "both") if losses[k] == 0],
                  "single_zero_loss": [k for k in ("link", "receiver") if losses[k] == 0]},
        "AT-44": {name: diagnose(predictions, observed) for name, observed in cases.items()},
    }


def rerun():
    """Execute the current fixture and return independent JSON records by acceptance ID."""
    run = report()
    inputs = {"demand_mb_per_second": DEMAND, "buffer_mb_per_queue": BUFFER_MB,
              "rates": {name: list(pair) for name, pair in RATES.items()}}
    return {key: deepcopy(dict(acceptance=key, target="flow-six-seconds", revision=1,
                               origin=run["scope"], conditions=inputs, observed=value,
                               unverified="README.md: " + key + " 未実施の操作"))
            for key, value in _observations(run).items()}


def reconcile(records):
    """Compare with a fresh replay, never infer a missing result from another feature."""
    if type(records) is not dict:
        records = {}
    states = {}
    for key, reference in rerun().items():
        row = records.get(key)
        if type(row) is not dict or not _same(row.get("acceptance"), key):
            states[key] = "hold:missing current ID"
        elif any(not _same(row.get(k), reference[k]) for k in ("target", "revision", "conditions")):
            states[key] = "hold:wrong or missing conditions"
        elif any(not _same(row.get(k), reference[k]) for k in ("origin", "unverified")):
            states[key] = "hold:wrong or missing scope"
        elif type(row.get("observed")) is not dict or not row["observed"]:
            states[key] = "hold:no observation"
        elif not _same(row["observed"], reference["observed"]):
            states[key] = "hold:observation differs from replay"
        else:
            states[key] = "reproduced"
    return states
