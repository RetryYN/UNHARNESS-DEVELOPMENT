"""Single-writer hypothesis for synthetic SQLite operations."""
import json
from pathlib import Path

import sys

MODELS = Path(__file__).resolve().parents[2] / "diagnostic_models"
sys.path.insert(0, str(MODELS))
from diagnosis import contrast, diagnose
from sqlite_probe import observe
from write_trial import calibration, compare, environment, forecast


def exclusive(plan):
    """One writer per physical file until release. All requests have a slot."""
    occupied_until, busy = {}, []
    operations = zip(plan["keys"], plan["files"], plan["release"], strict=True)
    for step, (key, file, end) in enumerate(operations, 1):
        if occupied_until.get(file, 0) >= step:
            busy.append(key)
        else:
            occupied_until[file] = end
    return {"writes": len(plan["keys"]) - len(busy), "busy": busy}


def evaluate(plans, baseline, candidate):
    actuals = {name: observe(plan) for name, plan in plans.items()}
    rows = {}
    missed = false_alarm = conflicts = total = 0
    for name, plan in plans.items():
        actual = actuals[name]
        row = compare(plan, baseline[name], actual)
        measured = {"writes": row["first_count"], "busy": actual["busy"]}
        if row["held"]:
            rows[name] = {**row, "input": plan, "measured": {"writes": None, "busy": None},
                          "candidate": candidate[name], "exact": None}
            continue
        expected, found = set(candidate[name]["busy"]), set(actual["busy"])
        missed += len(found - expected)
        false_alarm += len(expected - found)
        conflicts += len(found)
        total += len(plan["keys"])
        rows[name] = {**row, "input": plan, "measured": measured, "candidate": candidate[name],
                      "exact": measured == candidate[name]}
    scored = [r for r in rows.values() if not r["held"]]
    return {"rows": rows, "held": len(rows)-len(scored),
            "baseline_matches": sum(r["matched"] for r in scored),
            "exact_matches": sum(r["exact"] for r in scored),
            "count_matches": sum(r["candidate"]["writes"] == r["first_count"] for r in scored),
            "missed": missed, "busy": conflicts, "false_alarms": false_alarm, "clear": total-conflicts,
            "final_error_trials": sum(any(r["final_errors"].values()) for r in rows.values())}


def report():
    plans = calibration()
    source = Path(__file__)
    sheet = source.with_name("write_evaluation.json")
    evaluation = json.loads(sheet.read_text("utf8"))
    all_plans = {**plans, **evaluation}
    if len(all_plans) != len(plans) + len(evaluation):
        raise ValueError("duplicate trial id")
    # Freeze both sets before starting either receiver.
    baseline = forecast(all_plans)
    candidate = {k: exclusive(v) for k, v in all_plans.items()}
    known = evaluate(plans, baseline["predictions"], candidate)
    held_out = evaluate(evaluation, baseline["predictions"], candidate)
    pairs, diagnoses = [], {}
    for order in ("AB", "BA"):
        conflict = order + "-xx-22"
        for control in (order + "-xx-12", order + "-xy-22"):
            ids = [control, conflict]
            measured = [known["rows"][k]["measured"] for k in ids]
            pairs.append({"ids": ids,
                          "same_model_input": baseline["model_inputs"][control] ==
                                              baseline["model_inputs"][conflict],
                          "baseline": contrast(measured, [baseline["predictions"][k] for k in ids]),
                          "candidate": contrast(measured, [candidate[k] for k in ids])})
        hypotheses = {k: {**candidate[k], "files": p["files"], "release": p["release"]}
                      for k, p in plans.items() if p["keys"] == order}
        for name in hypotheses:
            diagnoses[name] = diagnose(hypotheses, known["rows"][name]["measured"])
    return {**environment(baseline["model"], source, sheet, MODELS / "diagnosis.py"),
            "calibration": known, "evaluation": held_out, "model_inputs": baseline["model_inputs"],
            "contrasts": pairs, "diagnoses": diagnoses}


if __name__ == "__main__":
    print(json.dumps(report()))
