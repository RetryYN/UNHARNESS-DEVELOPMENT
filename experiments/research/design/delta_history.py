"""Post-hoc contrasts on existing samples. No new runs, fitting or ticket edits."""
from statistics import mean, median

import design_trial as old
import replay_schedule as dec
from design_drift import history
from design_score import evaluate
from replay_lab import read
from replay_score import directions
from score_allocation import measurements


def compare(base, observed, left, right):
    """Time is scored against the new outcome. Change uses both endpoints."""
    actual = directions(base, observed)
    error = abs((left-right)-(base-observed))
    return dict(pred_s=right, saved_s=left-right, actual_saved_s=base-observed,
                time_error_pct=100*abs(right-observed)/observed,
                direction=directions(left, right) == actual, moved=bool(actual),
                delta_error_pct=100*error/abs(base-observed) if actual else None,
                delta_error_s=error)


def summary(records):
    rows = list(records)
    moved = [r for r in rows if r["moved"]]
    faster = [r for r in moved if r["actual_saved_s"] > 0]
    return dict(n=len(rows), directions=sum(r["direction"] for r in rows),
                delta_mae_s=mean(r["delta_error_s"] for r in rows),
                moved=len(moved), within20=sum(r["delta_error_pct"] <= 20 for r in moved),
                median_pct=median(r["delta_error_pct"] for r in moved) if moved else None,
                faster=len(faster), faster_hits=sum(r["direction"] for r in faster),
                faster_within20=sum(r["delta_error_pct"] <= 20 for r in faster))


def time_summary(errors):
    return dict(n=len(errors), within20=sum(e <= 20 for e in errors), median_pct=median(errors))


def paired(base, original, recent_time, trials):
    """Anchor at the original full-period median even when using recent differences."""
    diffs = [a-b for a, b in trials]
    if len(diffs) < 3 or median(a for a, _ in trials) != base:
        raise ValueError("missing or changed baseline")
    return dict(unchanged=base, original=original, recent_time=recent_time,
                paired=base-median(diffs), recent_delta=base-median(diffs[-3:]))


def historic():
    scores = evaluate()["cases"]
    before, design = old.load("before.json"), old.load("design.json")
    cases = {}
    for key, r in scores.items():
        if "elapsed" not in r:
            continue
        data = r["elapsed"]
        jobs = [j for _, _, j in history(design[key], before[key])]
        # In the split case repeat this exact old observation on each simulated worker.
        trials = [(old.metrics(j)[0], old.windows([j], 3)[0] if key == "shard"
                   else old.change(key, j)[0]) for j in jobs]
        b = data["before"]
        recent = old.predict(key, jobs[-3:])["adopted"][0]
        preds = paired(b, data["predicted"], recent, trials)
        cases[key] = (b, data["observed"], preds, trials)

    latest = dec.score()
    events, _ = dec.cohort(dec.load("index"), dec.load("before"), True)
    trials = [(dec.replay(j), dec.replay(j, 1)) for _, _, j in events]
    fixed = latest["fixed"]
    b = latest["before_s"]
    cases["early"] = (b, latest["after_s"],
                      paired(b, fixed["dag"]["pred_s"], fixed["recent3"]["pred_s"], trials), trials)

    result = {}
    for key, (base, actual, forecasts, trials) in cases.items():
        result[key] = dict(before_s=base, after_s=actual,
                           per_run_saved_s=[x-y for x, y in trials],
                           methods={m: compare(base, actual, base, p) for m, p in forecasts.items()})

    def totals(keys):
        out = {}
        for m in result["early"]["methods"]:
            rows = [result[k]["methods"][m] for k in keys]
            out[m] = dict(time=time_summary([r["time_error_pct"] for r in rows]),
                          delta=summary(rows))
        return out

    return dict(old=totals([k for k in result if k != "early"]), all=totals(result), cases=result)


def contrast(ticket, pair, method, observed):
    left, right = pair
    same = len(ticket["plans"][left]["jobs"]) == len(ticket["plans"][right]["jobs"])
    if method == "by_kind":
        method = "corrected" if same else "raw"
    x, y = ticket[method][left][0], ticket[method][right][0]
    a, b = observed[left], observed[right]
    result = compare(a, b, x, y)
    return dict(pair=pair, same_width=same, left_error_s=x-a, right_error_s=y-b, **result)


def allocation():
    ticket = read("allocation-forecast")
    observations = measurements(ticket, read("allocation-runs"))
    actual = {k: median(row[0] for row in v) for k, v in observations.items()}
    results = {}
    for method in ("raw", "corrected", "by_kind"):
        rows = [contrast(ticket, pair, method, actual) for pair in ticket["pairs"]]
        endpoint_total = sum(abs(r["left_error_s"])+abs(r["right_error_s"]) for r in rows)
        diff_total = sum(r["delta_error_s"] for r in rows)
        item = results[method] = dict(
            delta=summary(rows), assignment=summary(r for r in rows if r["same_width"]),
            width=summary(r for r in rows if not r["same_width"]),
            like_sign=sum(r["left_error_s"]*r["right_error_s"] > 0 for r in rows),
            cancellation_pct=100*(1-diff_total/endpoint_total) if endpoint_total else None,
            per_block=[])
        if method != "by_kind":
            item["time"] = time_summary([100*abs(ticket[method][k][0]-v)/v for k, v in actual.items()])
            item["details"] = rows
        for block in range(len(next(iter(observations.values())))):
            times = {k: v[block][0] for k, v in observations.items()}
            s = summary(contrast(ticket, pair, method, times) for pair in ticket["pairs"])
            item["per_block"].append([s["within20"], s["moved"]])
    return results


def report():
    return {"schedule": historic(), "allocation": allocation()}
