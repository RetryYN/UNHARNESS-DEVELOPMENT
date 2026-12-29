"""Score immutable pre-measurement predictions against all randomized blocks."""
from itertools import combinations
from statistics import mean, median

from replay_lab import REPEATS, order, read
from replay_model import forecast


def directions(x, y):
    if min(x, y) <= 0:
        raise ValueError("nonpositive time")
    change = (x-y)/x * 100
    return 1 if change >= 5 else -1 if change <= -5 else 0


def metrics(plan, rows, counts):
    if len(rows) != len(plan["jobs"]):
        raise ValueError("missing row")
    waiting = 0
    for i, (batch, row) in enumerate(zip(plan["jobs"], rows, strict=True)):
        start, end, inner, cpu, parts = row
        if list(parts) != batch or any(v[0] != counts[k] for k, v in parts.items()):
            raise ValueError("changed test list")
        released = rows[0][1] if plan["gate"] and i else 0
        if not released <= start < end or inner <= 0 or end-start < inner or cpu < 0:
            raise ValueError("invalid clocks or dependency")
        if sum(r[0] <= start < r[1] for r in rows) > plan["slots"]:
            raise ValueError("slot overrun")
        waiting += start-released
    return [max(r[1] for r in rows), sum(r[1]-r[0] for r in rows), waiting,
            sum(r[3] for r in rows), sum(r[1]-r[0]-r[2] for r in rows)]


def panel(ticket, measurements):
    if ticket != forecast():
        raise ValueError("changed model, calibration or suite")
    samples = read("calibration")["samples"]
    counts = {k:v[0] for k,v in samples[0][4].items()}
    if not counts or any(c != 1 for c in counts.values()) or any({k:v[0] for k,v in s[4].items()} != counts for s in samples):
        raise ValueError("invalid calibration")
    plans = ticket["plans"]
    expected = [(b, k) for b, block in enumerate(order(plans)) for k in block]
    if [(b, k) for b, k, rows in measurements] != expected:
        raise ValueError("missing, reordered or duplicate condition")
    observed = {k: [] for k in plans}
    for b, key, rows in measurements:
        observed[key].append(metrics(plans[key], rows, counts))
    return observed


def compare(pred, actual, pairs):
    details = []
    for left, right in pairs:
        x, y = pred[left], pred[right]
        a, b = actual[left], actual[right]
        error = abs((x-y) - (a-b))
        direction = directions(a, b)
        details.append(dict(pair=[left, right], predicted_s=x-y, actual_s=a-b,
                            correct=directions(x, y) == direction,
                            error_pct=100*error/abs(a-b) if direction else None))
    moved = [r for r in details if r["error_pct"] is not None]
    return dict(n=len(pairs), correct=sum(r["correct"] for r in details),
                moved=len(moved), moved_correct=sum(r["correct"] for r in moved),
                within20=sum(r["error_pct"] <= 20 for r in moved),
                median_error_pct=median(r["error_pct"] for r in moved) if moved else None,
                details=details)


def score_metric(pred, observations, pairs):
    med = {k:median(rows) for k,rows in observations.items()}
    primary = compare(pred, med, pairs)
    other = [k for k in med if k != "serial"]
    serial = compare(pred, med, [("serial", k) for k in other])
    ranks = [(i,j) for i,j in combinations(other,2) if abs(med[i]-med[j])/med["serial"] >= .05]
    right = sum((med[i]-med[j])*(pred[i]-pred[j]) > 0 and
                abs(pred[i]-pred[j])/pred["serial"] >= .05 for i,j in ranks)
    errors = [100*abs(pred[k]-med[k])/med[k] for k in other]
    block_hits = [compare(pred, {k:rows[i] for k,rows in observations.items()}, pairs)["correct"]
                  for i in range(REPEATS)]
    return dict(primary=primary, vs_serial={k:v for k,v in serial.items() if k != "details"},
                rank_hits=right, rank_pairs=len(ranks), hits_by_block=block_hits,
                median_abs_pct=median(errors), mean_abs_pct=mean(errors),
                within20_count=sum(e <= 20 for e in errors))


def score():
    ticket = read("lab-forecast")
    observations = panel(ticket, read("lab-runs"))
    times = {k:[median(col) for col in zip(*rows, strict=True)] for k,rows in observations.items()}
    totals = {}
    for i, metric in enumerate(("elapsed", "runner")):
        observed = {k:[r[i] for r in rows] for k,rows in observations.items()}
        totals[metric] = {}
        for name, by_plan in ticket["predictions"].items():
            pred = {k:v[i] for k,v in by_plan.items()}
            result = score_metric(pred, observed, ticket["contrasts"])
            if name != "full":
                del result["primary"]["details"]
            totals[metric][name] = result
    return dict(medians=times, totals=totals)
