"""Forecast and compare first-review backlog and merges for one fixed PR cohort."""
import argparse
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import json
from math import isfinite
from pathlib import Path

from measure import PHASES, phase_times, timestamp

MODEL = "first-review/v1"
CONTEXT = ("target", "revision", "environment")
METRICS = {
    "review_pending": ("F-032/AT-41", "design", "Check arrivals and eligible slots against a queue trace."),
    "merged": ("F-034/AT-43", "derive", "Pair trials with and without CI and merge clearance."),
}


def number(value, *, positive=False):
    if type(value) not in (int, float) or not isfinite(value) or value < 0 or (positive and not value):
        raise ValueError("expected a finite nonnegative number (positive for service time)")
    return value


def family(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("expected a family name")
    return value.strip().casefold()


def bounds(record):
    begin, end = map(timestamp, record["window"])
    if begin >= end:
        raise ValueError("window must be nonempty")
    return begin, end


def predict(terms, fixed_at, *, replay=False):
    begin, end = bounds(terms)
    horizon = end - begin
    fixed = timestamp(fixed_at)
    if not replay and fixed >= begin:
        raise ValueError("use replay for a period that has already started")
    if not all(isinstance(terms[k], str) and terms[k].strip() for k in CONTEXT):
        raise ValueError("target, revision and environment must be fixed")
    rejection = number(terms["rejection_rate"])
    if rejection > 1:
        raise ValueError("rejection rate must be between 0 and 1")
    service = number(terms["review_seconds"], positive=True)
    work = terms["work"]
    if not isinstance(work, list):
        raise ValueError("work must be an array of PRs")
    if any(type(value) is not bool for value in terms.get("effects", {}).values()):
        raise ValueError("expected side effects must be booleans")
    slots = []
    families = set()
    for name, count in terms["review_slots"].items():
        key = family(name)
        if key in families or type(count) is not int or count < 0:
            raise ValueError("expected one nonnegative slot count per review family")
        families.add(key)
        slots.extend((0, key, i) for i in range(min(count, len(work))))
    pending, candidates = 0, 0
    # Stable input order breaks ties between arrivals; slot ties use family then index.
    for pr in sorted(work, key=lambda pr: number(pr["arrival"])):
        arrival = pr["arrival"]
        if arrival >= horizon or not isinstance(pr["authors"], list) or not pr["authors"]:
            raise ValueError("each PR needs authors and an arrival within the window")
        authors = {family(name) for name in pr["authors"]}
        clearance = pr["merge_ready"]
        if clearance is not None:
            number(clearance)
        available = min((slot for slot in slots if slot[1] not in authors), default=None,
                        key=lambda slot: (max(arrival, slot[0]), *slot[1:]))
        if available is None:
            pending += 1
            continue
        finish = max(arrival, available[0]) + service
        slots[slots.index(available)] = (finish, *available[1:])
        pending += finish >= horizon
        candidates += finish < horizon and clearance is not None and clearance < horizon
    values = {"review_pending": Decimal(pending), "merged": candidates * (1 - Decimal(str(rejection)))}
    forecast = {}
    for key, value in values.items():
        tolerance = Decimal(str(number(terms["tolerance"][key])))
        forecast[key] = dict(value=float(value), low=float(max(0, value - tolerance)),
                             high=float(min(len(work), value + tolerance)))
    return dict(model=MODEL, kind="replay" if replay else "prospective", fixed_at=fixed_at,
                terms=deepcopy(terms), forecast=forecast)


def observed_times(observed, begin, end):
    """Keep round evidence separate from the union of observed wall time."""
    if "rounds" not in observed:
        return phase_times(observed.get("phases", {}), begin, end)
    rounds = observed["rounds"]
    if "phases" in observed or not isinstance(rounds, list) or not rounds:
        raise ValueError("supply either phases or a nonempty list of rounds")
    seen = set()
    rows = []
    combined = {name: [] for name in PHASES}
    missing = set()
    for item in rounds:
        pr, attempt, head = item["pr"], item["attempt"], item["head"]
        if (any(type(n) is not int or n < 1 for n in (pr, attempt))
                or not isinstance(head, str) or not head.strip() or (pr, attempt) in seen):
            raise ValueError("expected a unique PR and attempt with a revision")
        seen.add((pr, attempt))
        phases = item["phases"]
        if not isinstance(phases, dict) or any(
                spans is not None and (not isinstance(spans, list) or any(
                    not isinstance(pair, list) or len(pair) != 2 for pair in spans))
                for spans in phases.values()):
            raise ValueError("expected phase intervals or null")
        report = phase_times(phases, begin, end)
        rows.append(dict(pr=pr, attempt=attempt, head=head, **report))
        missing.update(report["missing"])
        for name, spans in phases.items():
            combined[name].extend(spans or [])
    total = phase_times(combined, begin, end)
    total["missing"] = [name for name in PHASES if name in missing]
    for name in missing:
        total["by_phase_seconds"][name] = None
    total["rounds"] = rows
    return total


def feedback(frozen, observed):
    if frozen["model"] != MODEL:
        raise ValueError("unsupported forecast model")
    terms = frozen["terms"]
    begin, end = bounds(terms)
    if timestamp(observed["as_of"]) < end:
        raise ValueError("observation period is still open")
    missing = [k for k in (*CONTEXT, "window") if observed.get(k) is None]
    differences = [k for k in CONTEXT if k not in missing and observed[k] != terms[k]]
    if "window" not in missing and bounds(observed) != (begin, end):
        differences.append("window")
    comparable = not (differences or missing)
    rows, followups = {}, []
    if not comparable:
        followups.append(dict(step="observe", state="pending", check="confirm forecast and observation scope",
                              target="F-032/AT-41"))
    for metric, (target, step, check) in METRICS.items():
        expected = frozen["forecast"][metric]
        actual = observed["metrics"].get(metric)
        if actual is not None and (type(actual) is not int or not 0 <= actual <= len(terms["work"])):
            raise ValueError("expected a count within the cohort or null")
        delta = actual - expected["value"] if comparable and actual is not None else None
        status = "environment_difference" if differences and actual is not None else "missing"
        if delta is not None:
            status = "within" if expected["low"] <= actual <= expected["high"] else "miss"
        rows[metric] = dict(status=status, actual=actual, error=delta, expected=expected.copy())
        if status == "miss":
            followups.append(dict(step=step, state="pending", target=target, metric=metric, check=check))
        elif comparable and status == "missing":
            followups.append(dict(step="observe", state="pending", target=target, metric=metric,
                                  check="obtain the missing measurement"))
    # Merged PRs cannot still be waiting for their first review.
    pending, merged = rows["review_pending"]["actual"], rows["merged"]["actual"]
    if pending is not None and merged is not None and pending + merged > len(terms["work"]):
        raise ValueError("review_pending and merged exceed the cohort")
    effects = {}
    expected = terms.get("effects", {})
    measured = observed.get("effects", {})
    for key in sorted(expected.keys() | measured.keys()):
        actual = measured.get(key)
        if actual is not None and type(actual) is not bool:
            raise ValueError("expected a boolean side-effect observation or null")
        if actual is None:
            effects[key] = "missing"
            if comparable:
                followups.append(dict(step="observe", state="pending", target="F-034/AT-43", effect=key,
                                      check="obtain the missing side-effect observation"))
        elif not actual and expected.get(key, False):
            effects[key] = "absent"
            if comparable:
                followups.append(dict(step="design", state="pending", target="F-034/AT-43", effect=key,
                                      check="check why the predicted effect did not occur"))
        elif actual and not expected.get(key, False):
            effects[key] = "unexpected"
            followups.append(dict(step="spec", state="pending", target="F-034/AT-43", effect=key,
                                  check="define whether the side effect is acceptable"))
        else:
            effects[key] = "observed" if actual else "absent"
    return dict(step="feedback", model=frozen["model"], kind=frozen["kind"], fixed_at=frozen["fixed_at"],
                scope={k: deepcopy(terms[k]) for k in (*CONTEXT, "window")},
                missing_context=missing, differences=differences, metrics=rows, effects=effects,
                followups=followups, phases=observed_times(observed, begin, end)
                if "window" not in missing and "window" not in differences else None)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    freeze = commands.add_parser("predict")
    freeze.add_argument("terms", type=Path)
    freeze.add_argument("output", type=Path)
    freeze.add_argument("--replay", action="store_true")
    compare = commands.add_parser("feedback")
    compare.add_argument("forecast", type=Path)
    compare.add_argument("observation", type=Path)
    args = parser.parse_args()

    def read(path):
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("expected a JSON object")
        return data

    try:
        if args.command == "predict":
            result = predict(read(args.terms), datetime.now(timezone.utc).isoformat(), replay=args.replay)
            document = json.dumps(result, ensure_ascii=False, allow_nan=False, indent=2)
            with args.output.open("x", encoding="utf-8") as output:
                output.write(document + "\n")
        else:
            print(json.dumps(feedback(read(args.forecast), read(args.observation)),
                             ensure_ascii=False, allow_nan=False, indent=2))
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError, OSError) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
