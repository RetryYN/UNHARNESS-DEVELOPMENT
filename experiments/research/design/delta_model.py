"""Predict differences, with the model chosen before measuring any candidate."""
from statistics import median

from delta_work import SIZES, WIDTHS, CAL, SYSTEMS, load, signature
from design_trial import windows

POLICIES = ("chunk", "round", "long")
PAIRS = [[f"{p}{n}", f"long{n}"] for n in WIDTHS for p in POLICIES[:2]]
PAIRS += [[f"{p}{n}", f"{p}{n+1}"] for p in POLICIES for n in WIDTHS[:-1]]
METHODS = ("hybrid", "raw", "scaled", "original", "events")


def allocate(weights, n, policy):
    bins = [[] for _ in range(n)]
    if policy == "long":
        for k in sorted(weights, key=lambda i: (-weights[i], i)):
            min(bins, key=lambda b: sum(weights[j] for j in b)).append(k)
    elif policy in POLICIES[:2]:
        for i in range(len(weights)):
            bins[i % n if policy == "round" else i*n//len(weights)].append(i)
    else:
        raise ValueError(policy)
    return [sorted(b) for b in bins]


def event_cost(times, ratios):
    # Active branches shrink as their work finishes.
    last = total = 0
    for active, when in zip(range(len(times), 0, -1), sorted(times), strict=True):
        total += (when - last) * ratios[active]
        last = when
    return total


def predict(calibration, original):
    samples = calibration["samples"]
    if len(samples) != CAL:
        raise ValueError("missing calibration")
    direct = [{i:(e-s)/1e6 for i,s,e in sample["serial"]} for sample in samples]
    if any(sorted(row) != list(range(len(SIZES))) or min(row.values()) <= 0 for row in direct):
        raise ValueError("incorrect serial samples")
    weights = {k:median(row[k] for row in direct) for k in direct[0]}
    speed = {n:median(median((r[0][2]-r[0][1])/1e6 for r in s["probes"][str(n)])
                    for s in samples) for n in (1,*WIDTHS)}
    ratios = {n:v/speed[1] for n,v in speed.items()}
    plans, times = {}, {}
    for n in WIDTHS:
        for policy in POLICIES:
            key = f"{policy}{n}"
            bins = plans[key] = allocate(weights, n, policy)
            lengths = [sum(weights[i] for i in group) for group in bins]
            times[key] = dict(raw=max(lengths), scaled=max(lengths)*ratios[n],
                              original=max(lengths)*original[str(n)][0],
                              events=event_cost(lengths, ratios))
    estimates = {}
    for method in METHODS:
        values = []
        for a,b in PAIRS:
            chosen = method
            if method in ("hybrid", "original"):
                chosen = ("scaled" if method == "hybrid" else "original") if a[-1] == b[-1] else "raw"
            values.append([times[a][chosen], times[a][chosen]-times[b][chosen]])
        estimates[method] = values
    return dict(weights_ms={str(k):v for k,v in sorted(weights.items())},
                ratios={str(k):v for k,v in ratios.items()}, plans=plans, times_ms=times,
                predicted_ms=estimates)


def validate_pr(phase, records):
    index = load("pr-index.json")
    cut = min(t for i,t,h,v in index if v == "after")
    ids = [r[0] for r in index]
    if len(set(ids)) != len(ids) or any((t < cut) != (v == "before") for i,t,h,v in index):
        raise ValueError("invalid PR selection")
    if [i for i,j in records] != [i for i,t,h,v in index if v == phase]:
        raise ValueError("wrong PR runs")
    valid = []
    for i,jobs in records:
        if isinstance(jobs, str):
            if jobs not in {"empty", "not_green", "no_full", "overlap", "bad_clock"}:
                raise ValueError(jobs)
            continue
        workers = {"L","NL","NW","A"} | ({"W"} if phase=="before" else {"W1","W2","W3"})
        if set(jobs) != workers:
            raise ValueError("incomplete graph")
        for k,(c,s,e,test) in jobs.items():
            if not c<=s<=e or (phase=="before" and e>=cut):
                raise ValueError("bad clock")
            if k.startswith("W") or k=="L":
                if test is None or not 0<=test<=e-s:
                    raise ValueError("no test")
        valid.append(jobs)
    return valid


def pr_forecast():
    jobs = validate_pr("before", load("pr-before.json"))
    if len(jobs) < 3:
        raise ValueError("not enough prior observations")
    deltas = []
    for j in jobs:
        t = j["W"][3]
        before = max(x[2] for k,x in j.items() if k!="A")
        after = max(j["W"][2]-.55*t, *(j[k][2] for k in ("NL","L","NW")))
        deltas.append(before-after)
    mapped = [{k: [c,s,e,{"test":t}] for k,(c,s,e,t) in j.items()} for j in jobs]
    base = median(max(x[2] for x in j.values())-min(x[0] for x in j.values()) for j in jobs)
    return dict(n=len(jobs), base_s=base, predicted_s={"paired":base-median(deltas),
                "equal":windows(mapped, 3)[0], "stress":windows(mapped, 3, stress=True)[0]})


def forecast():
    pre = load("serial.json")
    factors = load("factors")["factors"]
    return dict(hashes={"serial": signature(pre), "factors": signature(factors)},
                pairs=PAIRS, schedule=pr_forecast(),
                systems={k:predict(pre["systems"][k], factors) for k in SYSTEMS})
