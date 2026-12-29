"""Score recorded cache plans on cold-start calls from independent inputs."""
import json
from statistics import mean

from redesign35_plan import LIMITS, USERS, choose, cost, plan, successes, validate

METHODS = ("previous", "median", "repair", "redesign", "reserve")


def outcome(key, best, times, limit):
    if key is None:
        return "skip" if best is None else "miss"
    if successes(times[key], limit) < 54:
        return "violation"
    return "minimum" if cost(key) == cost(best) else "excess"


def evaluate(forecast, times, workloads, methods=METHODS, baseline="previous"):
    summary = {"feasible": 0, "goals": len(workloads)*len(LIMITS)}
    history = {}
    for method in methods:
        row = dict(minimum=0, excess=0, violation=0, skip=0, miss=0, changed=0)
        capacities = []
        for user in workloads:
            service = times[user]
            for limit in LIMITS:
                case = f"{user}/{limit}"
                proposals = forecast[case]["choices"]
                best = choose(service, limit, 90)
                result = history.setdefault(case, {"best":best, "hits":{}})
                key = proposals[method]
                row["changed"] += key != proposals[baseline]
                row[outcome(key, best, service, limit)] += 1
                if key is not None:
                    capacities.append(cost(key))
                    result["hits"][key] = successes(service[key], limit)
        row["achieved"] = row["minimum"] + row["excess"]
        row["proposed"] = len(capacities)
        row["average_KiB"] = round(mean(capacities), 2) if capacities else None
        summary[method] = row
    summary["feasible"] = sum(x["best"] is not None for x in history.values())
    return summary, history


def score(folder):
    def load(name):
        return json.loads((folder / (name+".json")).read_text())
    pilot = load("pilot")
    forecast = load("forecast")
    final = load("final")
    if plan(pilot) != forecast:
        raise ValueError("forecast changed")
    if any(pilot[k] != final[k] for k in ("python", "zlib")):
        raise ValueError("different environment")
    times = final["times_us"]
    for workload in USERS:
        validate(times[workload], 60)
    summary, cases = evaluate(forecast, times, USERS)
    groups = {key:evaluate(forecast, times, [key])[0] for key in USERS}
    groups["unchanged_mix"] = evaluate(forecast, times, USERS[:-1])[0]
    cpu = {key: round(sum(map(sum, records.values()))/1e6, 4)
           for key, records in pilot["times_us"].items()}
    return dict(summary=summary, groups=groups, cases=cases, pilot_cpu_seconds=cpu)
