"""Evaluate two independent receivers. Predictions use only the operation and calibration."""
import hashlib
import json
import math
import platform
import random
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, median

import slot_wait_probe
import sqlite_wait_probe
from wait_model import predict, read_cases, verdict

RECEIVERS = {"sqlite": sqlite_wait_probe.observe, "slot": slot_wait_probe.observe}
MODES = ("immediate", "continuous", "sqlite")


def metrics(rows, mode):
    pairs = [(r["estimate"][mode], r["actual"]) for r in rows if not r["held"]]
    result = {"n": len(pairs), "held": len(rows) - len(pairs)}
    for name, field in (("first", "first_ms"), ("total", "end_ms")):
        errors = sorted(abs(a[field] - b[field]) for a, b in pairs)
        result[name + "_mae_ms"] = round(mean(errors), 3) if errors else None
        result[name + "_p95_ms"] = round(errors[math.ceil(len(errors)*.95)-1], 3) if errors else None
    for name, field in (("first", "first_ok"), ("retry_count", "retries"), ("final", "ok")):
        result[name] = sum(a[field] == b[field] for a, b in pairs)
    result["joint"] = sum(all(a[k] == b[k] for k in ("first_ok", "retries", "ok")) for a, b in pairs)
    result["missed_retry"] = sum(a["retries"] == 0 < b["retries"] for a, b in pairs)
    result["extra_retry"] = sum(b["retries"] == 0 < a["retries"] for a, b in pairs)
    return result


def run():
    groups = read_cases()
    started = datetime.now(timezone.utc).isoformat()
    rng = random.Random(12)
    trials, typical, summary = [], {}, {}
    for group, cases in groups.items():
        estimates = {}
        for key, plan in cases.items():
            for target in RECEIVERS:
                item = {m: predict(plan, m) for m in MODES}
                if group != "calibration":
                    mode = "sqlite" if target == "sqlite" else "continuous"
                    item["unknown"] = predict({**plan, "hold_ms": typical[target]}, mode)
                estimates[key, target] = item
        order = [(k, t, n) for k, t in estimates for n in range(1, 6)]
        rng.shuffle(order)
        for key, target, n in order:
            plan = cases[key]
            observed = RECEIVERS[target](plan)
            held = verdict(plan, observed)
            steps = observed["attempts"]
            actual = None if held else {"first_ok": steps[0]["ok"], "first_ms": steps[0]["end_ms"],
                                        "retries": len(steps)-1, "ok": steps[-1]["ok"],
                                        "end_ms": steps[-1]["end_ms"]}
            trials.append({"case": key, "group": group, "target": target, "repeat": n,
                           "estimate": estimates[key, target], "observation": observed,
                           "actual": actual, "held": held})
        if group == "calibration":
            for target in RECEIVERS:
                times = [r["observation"]["release_ms"] for r in trials
                         if r["target"] == target and not r["held"] and cases[r["case"]]["shared"]]
                if not times:
                    raise RuntimeError("no valid calibration")
                typical[target] = round(median(times))

    for target in RECEIVERS:
        summary[target] = {}
        for group in ("evaluation", "boundary", "combined"):
            selected = [r for r in trials if r["target"] == target and r["group"] != "calibration"
                        and group in (r["group"], "combined")]
            summary[target][group] = {m: metrics(selected, m) for m in (*MODES, "unknown")}
    files = ("wait_model.py", "wait_trial.py", "wait_cases.json", "sqlite_wait_probe.py",
             "slot_wait_probe.py", "sqlite_probe.py")
    return {"started_utc": started, "system": platform.system(), "arch": platform.machine(),
            "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
            "sha256": {f: hashlib.sha256(Path(__file__).with_name(f).read_bytes()).hexdigest()
                       for f in files}, "typical_ms": typical, "summary": summary, "trials": trials}


if __name__ == "__main__":
    print(json.dumps(run(), allow_nan=False))
