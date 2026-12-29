"""Synthetic identity resolution. Cache lifetime is one resolution only."""
from random import Random
from statistics import median

BEFORE, ROUNDS = 5, 7


def require(ok):
    if not ok:
        raise ValueError("identity probe: incompatible input or observation")


def workload():
    patterns = {}
    for i, n in enumerate((0,1,2,3,4,5,6,8)):
        seq = [1]*n+[0]*(8-n)
        Random(73+i).shuffle(seq)
        patterns[f"id{i}"] = seq
    return patterns


def schedule(before):
    rng = Random(83 if before else 84)
    for _ in range(BEFORE if before else ROUNDS):
        keys = list(workload())
        rng.shuffle(keys)
        for key in keys:
            arms = [0] if before else [0,1]
            rng.shuffle(arms)
            for arm in arms:
                yield key, arm


def collect(before):
    rows = []
    patterns = workload()
    for key, arm in schedule(before):
        repeats = sum(patterns[key])
        redundant = (1-arm) * repeats * 10_000
        total = len(patterns[key]) * 30_000 - repeats * 10_000 + redundant
        rows.append([key, arm, repeats, total, redundant])
    return rows


def load(name):
    if name == "forecast":
        return freeze()
    if name == "runs":
        return collect(False)
    raise ValueError("unknown identity sample")


def environment():
    return {"mode": "synthetic"}


def checked(rows, before):
    for (key,arm), (k,a,same,total,removable) in zip(schedule(before),rows,strict=True):
        require((k,a) == (key,arm) and same == sum(workload()[k]))
        require(0 <= removable < total and bool(removable) == (not arm and same>0))
    return rows


def predict(source):
    spec = source["design"]
    require((spec["same"],spec["distinct"],spec["roots"],spec["scope"])==(1,2,2,"one_resolution"))
    proxy = 1-(spec["same"]+spec["distinct"])/(2*spec["roots"])
    rows = checked(source["baseline"],True)
    out = {}
    for key in sorted({r[0] for r in rows}):
        sample = [r for r in rows if r[0]==key]
        ref = median(r[3] for r in sample)
        saving = median(r[4] for r in sample)
        out[key] = dict(design_rate=proxy, design_ms=None, design_change=proxy>=.05,
                        same_observed=sample[0][2], before_ms=ref/1e6, aided_ms=saving/1e6,
                        aided_rate=saving/ref, aided_change=saving/ref>=.05)
    return out


def freeze():
    design = dict(same=1, distinct=2, roots=2, scope="one_resolution")
    source = dict(design=design, environment=environment(), baseline=collect(True))
    return dict(source=source, predictions=predict(source))


def fixed():
    f = load("forecast")
    require(f["predictions"] == predict(f["source"]))
    return f


def run():
    check = fixed()
    require(check["source"]["environment"] == environment())
    return collect(False)


def sign(rate):
    return 1 if rate >= .05 else -1 if rate <= -.05 else 0


def score():
    ticket = fixed()["predictions"]
    obs = checked(load("runs"),False)
    items = {}
    for key, forecast in ticket.items():
        obs_ms = [median(r[3] for r in obs if r[0]==key and r[1]==arm)/1e6 for arm in (0,1)]
        gain = obs_ms[0]-obs_ms[1]
        rate = gain/obs_ms[0]
        item = dict(ms=obs_ms, saved_ms=gain, rate=rate, direction=sign(rate))
        for name in ("design","aided"):
            pred = forecast[name+"_rate"]
            item[name] = dict(correct=sign(pred)==sign(rate), select=forecast[name+"_change"]==(rate>=.05),
                              abs_pp=100*abs(rate-pred), err_pct=100*abs(rate-pred)/abs(rate) if sign(rate) else None)
        item["aided_ms_error_pct"] = 100*abs(gain-forecast["aided_ms"])/gain if sign(rate)==1 else None
        items[key] = item
    out = dict(items=items)
    for name in ("design","aided"):
        rows = [r[name] for r in items.values()]
        shorter = [r[name]["err_pct"] for r in items.values() if r["direction"]==1]
        out[name] = dict(correct=sum(r["correct"] for r in rows), select=sum(r["select"] for r in rows),
                         median_abs_pp=median(r["abs_pp"] for r in rows),
                         shorter=len(shorter), within20=sum(x<=20 for x in shorter),
                         median_pct=median(shorter) if shorter else None)
    errors = [r["aided_ms_error_pct"] for r in items.values() if r["direction"]==1]
    out["aided_ms"] = dict(shorter=len(errors), within20=sum(x<=20 for x in errors),
                            median_pct=median(errors) if errors else None)
    return out
