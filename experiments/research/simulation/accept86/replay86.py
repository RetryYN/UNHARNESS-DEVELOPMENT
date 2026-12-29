"""Replay network receipts and job events against the independent receivers."""
import json
from pathlib import Path
import sys

SIMULATION = Path(__file__).resolve().parents[1]
PACK = SIMULATION.parents[2] / "modules/design_cycle/packs/unharness.json"
sys.path.insert(0, str(SIMULATION))
from wire74 import observe
from chimera78.receipt import receipts


def _scenario(row):
    fault = row["fault"]
    if fault == "none":
        return {}
    scenario = {key: row[key] for key in ("start", "end", "switch")}
    if fault == "inlet":
        scenario["domains"] = ["inlet"]
    elif fault in ("primary", "standby", "both"):
        scenario["fail"] = ["primary", "standby"] if fault == "both" else [fault]
    else:
        raise ValueError(fault)
    return scenario


def _wire(row, upgrade):
    model = json.loads(PACK.read_text(encoding="utf-8"))["model"]
    delta = 4 if upgrade else 0
    model["sources"] = dict(relay=row["relay"], worker=[row["worker"]], pc=[row["pc"]])
    model["service"] = row["service"] + delta
    model["buffer"] = row["buffer"]
    links = {link["id"]: link for link in model["links"]}
    links["primary"]["capacity"] = row["main"] + delta
    links["standby"]["capacity"] = row["backup"] + delta
    if upgrade or row["split"]:
        links["standby"]["domain"] = "separate"
    evidence = observe(model, _scenario(row))
    if evidence["missing"] or evidence["duplicates"]:
        raise ValueError(("identity", evidence))
    return evidence


def run(row):
    """Return the network counts and first zero-based start time for each action."""
    result = {}
    for upgrade, actions in ((False, ("base", "retry")), (True, ("network", "both"))):
        wire = _wire(row, upgrade)
        counts = [wire[k] for k in (
            "total", "delivered", "dropped", "pending", "peak", "max_delivered_wait_s",
            "sink_dropped", "sink_pending", "relay10_at",
        )]
        groups = [""] * 60
        if wire["relay10_at"] is not None:
            groups[wire["relay10_at"]] = "F"
        for t, event in row["messages"]:
            groups[t] += event
        # The second action appends one retry after all same-second input events.
        for retry, action in enumerate(actions):
            if retry:
                groups[row["until"]] += "R"
            first = receipts(groups, row["spare"], row["until"] + 1)
            result[action] = counts + [first - 1 if first else None]
    return result
