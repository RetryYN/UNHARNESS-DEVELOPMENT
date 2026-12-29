"""Compare grouped synthetic forecasts without consulting any workflow runs."""
from statistics import median

BAND = 5


def direction(rate):
    return 1 if rate >= BAND else -1 if rate <= -BAND else 0


def score(baseline, predicted, observed):
    if baseline <= 0:
        raise ValueError("nonpositive baseline")
    pred = 100 * (baseline - predicted) / baseline
    real = 100 * (baseline - observed) / baseline
    error = abs(predicted - observed)
    return dict(before=baseline, predicted=predicted, observed=observed, pred_pct=pred,
                real_pct=real, direction=direction(pred) == direction(real),
                pp=abs(pred-real), error_s=error, moved=bool(direction(real)),
                amount_pct=100 * error / abs(baseline-observed) if direction(real) else None)


def summarize(rows):
    delta = [r["amount_pct"] for r in rows.values() if r["moved"]]
    return dict(n=len(rows), direction_hits=sum(r["direction"] for r in rows.values()),
                faster=sum(direction(r["real_pct"]) == 1 for r in rows.values()),
                flat=len(rows)-len(delta),
                slower=sum(direction(r["real_pct"]) == -1 for r in rows.values()),
                within20=sum(v <= 20 for v in delta), moved=len(delta),
                median_error_pct=median(delta) if delta else None)



def compare(series):
    """Input maps an intervention to (baseline, forecast, outcome)."""
    if not series:
        raise ValueError("missing comparisons")
    return summarize({key:score(*values) for key,values in series.items()})
