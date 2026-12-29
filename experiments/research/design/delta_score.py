"""Evaluate the frozen delta policies. Each system gets its own denominator."""
from collections import Counter
from statistics import median, mean

from delta_work import runs, SYSTEMS, load, order, REPS, SIZES
from delta_model import forecast, validate_pr, METHODS, PAIRS


def direction(base, gain):
    if base <= 0:
        raise ValueError("invalid baseline")
    return 1 if gain >= .05*base else -1 if gain <= -.05*base else 0


def compare(prior, forecast_gain, before, after):
    actual = before-after
    observed, predicted = direction(before, actual), direction(prior, forecast_gain)
    error = abs(forecast_gain-actual)
    return dict(predicted=forecast_gain, actual=actual, predicted_direction=predicted,
                direction=observed, correct=predicted == observed, error=error,
                amount_pct=100*error/abs(actual) if observed else None)


def summarize(rows):
    def group(items):
        errors = [r["amount_pct"] for r in items]
        return dict(n=len(errors), within20=sum(e <= 20 for e in errors),
                    median_pct=median(errors) if errors else None)
    positive = [r for r in rows if r["predicted_direction"] == 1]
    return dict(n=len(rows), correct=sum(r["correct"] for r in rows),
                moved=group([r for r in rows if r["direction"]]),
                shorter=group([r for r in rows if r["direction"]==1]),
                longer=group([r for r in rows if r["direction"]==-1]),
                flagged=len(positive), saved=sum(r["direction"]==1 for r in positive),
                reversed=sum(r["direction"]==-1 for r in positive),
                mae_ms=mean(r["error"] for r in rows))


def observed(ticket, records):
    plans = {s:ticket["systems"][s]["plans"] for s in SYSTEMS}
    expected = [(s,n,k) for s in SYSTEMS for n,k in order(plans[s])]
    if [(s,n,k) for s,n,k,b in records] != expected:
        raise ValueError("wrong conditions, duplicates or missing trials")
    out = {s:{k:[] for k in plans[s]} for s in SYSTEMS}
    for s,n,k,bins in records:
        groups = [[i for i,t,e in b] for b in bins]
        if groups != plans[s][k] or sorted(sum(groups, [])) != list(range(len(SIZES))):
            raise ValueError("changed allocation")
        if min(row[0][1] for row in bins) != 0:
            raise ValueError("wrong clock origin")
        for row in bins:
            prev = 0
            for _,t,e in row:
                if t < prev or e <= t:
                    raise ValueError("invalid task times")
                prev = e
        out[s][k].append(max(b[-1][2] for b in bins)/1e6)
    return out


def contrasts(values, predictions):
    return [compare(p, d, values[a], values[b]) for (p,d),(a,b) in zip(predictions,PAIRS,strict=True)]


def evaluate(spec, series):
    actual = {k:median(v) for k,v in series.items()}
    result = dict(actual_ms=actual, methods={})
    for method in METHODS:
        predictions = spec["predicted_ms"][method]
        rows = contrasts(actual, predictions)
        totals = summarize(rows)
        if method == "hybrid":
            totals["by_round"] = [summarize(contrasts({k:v[i] for k,v in series.items()}, predictions))
                                  for i in range(REPS)]
            totals["allocation"] = summarize(rows[:8])
            totals["width"] = summarize(rows[8:])
            totals["rows"] = rows
        if method in ("raw", "scaled", "events"):
            totals["time_error_pct"] = median(100*abs(spec["times_ms"][k][method]-v)/v
                                               for k,v in actual.items())
        result["methods"][method] = totals
    return result


def schedule(ticket):
    records = load("pr-after.json")
    jobs = validate_pr("after", records)
    excluded = dict(Counter(v for _,v in records if isinstance(v, str)))
    if len(jobs) < 3:
        return dict(excluded=excluded, n=len(jobs), status="hold")
    wall = median(max(x[2] for x in j.values())-min(x[0] for x in j.values()) for j in jobs)
    base = ticket["base_s"]
    return dict(n=len(jobs), excluded=excluded, observed_s=wall, before_s=base,
                methods={m:compare(base, base-v, base, wall) for m,v in ticket["predicted_s"].items()})


def score():
    ticket = load("forecast.json")
    if ticket != forecast():
        raise ValueError("prediction or prior inputs changed")
    times = observed(ticket, runs(ticket))
    summary = {s:evaluate(ticket["systems"][s], times[s]) for s in SYSTEMS}
    combined = summarize([r for item in summary.values() for r in item["methods"]["hybrid"]["rows"]])
    return dict(schedule=schedule(ticket["schedule"]), systems=summary, descriptive_only=combined)
