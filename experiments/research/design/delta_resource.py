"""Extrapolate resource sensitivity from synthetic worker timings."""
from hashlib import sha256
import json
from pathlib import Path
import random
from statistics import mean, median

SOURCE = Path(__file__).resolve()
KINDS = ("cpu_shared", "cpu_separate", "copy", "sync_write", "loopback")
WIDTHS = {"calibration": (1, 2), "evaluation": (1, 3, 4)}
ROUNDS = 5


def design(stage):
    rng = random.Random(122312 + (stage == "evaluation"))
    for block in range(ROUNDS):
        jobs = [(k, n) for k in KINDS for n in WIDTHS[stage]]
        rng.shuffle(jobs)
        for k, n in jobs:
            yield block, k, n


def medians(data, stage):
    records = data["records"]
    if data["stage"] != stage or [tuple(r[:3]) for r in records] != list(design(stage)):
        raise ValueError("wrong phase, missing or duplicate batch")
    times = {k: {w: [] for w in WIDTHS[stage]} for k in KINDS}
    for _, kind, width, rows in records:
        if (len(rows) != width or min(x[0] for x in rows) != 0
                or any(a < 0 or b <= a or cpu < 0 for a, b, cpu in rows)):
            raise ValueError("bad clock data")
        times[kind][width].append(max(r[1] for r in rows))
    return {k: {n: median(vals)/1e6 for n, vals in group.items()} for k, group in times.items()}


def predict(one, two, width):
    if min(one, two) <= 0 or width not in (3, 4):
        raise ValueError("invalid extrapolation")
    return one + (width-1)*max(0, two-one)


def read(directory, name):
    return json.loads((directory / f"resource-{name}.json").read_text(encoding="utf-8"))


def freeze(directory):
    calibration = medians(read(directory, "calibration"), "calibration")
    protocol = b"synthetic widths: 1, 2 -> 3, 4"
    inputs = dict(protocol=protocol, model=SOURCE.read_bytes(),
                  data=(directory / "resource-calibration.json").read_bytes())
    return dict(sha256={k: sha256(v).hexdigest() for k, v in inputs.items()},
                forecast_ms={k: [s[1], s[2], predict(s[1], s[2], 3), predict(s[1], s[2], 4)]
                             for k, s in calibration.items()})


def verify(directory):
    ticket = read(directory, "forecast")
    if ticket != freeze(directory):
        raise ValueError("forecast, model, protocol or training set changed")
    return ticket


def direction(delta, base):
    return 1 if delta >= .05*base else -1 if delta <= -.05*base else 0


def compare(base, pred, control, real):
    dp, dr = pred-base, real-control
    observed = direction(dr, control)
    return dict(pred_ms=pred, real_ms=real, pred_delta_ms=dp, real_delta_ms=dr,
                hit=direction(dp, base) == observed, wall_ape=100*abs(pred-real)/real,
                delta_ape=100*abs(dp-dr)/abs(dr) if observed else None)


def score(directory):
    ticket = verify(directory)
    observed = read(directory, "evaluation")
    if observed["environment"] != read(directory, "calibration")["environment"]:
        raise ValueError("environment changed")
    actual = medians(observed, "evaluation")
    out = {}
    for method in ("linear", "constant", "cpu_only"):
        rows = {}
        for k, preds in ticket["forecast_ms"].items():
            for n in (3, 4):
                pred = preds[n-1] if method == "linear" else preds[0]
                if method == "cpu_only" and k == "cpu_shared":
                    pred *= n
                rows[f"{k}-{n}"] = compare(preds[0], pred, actual[k][1], actual[k][n])
        changes = [r["delta_ape"] for r in rows.values() if r["delta_ape"] is not None]
        out[method] = dict(n=len(rows), hits=sum(r["hit"] for r in rows.values()),
                           wall_mape=mean(r["wall_ape"] for r in rows.values()),
                           moves=len(changes), within20=sum(x <= 20 for x in changes),
                           delta_median=median(changes) if changes else None, rows=rows)
    return out
