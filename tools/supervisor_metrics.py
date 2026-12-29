"""Read-only scoring of three preselected changes. No dispatch, approval or merge.

Pass PLAN.json and OBSERVATIONS.json from a trusted recorder. Use one clock in
milliseconds. The recorder checks provenance, binds each event to its run and
generation, and only marks a trace complete if intervention tracking also worked.
Configuration identifies the tool version, settings and roster. See the companion
test for a complete synthetic input. Raw event references stay out of the report.
"""
import argparse
import json
from pathlib import Path

from design_views import read, require
from process_plan import identifiers, text


def stamp(value):
    require(type(value) is int and value >= 0, "expected milliseconds")
    return value


def capacity(windows, begin, end):
    """Disjoint windows. Eligible maps mutually independent work to distinct suitable workers.

    Include actual work in that matching. Running is the subset actually executing,
    without reservations. A gap means missing observations, never zero idle time.
    """
    idle = possible = parallel = unknown = 0
    waiting = {}
    for row in windows:
        start, stop = stamp(row["begin"]), stamp(row["end"])
        require(begin <= start < stop <= end, "overlapping or invalid windows")
        unknown += start - begin
        begin = stop
        matched, running = row["eligible"], row["running"]
        identifiers(list(matched.keys()), "operations")
        identifiers(list(matched.values()), "workers")
        identifiers(running, "running")
        require(set(running) <= matched.keys(), "running outside matching")
        duration = stop - start
        free = matched.keys() - set(running)
        for op in free:
            waiting[op] = waiting.get(op, 0) + duration
        if free:
            idle += duration
        if len(matched) >= 2:
            possible += duration
            if len(running) >= 2:
                parallel += duration
    return dict(unassigned_ms=idle, dispatch_wait_ms=waiting, unknown_ms=unknown + end - begin,
                possible_ms=possible, parallel_ms=parallel, parallel_rate=parallel / possible if possible else None)


def trace(plan, item, run, end, seen):
    require(all(run[k] == plan[k] for k in ("config", "mode"))
            and all(run[k] == item[k] for k in ("request", "target")), "changed-trial")
    start = failed = checked = reviewed = completed = received = None
    repairs, interventions = [], 0
    last = plan["fixed_ms"]
    for event in run["events"]:
        kind, when, ref = event["kind"], stamp(event["at"]), event["ref"]
        require(text(ref), "missing-reference")
        if ref in seen:
            require(seen[ref] == (item["id"], event), "conflicting-reference")
            continue  # Retransmission of the same observation.
        seen[ref] = item["id"], event
        require(last <= when <= end and when > plan["fixed_ms"], "invalid-clock")
        last = when
        if received is not None and kind != "intervention":
            raise ValueError("changed-after-receipt")
        if kind == "intervention":
            interventions += 1
        elif kind in ("decision", "reserved"):
            continue  # Planned decision or booking. Neither proves work started.
        elif kind == "started":
            require(start is None, "duplicate-start")
            start = when
        elif start is None:
            raise ValueError("not-started")
        elif kind == "failed":
            failed = when if failed is None else failed
            checked = reviewed = None
        elif kind == "repair_started":
            require(failed is not None, "missing-failure")
            repairs.append(when - failed)
            failed = None
        elif kind in ("revoked", "rejected"):
            reviewed = None
        elif kind in ("checked", "reviewed", "completed", "received"):
            head = event["head"]
            require(text(head), "missing-version")
            if kind == "checked":
                checked = head
            elif kind == "reviewed":
                require(event["independent"] is True, "self-review")
                reviewed = head, stamp(event["expires"])
            elif kind == "completed":
                require(completed is None, "duplicate-completion")
                require(checked == head and reviewed and reviewed[0] == head
                        and when < reviewed[1] and failed is None, "premature-completion")
                completed = head, when
            else:
                require(completed and received is None and completed[0] == head
                        and event["recipient"] == item["recipient"], "wrong-receipt")
                require(checked == head and reviewed and reviewed[0] == head
                        and when < reviewed[1] and failed is None, "recheck")
                received = when
        else:
            raise ValueError("unknown-event")
    state = ("unobserved" if run["complete"] is not True else "not-started" if start is None
             else "repair" if failed is not None else "check" if not checked
             else "review" if not reviewed or reviewed[0] != checked or not received and reviewed[1] <= end
             else "recheck" if completed and checked != completed[0]
             else "deliver" if not completed else "receive" if not received
             else "assisted" if interventions else "autonomous")
    return dict(state=state, started_ms=start, interventions=interventions, repair_ms=repairs,
                pending_repair_ms=end - failed if failed is not None else None,
                receipt_ms=received - completed[1] if received else None,
                pending_receipt_ms=end - completed[1] if completed and not received else None)


def measure(plan, observations):
    begin, end = stamp(plan["fixed_ms"]), stamp(observations["through_ms"])
    changes = plan["changes"]
    require(begin < end and plan["mode"] in ("trial", "live") and text(plan["config"])
            and isinstance(changes, list) and len(changes) == 3, "expected three planned changes")
    keys = [item["id"] for item in changes]
    identifiers(keys, "changes")
    identifiers([item["request"] for item in changes], "distinct requests")
    require(all(text(item[k]) for item in changes for k in ("request", "target", "recipient")),
            "missing planned identity")
    runs = observations["changes"]
    require(runs.keys() <= set(keys), "unplanned change")
    results, seen = {}, {}
    for item in changes:
        key = item["id"]
        try:
            results[key] = trace(plan, item, runs[key], end, seen)
        except (KeyError, TypeError):
            results[key] = dict(state="unobserved")
        except ValueError as exc:
            results[key] = dict(state=str(exc))
    windows = capacity(observations["windows"], begin, end)
    count = sum(r["state"] == "autonomous" for r in results.values())
    starts = [r.get("started_ms") for r in results.values()]
    consecutive = count == 3 and starts == sorted(starts) and not windows["unknown_ms"]
    # Separate exercise. An offer, or a different operation, is not a resumption.
    handoff = observations.get("handoff")
    resume = None
    if handoff and text(handoff.get("operation")) and handoff["operation"] == handoff.get("started_operation"):
        changed, started = stamp(handoff["switched_ms"]), stamp(handoff["started_ms"])
        require(changed <= started, "invalid handoff")
        resume = started - changed
    return dict(mode=plan["mode"], changes=results, autonomous=count, planned=len(changes),
                rate=count / len(changes), consecutive=consecutive, live_confirmed=plan["mode"] == "live" and consecutive,
                capacity=windows, handoff_resume_ms=resume)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("observations", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(measure(read(args.plan), read(args.observations)), sort_keys=True))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError):
        parser.error("incomplete or invalid trial records")


if __name__ == "__main__":
    main()
