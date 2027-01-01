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
import re

from design_views import read, require
from process_plan import identifiers, names, text, waves


class Unjudged(ValueError):
    """The record does not say that the recorder confirmed receipts as the scorer does."""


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


def prerequisites(changes):
    """Dependencies fixed with the plan, direct and indirect. An undeclared one is missing, not empty."""
    keys = [item["id"] for item in changes]
    after = {item["id"]: names(item["after"], keys, "after") for item in changes if "after" in item}
    for wave in waves(after):
        for key in wave:
            if key in after:
                after[key] = list(dict.fromkeys(
                    need for direct in after[key] for need in (direct, *after.get(direct, []))))
    return after


def received(results, needs):
    """When the last prerequisite was received, infinity if never, and whether a receipt is unknown."""
    known = [results[need]["received_ms"] for need in needs if "received_ms" in results[need]]
    return float("inf") if None in known else max(known, default=0), len(known) < len(needs)


def lifespans(results, completions, runs):
    """When each change started and was completed, as far as its record shows it."""
    never = float("inf")
    return {key: (never if row["state"] == "not-started" and runs[key]["complete"] is True  # A held one may have run.
                  else row.get("started_ms") or 0, completions[key][0] if key in completions else never)
            for key, row in results.items()}


def opportunities(windows, after, results, spans):
    """Work before the receipt of a prerequisite is no parallel opportunity, even if it was running.

    Such work is blocked. If the receipt is unknown, the work is unsure instead: neither an
    opportunity nor proof that there was none. Unsure maps it to whether it was running.
    The recorder judged the same receipts to name idle work, so only running work is corrected.
    Work runs only after its start, and no window names it after its completion. Anything else is refused.
    What happened in between, such as a wait for CI, is not compared. The recorder answers for that.
    """
    rows, ordered = [], any(after.values())
    for row in windows:
        blocked, running = row.get("blocked", {}), set(row["running"])
        require(isinstance(blocked, dict) and not blocked.keys() & row["eligible"].keys()
                and all(reason in ("dependency", "worker") for reason in blocked.values()), "invalid blocked work")
        idle = names(row.get("unsure", []), results, "unsure") if ordered else []  # Older records may use the name.
        require(not set(idle) & (blocked.keys() | row["eligible"].keys()), "invalid unsure work")
        for key in (row["eligible"].keys() - running | blocked.keys()) if ordered else ():
            last, unknown = received(results, after.get(key, []))
            require(last >= row["end"] if blocked.get(key) == "dependency"
                    else last <= row["begin"] and (key in blocked or not unknown), "idle work contradicts the receipts")
        for key in idle:  # The others were received, so only the unknown receipt leaves the order open.
            last, unknown = received(results, after.get(key, []))
            require(unknown and last <= row["begin"], "idle work contradicts the receipts")
        for key in {*row["eligible"], *blocked, *running, *idle} if ordered else ():
            start, stop = spans.get(key, (0, float("inf")))
            require((key not in running or start <= row["begin"]) and row["end"] <= stop,
                    "work ran before its start or was left after its completion")
        ready = {key: received(results, after.get(key, [])) for key in running}
        edges = sorted({row["begin"], row["end"],
                        *(at for at, _ in ready.values() if row["begin"] < at < row["end"])})
        for begin, end in zip(edges, edges[1:]):
            early = {key for key, (at, _) in ready.items() if at > begin}
            unsure = dict.fromkeys(idle, False) | {
                key: True for key, (_, unknown) in ready.items() if unknown and key not in early}
            left = row["eligible"].keys() - early - unsure.keys()
            rows.append(row | dict(
                begin=begin, end=end, running=[key for key in row["running"] if key in left],
                eligible={key: worker for key, worker in row["eligible"].items() if key in left},
                blocked=blocked | dict.fromkeys(early, "dependency"), unsure=unsure))
    return rows


def reconcile_order(results, after, runs):
    """The plan fixes the order. Only a start after every receipt is a confirmed completion.

    Only the recorder can order a start and a valid receipt within one millisecond.
    """
    for key, needs in after.items():
        row = results[key]
        if row["state"] in ("autonomous", "assisted"):
            last, unknown = received(results, needs)
            if row["started_ms"] < last or row["started_ms"] == last and runs[key].get("started_early") is True:
                row["state"] = "started-before-prerequisite"
            elif unknown:
                row["state"] = "prerequisite-unknown"


def parallel_use(windows, results, capacity):
    """Whether parallel opportunities were used, apart from autonomous completion.

    Work that has not started is either eligible or blocked for a recorded reason.
    Without either, nobody can tell whether it was left unassigned. This also covers
    records made before the reasons existed. Never read that time as no opportunity.
    """
    undecided = busy = 0
    hidden = False
    for row in windows:
        begin, end, blocked, unsure = row["begin"], row["end"], row["blocked"], row["unsure"]
        latest = end if unsure else begin
        for key, result in results.items():
            if key not in row["eligible"] and key not in blocked:
                start = None if result["state"] == "unobserved" else result.get("started_ms")
                latest = max(latest, end if start is None else min(start, end))
        undecided += latest - begin
        busy += end - begin if "worker" in blocked.values() else 0
        hidden |= any(unsure.values()) and len(row["running"]) + sum(unsure.values()) >= 2
    if capacity["unknown_ms"] or hidden:
        use = "unknown"
    elif capacity["possible_ms"] and not capacity["parallel_ms"]:
        use = "unused"  # The remaining undecided time cannot hide parallel work, only more opportunities.
    elif undecided:
        use = "unknown"
    else:
        use = "used" if capacity["possible_ms"] else "none"
    return dict(parallel_use=use, undecided_ms=undecided, worker_wait_ms=busy)


def trace(plan, item, run, end, seen, claims, timeline=None):
    """Keep validated output identities even if a later event invalidates the receipt."""
    require(all(run[k] == plan[k] for k in ("config", "mode"))
            and all(run[k] == item[k] for k in ("request", "target")), "changed-trial")
    start = failed = checked = reviewed = completed = received = None
    repairs, interventions = [], 0
    phases, first_evidence = [], {}
    phase, previous, retired, observed = None, set(), set(), set()

    delayed = {}
    withdrawn = None
    disputed = set()
    # Index explicit provenance across the whole trace, even if a result arrived
    # after completion. This only tightens attribution, never grants approval.
    bound = {}
    for event in run["events"]:
        if event["kind"] in ("checked", "reviewed", "failed", "rejected", "revoked"):
            if "phase_ref" in event and "head" in event and "tree" in event:
                bound.setdefault(event["phase_ref"], set()).add((event["head"], event["tree"]))

    def overlaps(version, versions):
        return any(version[0] == head or version[1] == tree for head, tree in versions)

    def cutoff(version, fallback):
        # A re-commit of the same tree is not new work. For a versioned
        # failure, unrelated earlier checks cannot shorten its work window.
        return min((at for (head, tree), at in first_evidence.items()
                    if version is None or version[0] == head or version[1] == tree), default=fallback)

    def candidate():
        # While CI and review disagree, an old counterpart arriving late cannot
        # make an earlier artifact current. Both signals must agree for delivery.
        waiting = (checked, reviewed and reviewed[0])
        return next((v for v in reversed(first_evidence) if v in waiting), withdrawn)

    def fail(event, version):
        nonlocal failed, checked, reviewed, withdrawn
        require(completed is None, "failed-after-completion")
        # Clearing the approvals must not hide other jobs for this output.
        if timeline is not None:
            active = candidate()
            # A failure is not evidence that another output superseded this one.
            # Only new approvals or a repair can replace the disputed outputs.
            if active:
                disputed.clear()
                disputed.add(active)
            if version and not overlaps(version, disputed):
                disputed.add(version)
        if failed is None:
            failed = event["at"]
            phases.append((phase_start, min(failed, cutoff(version, failed))))
        checked = reviewed = withdrawn = None
        if event["kind"] == "failed":
            claims.pop(item["id"], None)

    last = plan["fixed_ms"]
    for event in run["events"]:
        kind, when, ref = event["kind"], stamp(event["at"]), event["ref"]
        require(text(ref), "missing-reference")
        if ref in seen:
            require(seen[ref] == (item["id"], event), "conflicting-reference")
            continue  # Retransmission of the same observation.
        seen[ref] = item["id"], event
        require(last <= when <= end and when > plan["fixed_ms"], "invalid-clock")
        require(all(event.get(k, run[k]) == run[k] for k in ("request", "target")), "changed-trial")
        last = when
        if received is not None and kind != "intervention":
            raise ValueError("changed-after-receipt")
        version = None
        if kind in ("checked", "reviewed", "completed", "received") or (
                kind in ("failed", "rejected", "revoked") and ("head" in event or "tree" in event)):
            version = event["head"], event["tree"]
            require(all(isinstance(v, str) and re.fullmatch("[0-9a-f]{40}", v) for v in version),
                    "invalid-version")
        reused = version is not None and overlaps(version, retired)
        if kind in ("completed", "received"):
            require(event.get("phase_ref", None if reused else phase) == phase, "wrong-phase")
        if kind in ("failed", "rejected", "checked", "reviewed", "revoked"):
            source = event.get("phase_ref", phase)
            require(source == phase or source in previous, "unknown-phase")
            # Even an unmatched withdrawal identifies the output of an attempt.
            if version is not None:
                observed.add(version)
            result = kind in ("checked", "reviewed")
            legacy = "phase_ref" not in event and reused
            if result:
                # Each approval must identify its own attempt. A tagged CI result
                # cannot bind an untagged review of the same output, or vice versa.
                if source != phase or legacy:
                    continue
            elif version is not None:
                active = candidate()
                if kind == "revoked":
                    if not reviewed or not overlaps(version, [reviewed[0]]):
                        continue  # Revoke only a matching review.
                elif (source != phase or legacy or overlaps(version, first_evidence)) and (
                        not active or not overlaps(version, [active])):
                    # A later check may identify this objection as relevant again.
                    # A previous attempt can still object to the same commit or tree.
                    if not active and overlaps(version, disputed):
                        timeline.add(ref)
                    delayed.setdefault(version, []).append(event)
                    continue
        if timeline is not None:
            timeline.add(ref)
        if kind == "intervention":
            interventions += 1
        elif kind in ("decision", "reserved"):
            continue  # Planned decision or booking. Neither proves work started.
        elif kind == "started":
            require(start is None, "duplicate-start")
            start = phase_start = when
            phase = ref
        elif start is None:
            raise ValueError("not-started")
        elif kind in ("failed", "rejected"):
            # A current negative result identifies the output for timing too.
            # Preserve the scorer's own repair clock and pending objections.
            if timeline is not None and version:
                for prior, objections in delayed.items():
                    if overlaps(version, [prior]):
                        timeline.update(e["ref"] for e in objections)
            fail(event, version)
        elif kind == "repair_started":
            require(failed is not None, "missing-failure")
            repairs.append(when - failed)
            retired.update(bound.get(phase, ()))
            previous.add(phase)
            phase, phase_start = ref, when
            delayed.clear()
            disputed.clear()
            withdrawn = None
            retired.update(observed)
            observed.clear()
            checked = reviewed = None  # A late result cannot validate a repair that has yet to start.
            first_evidence.clear()
            failed = None
        elif kind == "revoked":
            # Withdrawal removes approval, not the identity of the output.
            # A remaining check takes precedence over the withdrawn review.
            withdrawn = candidate()
            reviewed = None
        elif kind in ("checked", "reviewed", "completed", "received"):
            require(completed is None or completed[0] == version, "recheck")
            if kind in ("completed", "received"):
                require(not overlaps(version, delayed), "unresolved-objection")
            if kind in ("checked", "reviewed"):
                # CI and review can finish in either order. Repeating either one
                # cannot extend the time available to produce this same result.
                first_evidence.setdefault(version, when)
            if kind == "checked":
                checked = version
                # A new check replaces a provisional result. Once delivered, a later
                # broken receipt or a changed head cannot erase the original claim.
                if completed is None:
                    claims[item["id"]] = version
            elif kind == "reviewed":
                require(event["independent"] is True, "self-review")
                reviewed = version, stamp(event["expires"])
            elif kind == "completed":
                require(completed is None, "duplicate-completion")
                require(checked == version and reviewed and reviewed[0] == version
                        and when < reviewed[1] and failed is None, "premature-completion")
                phases.append((phase_start, cutoff(version, when)))
                completed = version, when
            else:
                require(completed and received is None and completed[0] == version
                        and event["recipient"] == item["recipient"], "wrong-receipt")
                require(checked == version and reviewed and reviewed[0] == version
                        and when < reviewed[1] and failed is None, "recheck")
                received = when
        else:
            raise ValueError("unknown-event")
        if kind in ("checked", "reviewed", "revoked") and delayed:
            active = candidate()
            for prior, objections in list(delayed.items()):
                if active and overlaps(active, [prior]):
                    if timeline is not None:
                        # Time every distinct job and verdict. Only the first
                        # objection sets the scorer's original repair clock.
                        timeline.update(e["ref"] for e in objections)
                    fail(objections[0], active)
                    del delayed[prior]
    state = ("unobserved" if run["complete"] is not True else "not-started" if start is None
             else "repair" if failed is not None else "check" if not checked
             else "review" if not reviewed or reviewed[0] != checked or not received and reviewed[1] <= end
             else "deliver" if not completed else "receive" if not received
             else "assisted" if interventions else "autonomous")
    report = dict(state=state, started_ms=start, interventions=interventions, repair_ms=repairs,
                  pending_repair_ms=end - failed if failed is not None else None,
                  received_ms=received, receipt_ms=received - completed[1] if received else None,
                  pending_receipt_ms=end - completed[1] if completed and not received else None)
    return report, (completed[1], phases) if completed else None


def collisions(claims):
    """Different commits can carry identical content. Neither first nor last wins."""
    owners = {}
    for key, version in claims.items():
        for identity in zip(("head", "tree"), version):
            owners.setdefault(identity, set()).add(key)
    return {key for keys in owners.values() if len(keys) > 1 for key in keys}


def judge(plan, runs, end, timelines=None):
    """Judge every change by its own events and the identity of its result, before any activity.

    Only a valid receipt has a time in received_ms. None means not received, a missing one that it is unknown.
    The recorder decides with the same judgment which work could start.
    """
    results, seen, completions, claims = {}, {}, {}, {}
    for item in plan["changes"]:
        key = item["id"]
        try:
            timeline = set()
            results[key], completed = trace(plan, item, runs[key], end, seen, claims,
                                            timeline if timelines is not None else None)
            if results[key]["state"] == "unobserved":
                del results[key]["received_ms"]  # A missing receipt may only be an incomplete record.
            if timelines is not None:
                # A later check can make a deferred objection relevant. Use
                # its original position, before any subsequent revocation.
                timelines[key] = [e for ref, (owner, e) in seen.items() if owner == key and ref in timeline]
            if completed is not None:
                completions[key] = completed
        except (KeyError, TypeError):
            results[key] = dict(state="unobserved")
        except ValueError as exc:
            results[key] = dict(state=str(exc))
    for key in collisions(claims):
        results[key].pop("received_ms", None)
    return results, completions, claims


def reconcile_activity(results, completions, claims, windows):
    """Match actual execution to each change, then disqualify every colliding claim."""
    for key, (stop, phases) in completions.items():
        row = results[key]
        running = [(w["begin"], w["end"]) for w in windows if key in w["running"]]

        def active(start, end):
            return sum(max(0, min(end, right) - max(start, left)) for left, right in running)

        row["active_ms"] = active(row["started_ms"], stop)
        observed = row["phase_active_ms"] = [active(*phase) for phase in phases]
        if row["state"] in ("autonomous", "assisted") and not all(observed):
            row["state"] = "no-observed-work" if not observed[0] else "no-observed-repair"
    for key in collisions(claims):
        if results[key]["state"] in ("autonomous", "assisted"):
            results[key]["state"] = "duplicate-result"


def measure(plan, observations, *, timelines=None, corrected=None):
    """Timelines and corrected receive the events and windows behind the score, for further reports."""
    begin, end = stamp(plan["fixed_ms"]), stamp(observations["through_ms"])
    changes = plan["changes"]
    require(begin < end and plan["mode"] in ("trial", "live") and text(plan["config"])
            and isinstance(changes, list) and len(changes) == 3, "expected three planned changes")
    keys = [item["id"] for item in changes]
    identifiers(keys, "changes")
    identifiers([item["request"] for item in changes], "distinct requests")
    require(all(text(item[k]) for item in changes for k in ("request", "target", "recipient")),
            "missing planned identity")
    after = prerequisites(changes)
    if any(after.values()) and observations.get("receipts") != "judged":
        raise Unjudged("convert the source records again: the plan declares prerequisites, "
                       "and these observations come from an older recorder")
    runs = observations["changes"]
    require(runs.keys() <= set(keys), "unplanned change")
    results, completions, claims = judge(plan, runs, end, timelines)
    capacity(observations["windows"], begin, end)  # The record itself has to be valid.
    reconcile_activity(results, completions, claims, observations["windows"])
    rows = opportunities(observations["windows"], after, results, lifespans(results, completions, runs))
    if corrected is not None:
        corrected.extend(rows)
    windows = capacity(rows, begin, end)
    reconcile_order(results, after, runs)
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
                capacity=windows, handoff_resume_ms=resume,
                **parallel_use(rows, results, windows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("observations", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(measure(read(args.plan), read(args.observations)), sort_keys=True))
    except Unjudged as exc:
        parser.error(str(exc))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, RecursionError):
        parser.error("incomplete or invalid trial records")


if __name__ == "__main__":
    main()
