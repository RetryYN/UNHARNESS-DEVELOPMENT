"""Compare a one-tick slot model with disposable SQLite writers."""
import hashlib
import json
import platform
import sqlite3
from collections import Counter
from itertools import product
from pathlib import Path

from sqlite_probe import observe

HERE = Path(__file__).resolve().parent


def calibration():
    return {f"{keys}-{files}-{end}2": {"keys": keys, "files": files, "release": [end, 2]}
            for keys, files, end in product(("AB", "BA"), ("xx", "xy"), (1, 2))}


def forecast(plans, db=None):
    """All writes arrive at once, with one network slot per event and no batching."""
    if db is not None and (type(db) is not int or db < 0):
        raise ValueError("invalid number of slots")
    inputs, predictions = {}, {}
    for name, plan in plans.items():
        count = len(plan["keys"])
        slots = count if db is None else db
        inputs[name] = {"events": [{"t": 0, "kind": "write", "key": k} for k in plan["keys"]],
                        "options": {"seconds": 1, "net": count, "db": slots, "batch": 0}}
        writes = min(count, slots)
        predictions[name] = {"writes": writes, "waiting": count - writes, "refused": 0}
    return {"model_inputs": inputs, "model": "single_tick", "predictions": predictions}


def discrepancies(plan, rows, *, exclude=()):
    expected = {k: f for k, f in zip(plan["keys"], plan["files"]) if k not in exclude}
    counts = Counter(key for keys in rows.values() for key in keys)
    return {"missing": sorted(expected.keys() - counts.keys()),
            "duplicates": sorted(key for key, n in counts.items() if n > 1),
            "unexpected": sorted(counts.keys() - expected.keys()),
            "misplaced": sorted(key for file, keys in rows.items() for key in keys
                                if key in expected and expected[key] != file)}


def compare(plan, prediction, observed):
    count = sum(map(len, observed["before_retry"].values()))
    busy = [k for k in plan["keys"] if observed["first"].get(k) == "SQLITE_BUSY"]
    errors = discrepancies(plan, observed["before_retry"], exclude=busy)
    errors["status_mismatch"] = (
        set(observed["first"]) != set(plan["keys"]) or busy != observed["busy"]
        or any(v not in ("committed", "SQLITE_BUSY") for v in observed["first"].values()))
    held = any(errors.values())
    return {"prediction": prediction, "observed": observed, "first_count": count,
            "first_errors": errors, "held": held,
            "matched": None if held else prediction["writes"] == count,
            "final_errors": discrepancies(plan, observed["final"])}


def environment(model, *extra):
    return {"platform": platform.system(), "architecture": platform.machine(),
            "python": platform.python_version(), "sqlite": sqlite3.sqlite_version,
            "model": model, "sha256": {
                f.name: hashlib.sha256(f.read_bytes()).hexdigest()
                for f in (Path(__file__), HERE / "sqlite_probe.py", *extra)}}


def run():
    plans = calibration()
    baseline = forecast(plans)
    observations = [(key, rep, observe(plan)) for key, plan in plans.items() for rep in range(1, 6)]
    trials = [{"case": key, "repeat": rep,
               **compare(plans[key], baseline["predictions"][key], actual)}
              for key, rep, actual in observations]
    return {**environment(baseline["model"]),
            "inputs": plans, "model_inputs": baseline["model_inputs"], "trials": trials,
            "summary": {"trials": len(trials), "matched": sum(t["matched"] is True for t in trials),
                        "held": sum(t["held"] for t in trials),
                        "busy": sum(len(t["observed"]["busy"]) for t in trials),
                        "retry": sum(len(t["observed"]["retry"]) for t in trials),
                        "final_error_trials": sum(any(t["final_errors"].values()) for t in trials)}}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False))
