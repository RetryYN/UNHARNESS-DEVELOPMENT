"""Read-only efficiency report for the same plan and observations as supervisor_metrics.

The trusted recorder may add these observations, in the original clock and
bound to the indicated event, attempt and version. See the companion test.
  windows[].serial_reason: reason code for a missed parallel opportunity
  failed.investigation_started_ms: first investigation start for this failed job
  reviewed.requested_ms or rejected.requested_ms: request for that verdict
  completed.merged_ms: verified integration time, distinct from delivery
  changes[ID].usage_complete and .usage: verified, non-overlapping actuals
      for all attempts and overhead. Attribute each charge once, with a
      globally stable settlement ref, source-qualified unit and integer amount.
trial_record.py derives requested_ms and merged_ms from the sources. Its record may
only be extended by the others. Any further change is refused, see fingerprint().
Missing timings remain null. Never sum overlapping waits to infer elapsed time.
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


def opportunities(windows, score):
    """Count wall time once per disjoint interval, regardless of spare worker count."""
    capacity, reasons = score["capacity"], Counter()
    for row in windows:
        if len(row["eligible"]) >= 2 and len(row["running"]) == 1:
            reason = row.get("serial_reason")
            if reason not in ("dispatch", "handoff", "review", "ci", "integration", "other"):
                reason = "unknown"
            reasons[reason] += row["end"] - row["begin"]
    # Only the recorder can establish why execution was sequential.
    report = {k: capacity[k] for k in ("possible_ms", "parallel_ms", "parallel_rate",
                                       "unassigned_ms", "unknown_ms")}
    report.update((k, score[k]) for k in ("parallel_use", "undecided_ms", "worker_wait_ms"))
    if not windows:
        report.update(possible_ms=None, parallel_ms=None, unassigned_ms=None,
                      undecided_ms=None, worker_wait_ms=None)
    return dict(report, serial_ms=dict(reasons) if windows else None)


def between(value, start, end):
    return type(value) is int and start <= value <= end


def response(incidents, end, repair=None):
    # The response starts with the first failure in the group.
    start = min(event["at"] for event in incidents)
    until = repair if repair is not None else end
    # Investigation order can differ from failure order. Each start must
    # belong to its own job, even though the response clock is shared.
    delays = (event["investigation_started_ms"] - start for event in incidents
              if between(event.get("investigation_started_ms"), event["at"], until))
    return dict(investigation_ms=min(delays, default=None),
                repair_ms=repair - start if repair is not None else None)


def waits(events, result, end):
    """Only inspect traces already checked by the shared scorer, including replays."""
    earliest = result["started_ms"]
    failures, reviews, incidents = [], [], []
    checked = reviewed = ready = merged = None
    expires = 0
    for event in events:
        kind, at = event["kind"], event["at"]
        if kind in ("failed", "rejected", "repair_started"):
            checked = reviewed = ready = None
        # Check the previous expiry before replacing it with a renewal.
        if kind == "revoked" or at >= expires:
            reviewed = ready = None
        if kind == "failed":
            incidents.append(event)
        elif kind in ("repair_started", "revoked"):
            earliest = at
            if kind == "repair_started" and incidents:
                failures.append(response(incidents, end, at))
                incidents.clear()
        elif kind == "checked":
            checked = event["head"], event["tree"]
        elif kind in ("reviewed", "rejected"):
            if kind == "reviewed":
                reviewed = event["head"], event["tree"]
                expires = event["expires"]
            requested = event.get("requested_ms")
            reviews.append(at - requested if between(requested, earliest, at) else None)
        elif kind == "completed":
            when = event.get("merged_ms")
            if ready is not None and between(when, ready, at):
                merged = when - ready
        # Preserve the start of uninterrupted eligibility for this exact version.
        if checked is None or checked != reviewed:
            ready = None
        elif ready is None:
            ready = at
    if incidents:
        failures.append(response(incidents, end))
    return dict(ci=failures, review_ms=reviews, merge_ms=merged,
                receipt_ms=result["receipt_ms"], pending_receipt_ms=result["pending_receipt_ms"])


INVISIBLE_BOUNDARY = "\u200b\ufeff"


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
            require(key == key.strip() and unit == unit.strip()
                    and key == key.strip(INVISIBLE_BOUNDARY)
                    and unit == unit.strip(INVISIBLE_BOUNDARY),
                    "whitespace or invisible boundary in actual reference or unit")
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
    # Reuse the scorer's event selection, including attempt binding, and its
    # corrected windows. Only numeric aggregates may leave the recorder.
    timelines, windows = {}, []
    score = metrics.measure(plan, observations, timelines=timelines, corrected=windows)
    results, runs = score["changes"], observations["changes"]
    delays = dict.fromkeys(results)
    accepted = count_receipts(plan, observations, results)
    for key, row in results.items():
        if row["state"] == "unobserved" or "started_ms" not in row:
            continue
        delays[key] = waits(timelines[key], row, observations["through_ms"])
    try:
        usage = consumption(runs.values(), accepted) if all(delays.values()) else None
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
        usage = None  # Ambiguous charges do not invalidate observed waits.
    return dict(mode=score["mode"], accepted=accepted, usage=usage, waits=delays,
                observed=opportunities(windows, score))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("observations", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(measure(read(args.plan), read(args.observations)), sort_keys=True))
    except metrics.Unjudged as exc:
        parser.error(str(exc))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError):
        parser.error("incomplete or invalid efficiency observations")


if __name__ == "__main__":
    main()
