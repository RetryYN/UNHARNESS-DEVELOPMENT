"""Read-only efficiency report for the same plan and observations as supervisor_metrics.

The trusted recorder may add these observations, in the original clock and
bound to the indicated event, attempt and version. See the companion test.
  windows[].serial_reason: reason code for a missed parallel opportunity
  changes[ID].usage_complete and .usage: verified, non-overlapping actuals
      for all attempts and overhead. Attribute each charge once, with a
      globally stable settlement ref, source-qualified unit and integer amount.
The observed section covers recorded intervals only. A serial reason identifies
one active worker despite additional eligible work, not proof of fault. Accepted
counts verified receipts, including assisted ones, regardless of autonomy.
"""
import argparse
from collections import Counter
import json
from pathlib import Path

from design_views import read, require
from process_plan import text
import supervisor_metrics as metrics


def opportunities(windows, capacity):
    """Count wall time once per disjoint interval, regardless of spare worker count."""
    reasons = Counter()
    for row in windows:
        if len(row["eligible"]) >= 2 and len(row["running"]) == 1:
            reason = row.get("serial_reason")
            if reason not in ("dispatch", "handoff", "review", "ci", "integration", "other"):
                reason = "unknown"
            reasons[reason] += row["end"] - row["begin"]
    # Only the recorder can establish why execution was sequential.
    report = {k: capacity[k] for k in ("possible_ms", "parallel_ms", "parallel_rate",
                                       "unassigned_ms", "unknown_ms")}
    if not windows:
        report.update(possible_ms=None, parallel_ms=None, unassigned_ms=None)
    return dict(report, serial_ms=dict(reasons) if windows else None)


def consumption(runs, accepted):
    """Include failed attempts, but not duplicate postings or unverified estimates."""
    seen, totals = {}, Counter()
    for run in runs:
        rows = run.get("usage")
        if run.get("usage_complete") is not True or not isinstance(rows, list) or not rows:
            return None
        for row in rows:
            # The recorder must reconcile cumulative and child charges first.
            require(row.keys() == {"ref", "unit", "amount"}, "unreconciled actual")
            key, unit, amount = row["ref"], row["unit"], row["amount"]
            require(text(key) and text(unit) and type(amount) is int and amount >= 0, "invalid actual")
            entry = run["request"], unit, amount
            if key in seen:
                require(seen[key] == entry, "conflicting actual")
                continue
            seen[key] = entry
            totals[unit] += amount
    return {unit: dict(total=n, per_accepted=n / accepted if accepted else None)
            for unit, n in totals.items()}


def count_receipts(plan, observations, results):
    """Count verified, unique receipts independently of activity evidence."""
    receipts = {}
    for key, row in results.items():
        received = (row.get("receipt_ms") is not None
                    and row["state"] not in ("unobserved", "duplicate-result"))
        receipts[key] = {"state": "assisted" if received else "unobserved"}

    if any(row.get("receipt_ms") is not None
           and row["state"] in ("no-observed-work", "no-observed-repair")
           for row in results.values()):
        # Activity can mask a duplicate state. Recover the scorer's claims,
        # including claims retained when a later receipt is invalid.
        seen, claims = {}, {}
        for item in plan["changes"]:
            try:
                metrics.trace(plan, item, observations["changes"][item["id"]],
                              observations["through_ms"], seen, claims)
            except (KeyError, TypeError, ValueError):
                continue
        metrics.reconcile_activity(receipts, {}, claims, [])

    return sum(row["state"] == "assisted" for row in receipts.values())


def measure(plan, observations):
    score = metrics.measure(plan, observations)
    results, runs = score["changes"], observations["changes"]
    complete = True
    accepted = count_receipts(plan, observations, results)
    for row in results.values():
        if row["state"] == "unobserved" or "started_ms" not in row:
            complete = False
            continue
    try:
        usage = consumption(runs.values(), accepted) if complete else None
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        usage = None  # Ambiguous charges do not invalidate observed opportunity.
    return dict(mode=score["mode"], accepted=accepted, usage=usage,
                observed=opportunities(observations["windows"], score["capacity"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("observations", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(measure(read(args.plan), read(args.observations)), sort_keys=True))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError):
        parser.error("incomplete or invalid efficiency observations")


if __name__ == "__main__":
    main()
