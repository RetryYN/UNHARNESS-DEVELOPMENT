"""Synthetic change windows. No production clocks or project identifiers."""
import json
from hashlib import sha256
from itertools import product
from statistics import median

MIN_RUNS = 3
BAND = 5


def load(name):
    if name == "forecast.json":
        return freeze()
    if name not in {"design.json", "before.json", "after.json", "steps.json"}:
        raise ValueError("unknown synthetic input")
    design = {}
    rows, steps = ({"before": {}, "after": {}} for _ in range(2))
    for k, key in enumerate(("branch", "db", "plan", "retire", "privacy")):
        case = design[key] = {"cut": 1000}
        for side, offset in (("before", 0), ("after", 10)):
            runs = []
            rows[side][key], steps[side][key] = [], []
            for i in range(7):
                t = (i + offset) * 100
                rid = k * 100 + offset + i
                runs.append([rid, t, f"sample-{rid}"])
                cost = 1 + (i % 3) + (k if offset else 0)
                jobs = {"L": [t, t+2, t+43, {"test": 20, "plan": 2}],
                        "W": [t, t+1, t+60+cost, {"test": 40}],
                        "NL": [t, t+1, t+3, {}], "NW": [t, t+1, t+3, {}],
                        "A": [t+61+cost, t+62+cost, t+65+cost, {}]}
                rows[side][key].append([rid, "ok", jobs])
                steps[side][key].append([rid, 20, 40, 1])
            case[side] = {"blob": f"{side}-{key}", "runs": runs}
    return {"design.json": design, "steps.json": steps,
            "before.json": rows["before"], "after.json": rows["after"]}[name]


def validate_design(design):
    seen = set()
    for case in design.values():
        for side in ("before", "after"):
            for rid, t, _ in case[side]["runs"]:
                if rid in seen or (t < case["cut"]) != (side == "before"):
                    raise ValueError("duplicate run or incorrect side of cutoff")
                seen.add(rid)
        if case["before"]["blob"] == case["after"]["blob"]:
            raise ValueError("identical workflow versions")


def panel(case, rows, side):
    if [r[0] for r in rows] != [r[0] for r in case[side]["runs"]]:
        raise ValueError("measurement IDs differ from selection")
    result = []
    for _, status, *payload in rows:
        if status != "ok":
            if payload or status not in ("empty", "bad_time", "not_green", "nonfull",
                                         "unknown_lane", "overlap"):
                raise ValueError("unknown row")
            continue
        stages, = payload
        if "A" not in stages:
            raise ValueError("missing final job")
        for row in stages.values():
            c, s, e = row[:3]
            if not c <= s <= e or (side == "before" and e >= case["cut"]):
                raise ValueError("invalid timing or incomplete at cutoff")
        result.append(stages)
    return result


def metrics(jobs):
    return (max(x[2] for x in jobs.values()) - min(x[0] for x in jobs.values()),
            sum(x[2] - x[1] for x in jobs.values()))


def center(samples):
    return [round(median(col), 4) for col in zip(*samples, strict=True)]


def windows(jobs, count, *, stress=False):
    """Ordered bootstrap of independent worker/queue variation, fixed first row for other jobs."""
    parts = []
    for row in jobs:
        start = min(x[0] for x in row.values())
        c, s, e, steps = row["W"]
        test = steps["test"]
        work = e - s - test + test * (1 / count + (.05 if stress else 0))
        other = max(row[k][2] for k in ("L", "NL", "NW"))
        parts.append((s - start, work, other - start,
                      row["A"][2] - max(other, e), metrics(row)[1] - (e-s), test))

    def trial(combo):
        _, _, other, final, rest, _ = combo[0]
        # Optional stress: one 20% heavier leg, offset on the other legs.
        legs = [(q, work + (t / count * (.2 if i == 0 else -.2 / (count - 1)) if stress else 0))
                for i, (q, work, _, _, _, t) in enumerate(combo)]
        return (max(other, max(q + w for q, w in legs)) + final, rest + sum(w for _, w in legs))

    return center(trial(c) for c in product(parts, repeat=count))


def change(key, j, option="adopted"):
    """Change only the modeled work or dependencies on the original set of clocks."""
    wall, cpu = metrics(j)
    def duration(k):
        return j[k][2] - j[k][1]

    def step(k, name):
        return j[k][3].get(name, 0)

    # Small new checks have no pre-existing duration. Constants are hypotheses in seconds.
    single = {"lint": 3, "db": 2, "branch": 1, "history": 1}
    if key in single:
        return wall + single[key], cpu + single[key]
    if key == "windows":
        w = duration("A")  # proxy for the new Windows worker
        return wall + 6, cpu + w + 3
    if key == "cache":
        # Full path only. Cache saves half the previous dependency install, adds lookup/classify.
        delta = {k: 2 - step(k, "install") / 2 for k in ("L", "W")}
    elif key == "seal":
        prep = {k: sum(step(k, m) for m in ("checkout", "setup", "install")) - step(k, "bun")
                for k in ("L", "W")}
        # Build and upload run outside the current critical path. The test payload is held fixed.
        return (wall + 10 - step("W", "bun"),
                cpu + sum(prep.values()) + 2*10 + 10 - step("W", "bun") - step("L", "bun"))
    elif key in ("plan", "privacy", "retire"):
        delta = {"L": -step("L", "plan") if key == "retire" else 1}
    elif key == "evidence":
        delta = {k: 3 for k in j if k == "L" or k.startswith("W")}
        delta["A"] = 4
    elif key == "split":
        prep = sum(step("L", k) for k in ("checkout", "setup", "install")) + 2
        classify = prep + step("L", "class") + step("L", "upload") + 1
        queue = j["L"][1] - j["L"][0]
        # L is shortened by moving static checks. Windows, NL and NW stay independent.
        moved = sum(step("L", k) for k in ("type", "lint", "audit", "guard", "privacy"))
        old_tail = max(x[2] for k, x in j.items() if k != "A")
        new_tail = max(x[2] - (moved + step("L", "class") if k == "L" else 0)
                       for k, x in j.items() if k != "A")
        return (wall + max(0, new_tail - old_tail + classify + queue),
                cpu + classify - step("L", "class") + 2 * prep)
    elif key in ("gates", "sequence"):
        longest = max(x[2] for k, x in j.items() if k != "A")
        if key == "gates":
            delay = max(j["P"][2], j["S"][2]) - j["C"][2]
            impacted = set(j) - {"P", "S", "C", "A"}
            if option == "only_windows":
                impacted = {k for k in impacted if k == "NW" or k.startswith("W")}
        else:
            delay = j["L"][2] - max(j["P"][2], j["S"][2])
            if option == "start_halfway":
                delay /= 2
            impacted = {k for k in j if k == "NW" or k.startswith("W")}
        finish = max(x[2] + (max(0, delay) if k in impacted else 0)
                     for k, x in j.items() if k != "A")
        return wall + finish - longest, cpu
    elif key == "marker":
        # One unit marker per P, S, L and three W jobs, plus two seconds at aggregation.
        return wall + 3*3 + 2, cpu + 6*3 + 2
    else:
        raise ValueError(key)
    tail = max(x[2] for k, x in j.items() if k != "A")
    updated = max(x[2] + delta.get(k, 0) for k, x in j.items() if k != "A")
    return wall + updated - tail + delta.get("A", 0), cpu + sum(delta.values())


def predict(key, jobs):
    if len(jobs) < MIN_RUNS:
        return {"n": len(jobs)}
    result = {"n": len(jobs), "baseline": center(metrics(j) for j in jobs)}
    if key == "shard":
        for n, name in [(2, "two"), (3, "adopted"), (4, "four")]:
            result[name] = windows(jobs, n)
        result["stress_three"] = windows(jobs, 3, stress=True)
    else:
        options = {"gates": ["only_windows"], "sequence": ["start_halfway"]}
        for option in ["adopted", *options.get(key, [])]:
            result[option] = center(change(key, j, option) for j in jobs)
    return result


def freeze():
    design, before = load("design.json"), load("before.json")
    validate_design(design)
    if before.keys() != design.keys():
        raise ValueError("incomplete history")
    hashes = {"inputs": sha256(json.dumps([design, before], sort_keys=True).encode()).hexdigest()}
    return {"sha256": hashes, "predictions": {
        k: predict(k, panel(d, before[k], "before")) for k, d in design.items()}}
