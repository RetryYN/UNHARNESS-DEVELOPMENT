"""Forecast the effect of adding a dependency delay on synthetic jobs."""
import json
from collections import Counter
from hashlib import sha256
from statistics import mean, median

WINDOWS = ("W1", "W2", "W3")
NEEDS = {"C": (), "P": ("C",), "S": ("C",), "L": ("C", "P", "S"), "NL": ("P", "S"),
         **{k: ("P", "S", "L") for k in (*WINDOWS, "NW")},
         "A": ("C", "P", "S", "L", "NL", *WINDOWS, "NW")}


def load(name):
    if name == "forecast":
        return predict()
    if name == "index":
        return {"cut": 500, "runs": [[n, n*100, f"sample-{n}"] for n in range(10)]}
    if name not in {"before", "after"}:
        raise ValueError("unknown period")
    rows = []
    for n in range(5) if name == "before" else range(5, 10):
        t = n * 100
        jobs = {"C": (0, 1, 3, None), "P": (4, 6, 9, None), "S": (3, 4, 10, None),
                "L": (11, 12, 23, 9), "NL": (11, 12, 14, None),
                "NW": (23, 25, 26, None), "A": (37, 39, 41+n%3, None)}
        jobs.update({w: (24, 25, 32+2*i, 6+2*i) for i, w in enumerate(WINDOWS)})
        rows.append([n, {k: [c+t, s+t, e+t, x] for k, (c, s, e, x) in jobs.items()}])
    return rows


def replay(jobs, extra=0):
    """Hold each dispatch gap, wait and duration fixed except the extra static check."""
    if jobs.keys() != NEEDS.keys():
        raise ValueError("unexpected workflow")
    end = {}
    start = jobs["C"][0]
    for key, parents in NEEDS.items():
        c, s, e, test = jobs[key]
        gap = c - max((jobs[p][2] for p in parents), default=start)
        if gap < 0 or not c <= s <= e or (test is not None and not 0 <= test <= e-s):
            raise ValueError("invalid job timing")
        ready = max((end[p] for p in parents), default=start)
        end[key] = ready + gap + (s-c) + (e-s) + (extra if key == "S" else 0)
    return end["A"] - start


def cohort(index, rows, before):
    runs, cut = index["runs"], index["cut"]
    if len(set(r for r, _, _ in runs)) != len(runs) or len(set(h for _, _, h in runs)) != len(runs):
        raise ValueError("duplicate run or SHA")
    times = {r: t for r, t, _ in runs if (t < cut) == before}
    if len(rows) != len(times) or {r for r, _ in rows} != times.keys():
        raise ValueError("mismatched IDs")
    excluded, valid = Counter(), []
    for rid, jobs in rows:
        if isinstance(jobs, str):
            excluded[jobs] += 1
            continue
        replay(jobs)
        if jobs["C"][0] < times[rid] or (before and jobs["A"][2] >= cut):
            raise ValueError("wrong time window")
        valid.append((times[rid], rid, jobs))
    return sorted(valid), dict(excluded)


def fixed(events):
    values = [replay(j, 1) for _, _, j in events]
    ema = values[0]
    for x in values[1:]:
        ema = (ema + x) / 2
    return dict(dag=median(values), unchanged=median(replay(j) for _, _, j in events),
                recent3=median(values[-3:]), ema=ema)


def predict():
    index, records = load("index"), load("before")
    before, excluded = cohort(index, records, True)
    if len(before) < 3:
        raise ValueError("insufficient history")
    data = json.dumps([index, records], sort_keys=True).encode()
    return {"sha256": sha256(data).hexdigest(), "n": len(before),
            "excluded": excluded, "fixed_s": fixed(before)}


def direction(base, x):
    change = 100 * (base-x) / base
    return "faster" if change >= 5 else "slower" if change <= -5 else "flat"


def evaluate(base, values, preds):
    errors = [abs(y-p) for y, p in zip(values, preds, strict=True)]
    pct = [100*e/y for e, y in zip(errors, values)]
    n = len(values)
    hits = sum(direction(base, y) == direction(base, p) for y, p in zip(values, preds))
    return dict(n=n, mae_s=mean(errors), median_ape_pct=median(pct),
                within10_pct=100*sum(x <= 10 for x in pct)/n,
                within20_pct=100*sum(x <= 20 for x in pct)/n,
                direction_hits=hits, direction_hit_pct=100*hits/n)


def stages(events):
    samples = []
    for _, _, j in events:
        tests = [j[k][3] for k in WINDOWS]
        complete = None not in tests
        samples.append(dict(linux=j["L"][3], added=j["S"][3],
                            max_wait=max(s-c for c, s, _, _ in j.values()),
                            win_max=max(tests) if complete else None,
                            win_equal=mean(tests) if complete else None,
                            win_excess=max(tests)-mean(tests) if complete else None))
    stats = {}
    for key in samples[0]:
        nums = [r[key] for r in samples if r[key] is not None]
        stats[key] = dict(n=len(nums), median_s=median(nums) if nums else None)
    return stats


def online(before, after):
    """Update using only results completed strictly before the next push."""
    history = [(j["A"][2], replay(j, 1)) for _, _, j in before]
    updates = []
    for t, rid, j in after:
        done = [v for finish, v in sorted(history) if finish < t]
        updates.append([rid, len(done), median(done[-3:])])
        history.append((j["A"][2], replay(j)))
    return updates


def score():
    ticket = load("forecast")
    if ticket != predict():
        raise ValueError("forecast, protocol, code or inputs changed")
    index = load("index")
    before, _ = cohort(index, load("before"), True)
    after, excluded = cohort(index, load("after"), False)
    if len(after) < 3:
        return dict(n=len(after), excluded=excluded, status="insufficient")
    values = [replay(j) for _, _, j in after]
    base, actual = ticket["fixed_s"]["unchanged"], median(values)
    observed = direction(base, actual)
    results = {}
    for method, p in ticket["fixed_s"].items():
        error = abs(p-actual)
        results[method] = dict(pred_s=p, error_s=error, error_pct=100*error/actual,
                               change_error_pct=100*error/abs(actual-base) if observed != "flat" else None,
                               direction=direction(base, p), hit=direction(base, p) == observed,
                               per_run=evaluate(base, values, [p]*len(values)))
    updates = online(before, after)
    return dict(n=len(values), excluded=excluded, before_s=base, after_s=actual,
                observed=observed, change_s=actual-base, fixed=results,
                online_recent3=evaluate(base, values, [r[2] for r in updates]),
                online_predictions=updates, stages={"before": stages(before), "after": stages(after)})
