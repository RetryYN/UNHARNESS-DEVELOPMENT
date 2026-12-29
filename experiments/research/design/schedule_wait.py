"""Offline job timing replay with deterministic events."""
from collections import Counter, defaultdict
from math import ceil
from statistics import mean, median
from typing import NamedTuple

AGGREGATE = "pipeline"
DONE = ("success", "failure")


class Job(NamedTuple):
    run: int
    attempt: int
    name: str
    created: int
    wait: int
    completed: int
    status: str


def synthetic_jobs(start, day):
    jobs = []
    for i, wait in enumerate((1, 9, 3, 17, 35, 2)):
        run = start + i
        created = day * 86400 + 100 + i * 9
        end = created + wait + 7
        label = "pipeline-windows" if i % 2 else "pipeline-linux"
        jobs.extend([Job(run, 1, label, created, wait, end, "failure"),
                     Job(run, 1, AGGREGATE, end, 1, end + 2, "failure"),
                     Job(run, 2, label, end + 10, 3, end + 17, "success"),
                     Job(run, 2, AGGREGATE, end + 17, 1, end + 20,
                         "failure" if i % 3 == 1 else "success")])
    return jobs


def read_sample():
    groups = {"first_batch": 4, "first_other": 5, "reference": 31, "evaluation": 40,
              "additional": 42, "other": 43, "reruns": 44}
    return {name: synthetic_jobs(10 * i, day) for i, (name, day) in enumerate(groups.items(), 1)}


def scores(pairs):
    errors = sorted(abs(p - t) for p, t in pairs)
    return {"n": len(errors), "mae_s": round(mean(errors), 3) if errors else None,
            "p95_s": errors[ceil(len(errors) * .95)-1] if errors else None,
            "tp": sum(p > 30 and t > 30 for p, t in pairs),
            "missed": sum(p <= 30 < t for p, t in pairs),
            "false_positive": sum(t <= 30 < p for p, t in pairs)}


def recent_estimates(jobs, *, sustained=False, by_creation=False):
    """No labels from a running job, even if its start timestamp is already known."""
    ordered = sorted(jobs, key=lambda j: (j.completed, j.run, j.name))
    result, start, pos = {}, 0, 0
    for job in sorted(jobs, key=lambda j: j.created):
        while pos < len(ordered) and ordered[pos].completed < job.created:
            pos += 1
        while start < pos and ordered[start].completed < job.created - 600:
            start += 1
        if by_creation:
            last = sorted(ordered[start:pos], key=lambda j: (j.created, j.run, j.name))[-3:]
        else:
            last = ordered[max(pos-3, start):pos]
        enough = len(last) == 3
        if sustained and any(j.wait <= 30 for j in last):
            enough = False
        result[job] = median(j.wait for j in last) if enough else 3
    return result


def retry(jobs, *, baseline=None):
    """Count only the next attempt. A missing rerun is not a failed rerun."""
    runs = defaultdict(dict)
    for j in jobs:
        if (j.attempt, j.name) in runs[j.run]:
            raise ValueError("duplicate job")
        runs[j.run][j.attempt, j.name] = j.status
    result = dict(initial_failures=0, reruns=0, scored=0, target_recovered=0,
                  aggregate_recovered=0, both=0, rule_hits=0, false_recovery=0, missed_recovery=0,
                  baseline_hits=0 if baseline is not None else None)
    for statuses in runs.values():
        if statuses.get((1, AGGREGATE)) != "failure":
            continue
        result["initial_failures"] += 1
        failed = [name for (attempt, name), status in statuses.items()
                  if attempt == 1 and status == "failure" and name != AGGREGATE]
        rule = len(failed) == 1 and failed[0].startswith("pipeline-windows")
        if not any(attempt == 2 for attempt, _ in statuses):
            continue
        result["reruns"] += 1
        if statuses.get((2, AGGREGATE)) not in DONE:
            continue
        aggregate = statuses[2, AGGREGATE] == "success"
        targets = bool(failed) and all(statuses.get((2, name)) == "success" for name in failed)
        result["scored"] += 1
        result["target_recovered"] += targets
        result["aggregate_recovered"] += aggregate
        result["both"] += targets and aggregate
        result["rule_hits"] += rule == aggregate
        result["false_recovery"] += rule and not aggregate
        result["missed_recovery"] += not rule and aggregate
        if baseline is not None:
            result["baseline_hits"] += baseline == aggregate
    return result


def transfer(jobs, *, sustained=False, later_month=True):
    # One UTC month per sample. No cross-workflow features.
    estimates = {"three": {j: 3 for j in jobs}, "recent": recent_estimates(jobs)}
    estimates["by_creation"] = recent_estimates(jobs, by_creation=True)
    if sustained:
        estimates["sustained"] = recent_estimates(jobs, sustained=True)
    groups = defaultdict(list)
    for j in jobs:
        day = j.created // 86400 + 1
        groups["all"].append(j)
        groups[str(day)].append(j)
        if later_month and day != 18:
            groups["without_18"].append(j)
    return {day: {method: scores([(values[j], j.wait) for j in subset])
                  for method, values in estimates.items()} for day, subset in groups.items()}


def report(include_cancelled=False):
    groups = read_sample()
    reruns = groups.pop("reruns")
    first = {k: [j for j in v if j.attempt == 1] for k, v in groups.items()}
    statuses = (*DONE, "cancelled") if include_cancelled else DONE
    usable = {k: [j for j in v if j.status in statuses and j.wait is not None
                  and j.wait >= 0 and j.completed is not None and j.created+j.wait <= j.completed]
              for k, v in first.items()}
    prior_month = {}
    for key in ("first_batch", "first_other"):
        jobs = usable.pop(key)
        prior_month[key] = {"jobs": len(jobs), "statuses": Counter(j.status for j in first[key]),
                         "transfer": transfer(jobs, later_month=False)}
    prior_month["first_batch"]["retry"] = retry(groups["first_batch"], baseline=True)
    other = usable.pop("other")
    history = usable["reference"]
    if max(j.completed for j in history) >= min(j.created for j in usable["evaluation"] + usable["additional"]):
        raise ValueError("reference overlaps evaluation")
    typical = median(j.wait for j in history)
    samples = defaultdict(list)
    for job in history:
        samples[job.name].append(job.wait)
    by_name = {name: median(v) for name, v in samples.items() if len(v) >= 3}
    reference = retry(groups["reference"])
    majority = reference["aggregate_recovered"] * 2 > reference["scored"] if reference["scored"] >= 3 else None
    results = {}
    for key, jobs in usable.items():
        results[key] = {"first_attempt_statuses": Counter(j.status for j in first[key]),
                        "jobs": len(jobs), "runs_with_jobs": len({j.run for j in first[key]}),
                        "median_s": median(j.wait for j in jobs),
                        "retry": retry(groups[key], baseline=majority if key != "reference" else None)}
        if key == "reference":
            continue
        estimates = {"zero": lambda j: 0, "pooled": lambda j: typical,
                     "by_name": lambda j: by_name.get(j.name, typical)}
        if key == "additional":
            results[key]["transfer"] = transfer(jobs)
        results[key]["wait"] = {name: scores([(fn(j), j.wait) for j in jobs])
                                for name, fn in estimates.items()}
    results["other"] = {"jobs": len(other), "statuses": Counter(j.status for j in first["other"]),
                        "transfer": transfer(other, sustained=True)}
    results["reruns"] = retry(reruns, baseline=majority)
    off_peak = {j.run for j in reruns if j.attempt == 1 and j.name == AGGREGATE
                and j.created // 86400 + 1 != 18}
    results["reruns_without_18"] = retry([j for j in reruns if j.run in off_peak], baseline=majority)
    return {**results, **prior_month}
