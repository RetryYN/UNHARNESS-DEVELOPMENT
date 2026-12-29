"""Synthetic workflow comparisons and diagnostics."""
from statistics import median

from design_score import evaluate, score, summary
from design_trial import BAND, MIN_RUNS, load, metrics, panel, predict


def history(case, rows):
    """Order eligible observations by push time, independent of API return order."""
    panel(case, rows, "before")
    starts = {rid: t for rid, t, _ in case["before"]["runs"]}
    return sorted((starts[rid], rid, data[0]) for rid, status, *data in rows if status == "ok")


def placebo(events, times):
    """Cut inside one workflow version. Exclude runs unfinished at this boundary."""
    if not times:
        return {"n": [0, 0]}
    cut = sorted(times)[len(times) // 2]
    prev = [metrics(j)[0] for t, _, j in events
            if t < cut and max(v[2] for v in j.values()) < cut]
    nxt = [metrics(j)[0] for t, _, j in events if t >= cut]
    row = {"cut": cut, "n": [len(prev), len(nxt)], "overlap": len(events)-len(prev)-len(nxt)}
    if min(row["n"]) >= MIN_RUNS:
        row["elapsed"] = score(median(prev), median(prev[-3:]), median(nxt))
    return row


def candidates():
    """No outcomes used for the recent-window forecasts or within-period controls."""
    before = load("before.json")
    recent, raw, good = {}, {}, {}
    for key, case in load("design.json").items():
        events = history(case, before[key])
        raw[key] = placebo(events, [t for _, t, _ in case["before"]["runs"]])
        good[key] = placebo(events, [t for t, _, _ in events])
        if len(events) >= MIN_RUNS:
            recent[key] = predict(key, [j for _, _, j in events[-3:]])["adopted"][0]
    return recent, raw, good


def elapsed(jobs, test_delta, queues):
    """One job, or parallel workers with a final aggregator. Keep the handoff gap."""
    duration = {}
    for k, (c, s, e, *_) in jobs.items():
        service = e - s + test_delta.get(k, 0)
        if service < 0:
            raise ValueError("step exceeds job duration")
        duration[k] = service + queues.get(k, s-c)
    if set(jobs) == {"A"}:
        return duration["A"]
    if set(jobs) != {"L", "W", "NL", "NW", "A"}:
        raise ValueError("unsupported graph")
    workers = set(jobs) - {"A"}
    gap = jobs["A"][0] - max(jobs[k][2] for k in workers)
    if gap < 0:
        raise ValueError("aggregation overlaps workers")
    last = max(jobs[k][0] + duration[k] for k in workers)
    return last - min(jobs[k][0] for k in workers) + gap + duration["A"]


def diagnostic(key, case, rows, steps):
    """Standardize BOTH periods to common test and/or wait times, post hoc."""
    runs = {}
    for phase in ("before", "after"):
        cohort = rows[phase][key]
        evidence = steps[phase][key]
        if [r[0] for r in cohort if r[1] == "ok"] != [r[0] for r in evidence]:
            raise ValueError("step evidence differs from cohort")
        runs[phase] = list(zip(panel(case, cohort, phase), evidence, strict=True))

    old = runs["before"]
    jobs = old[0][0].keys()
    test = {"A": 1} if len(jobs) == 1 else {"L": 1, "W": 2}
    levels = {k: median(row[i] for _, row in old) for k, i in test.items()}
    wait = {k: median(j[k][1]-j[k][0] for j, _ in old) for k in jobs}

    def standardize(j, row, mode):
        if j.keys() != jobs:
            raise ValueError("job graph changed")
        delta = {}
        if "test" in mode:
            delta = {k: levels[k]-row[i] for k, i in test.items()}
        if mode == "omit_added":
            delta["L" if "L" in jobs else "A"] = -row[3]
        return elapsed(j, delta, wait if "wait" in mode else {})

    result = {"test_s": levels, "wait_s": wait}
    for mode in ("observed", "test", "wait", "test_wait"):
        b, a = [median(standardize(j, r, mode) for j, r in runs[side])
                for side in ("before", "after")]
        result[mode] = {"before": b, "after": a, "change_s": a-b}
    if key in ("db", "branch", "plan"):
        result["after_without_added_s"] = median(standardize(j, r, "omit_added")
                                                  for j, r in runs["after"])
    return result


def trend_summary(values):
    return {**summary(values),
            "moved_at_least_pct": {str(q): sum(abs(r["real_pct"]) >= q for r in values)
                                   for q in (BAND, 10, 20)}}


def report():
    recent, raw, good = candidates()
    cases = evaluate()["cases"]
    baseline = {k: v["elapsed"] for k, v in cases.items() if "elapsed" in v}
    scores = {k: score(v["before"], recent[k], v["observed"]) for k, v in baseline.items()}
    design = load("design.json")
    rows = {s: load(s + ".json") for s in ("before", "after")}
    steps = load("steps.json")

    def controls(block):
        return {"summary": trend_summary([v["elapsed"] for v in block.values() if "elapsed" in v]),
                "cases": block}

    return {"within_version": controls(raw), "within_version_eligible_cut": controls(good),
            "between_versions": {"original": trend_summary(list(baseline.values())),
                                 "recent": summary(list(scores.values())), "cases": scores},
            "posthoc": {k: diagnostic(k, design[k], rows, steps)
                        for k in ("db", "branch", "plan", "retire", "privacy")}}
