"""Freeze design predictions, replay separately, then recompute scores offline."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sys

import ci86
import cpu86
from cpu86 import summary
import engine86 as engine

HERE = Path(__file__).resolve().parent
SEALED = {
    "scenarios": "9e5055554e05b90dac962055cc5e9db887af8f4a87040e721a53f70865d2075c",
}


def read(name):
    if name in ("design-obs", "design-pred"):
        return collect(name == "design-obs")
    if name in ("cpu-pred", "cpu-obs"):
        from synthetic_cpu import grid
        if name == "cpu-pred":
            return cpu86.forecast(grid(cpu86.CAL, 1))
        return dict(samples=grid(cpu86.TEST, 2), python=sys.version)
    if name == "ci":
        from prepare_ci import example
        return example()
    if name.startswith(("bags", "pred", "obs")) and name[-2:] in ("90", "91", "92"):
        return replay_panel(name)
    raw = (HERE / (name+".json")).read_bytes()
    if name in SEALED and sha256(raw).hexdigest() != SEALED[name]:
        raise ValueError(name+" changed")
    return json.loads(raw)


def replay_panel(name):
    """Regenerate predictions and independent measurements from synthetic events."""
    import check90
    import check91
    import check92
    from replay86 import run
    from reorder import delayed
    from barrier import reschedule

    label = name[-2:]
    checker = {"90": check90, "91": check91, "92": check92}[label]
    cases = checker.sealed(HERE / ("reveal" + label + ".json"))
    masked = [check90.mask(c) for c in cases]
    if name.startswith("bags"):
        return masked
    if name.startswith("pred"):
        # Canonical JSON representations are part of the comparison protocol.
        return json.loads(json.dumps(checker.forecast(masked)))
    rows = []
    for case in cases:
        row = [token(case), run(case)]
        if label in ("91", "92"):
            row.append(run(delayed(case)))
        if label == "92":
            row.append(run(reschedule(case)))
        rows.append(row)
    return rows


def token(row):
    return sha256(json.dumps(row,sort_keys=True).encode()).hexdigest()[:16]


def inputs():
    cases = read("scenarios")
    if len(cases)!=120 or len({token(d) for d in cases})!=120:
        raise ValueError("unexpected design set")
    return cases


def collect(replay=False):
    if replay:
        from replay86 import run
    result = {}
    for case in inputs():
        d = {k:v for k,v in case.items() if k!="family"}
        if replay:
            r = run(d)
        else:
            r = {}
            for mode in ("ordered","ties"):
                rows = engine.forecast(d, ordered=mode=="ordered")
                r[mode] = [rows, engine.choice(rows)]
        result[token(case)] = r
    return result


def actual_choice(rows, deadline):
    for action in ("base","retry","network","both"):
        v = rows[action]
        if v[0]==v[1] and v[2]==v[3]==0 and v[9] is not None and v[9] <= deadline:
            return action
    return "none"


def designs(pred, obs):
    cases = inputs()
    if set(pred) != {token(c) for c in cases} or pred.keys()!=obs.keys():
        raise ValueError("unpaired results")
    labels = {token(d):d["family"] for d in cases}
    truth = {token(c):actual_choice(obs[token(c)], c["until"]) for c in cases}
    result = {"actions":dict(Counter(truth.values())), "always_none":summary([v=="none" for v in truth.values()])}
    for mode in ("ordered","ties"):
        full, decisions, review = {}, {}, []
        for k,y in obs.items():
            rows, act = pred[k][mode]
            decisions[k] = act == truth[k]
            full[k] = rows == y and decisions[k]
            if any("review" in v for v in rows.values()):
                review.append(k)
        result[mode] = dict(full=summary(list(full.values())), action=summary(list(decisions.values())),
            review=len(review), wrong=sum(not flag and k not in review for k,flag in full.items()),
            by_family={g:summary([full[k] for k,v in labels.items() if v==g]) for g in sorted(set(labels.values()))},
            by_action={g:summary([full[k] for k,v in truth.items() if v==g]) for g in sorted(set(truth.values()))},
            failed=[k for k,f in full.items() if not f])
    return result


def results():
    pred = read("design-pred")
    expected = read("expected-prediction")
    if sha256(json.dumps(pred, sort_keys=True).encode()).hexdigest() != expected:
        raise ValueError("design predictions changed")
    series = read("ci")
    return {"design":designs(pred, read("design-obs")),
            "cpu":cpu86.score(read("cpu-pred"), read("cpu-obs")),
            "ci":{name:ci86.score(series[name],cut) for name,cut in ci86.SPLITS.items()}}


if __name__ == "__main__":
    mode, = sys.argv[1:]
    if mode in ("forecast","observe"):
        print(json.dumps(collect(mode=="observe"),separators=(",",":")))
    elif mode=="score":
        print(json.dumps(results(),indent=2,sort_keys=True))
    elif mode=="check":
        if read("expected-design") != results()["design"]:
            raise ValueError("score mismatch")
        print("Synthetic design reference matched")
    else:
        raise SystemExit("forecast | observe | score | check")
