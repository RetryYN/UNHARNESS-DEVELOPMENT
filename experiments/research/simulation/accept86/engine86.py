"""Propose a design for one specified UNHARNESS load, fault and receipt order."""
import json
from pathlib import Path
import sys

SIM = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(SIM), str(SIM / "chimera78")]
import unharness74 as design
from predict import predict

ACTIONS = ("base", "retry", "network", "both")
FIELDS = (*design.FLOW, "first_start_s")
LIMITS = dict(main=(6,15), backup=(6,15), service=(7,18), buffer=(4,32),
              worker=(1,4), pc=(1,4), start=(0,58), end=(1,60), switch=(0,5), until=(12,26))


def integer(v, low, high):
    return type(v) is int and low <= v <= high


def validate(d):
    keys = set(LIMITS) | {"split", "relay", "spare", "fault", "messages"}
    if type(d) is not dict or set(d) != keys:
        raise ValueError("unexpected or missing inputs")
    if not all(integer(d[k], *v) for k,v in LIMITS.items()) or d["end"] <= d["start"]:
        raise ValueError("outside model bounds")
    if any(type(d[k]) is not bool for k in ("split", "spare")):
        raise ValueError("expected boolean")
    if d["fault"] not in ("none", "primary", "standby", "inlet", "both"):
        raise ValueError("unknown fault")
    loads = d["relay"]
    if type(loads) is not list or not 1 <= len(loads) <= 4 or not all(integer(x,1,7) for x in loads):
        raise ValueError("bad relay load")
    events = d["messages"]
    if type(events) is not list or not 3 <= len(events) <= 8 or not all(
        type(e) is list and len(e)==2 and integer(e[0],7,30) and type(e[1]) is str
        and len(e[1])==1 and e[1] in "PCXYRDV" for e in events
    ):
        raise ValueError("invalid events")


def parameters(d, upgrade):
    model = design.design()["model"]
    gain = 4 if upgrade else 0
    model.update(buffer=d["buffer"], service=d["service"] + gain)
    model["sources"].update(relay=d["relay"], worker=[d["worker"]], pc=[d["pc"]])
    for link in model["links"]:
        if link["id"] == "primary":
            link["capacity"] = d["main"] + gain
        if link["id"] == "standby":
            link["capacity"] = d["backup"] + gain
            if upgrade or d["split"]:
                link["domain"] = "separate"
    fault = d["fault"]
    event = {}
    if fault != "none":
        event.update(start=d["start"], end=d["end"], switch=d["switch"])
        if fault == "inlet":
            event["domains"] = ["inlet"]
        else:
            event["fail"] = ["primary", "standby"] if fault == "both" else [fault]
    return model, event


def flow(d, upgrade):
    # The archived 86/90 comparator uses the first arrival from the batch.
    return design.predict(*parameters(d, upgrade))


def first(d, arrival, retry, ordered):
    # F is received before listed messages. Added retry follows all same-second messages.
    stream = [] if arrival is None else [(arrival, "F")]
    stream.extend(d["messages"])
    if retry:
        stream.append((d["until"], "R"))
    batches, seconds = [], []
    for t, e in sorted(stream, key=lambda p:p[0]):
        if t > d["until"]:
            break
        if not ordered and seconds and seconds[-1] == t:
            batches[-1] += e
        else:
            batches.append(e)
            seconds.append(t)
    if not batches:
        return None
    if any(len(batch) > 4 for batch in batches):
        return "review"
    result = predict(dict(groups=batches, spare=d["spare"], until=len(batches), weight=1))
    if result["status"] != "certain":
        return "review"
    i = int(next(iter(result["first"])))
    return seconds[i-1] if i else None


def forecast(d, ordered=True):
    validate(d)
    if type(ordered) is not bool:
        raise ValueError("expected explicit order flag")
    outputs = {}
    for upgrade in (False, True):
        row = flow(d, upgrade)
        for retry in (False, True):
            start = first(d, row["relay10_at"], retry, ordered)
            outputs[ACTIONS[2*upgrade + retry]] = [row[k] for k in design.FLOW] + [start]
    return outputs


def choice(rows):
    for action in ACTIONS:
        n, delivered, dropped, pending, *_, start = rows[action]
        if n == delivered and not dropped and not pending:
            if start == "review":
                return "review"
            if start is not None:
                return action
    return "none"


def propose(d, ordered=False):
    results = forecast(d, ordered)
    return {"recommendation": choice(results), "execution_authorized": False,
            "variants": {k:dict(zip(FIELDS,v,strict=True)) for k,v in results.items()}}


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--ordered"]):
        raise SystemExit("engine86.py [--ordered] < input.json")
    print(json.dumps(propose(json.load(sys.stdin), bool(sys.argv[1:])), indent=2))
