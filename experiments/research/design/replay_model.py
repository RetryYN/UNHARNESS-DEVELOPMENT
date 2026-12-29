"""Forecast new partitions from serial timings. Does not access benchmark results."""
from collections import deque
from statistics import median

from replay_lab import PREREQ, WORK, MODULES, digest, read


def split(weights, n, balance):
    if n < 1 or n > len(WORK):
        raise ValueError("bad partition count")
    if not balance:
        return [WORK[i::n] for i in range(n)]
    bins = [[] for _ in range(n)]
    for task in sorted(WORK, key=lambda k: -weights[k]):
        min(bins, key=lambda b: sum(weights[k] for k in b)).append(task)
    return [sorted(b, key=WORK.index) for b in bins]


def designs(weights):
    def plan(n, balance=True, slots=5, cores=5, gate=False):
        jobs = [PREREQ] + split(weights, n, balance) if n else [MODULES]
        return dict(jobs=jobs, slots=slots, cores=cores, gate=gate)

    result = {"serial": plan(0, slots=1, cores=1), "one": plan(1), "gate1": plan(1, gate=True)}
    for n in (2, 3, 4):
        result["count"+str(n)] = plan(n, balance=False)
        result["time"+str(n)] = plan(n)
    result.update(gate3=plan(3, gate=True), gate4=plan(4, gate=True),
                  slots2=plan(4, slots=2), slots1=plan(4, slots=1),
                  cpu2=plan(4, cores=2), cpu1=plan(4, cores=1))
    return result


CONTRASTS = [
    ("one", "time2"), ("time2", "time3"), ("time3", "time4"),
    ("count2", "time2"), ("count3", "time3"), ("count4", "time4"),
    ("one", "gate1"), ("time3", "gate3"), ("time4", "gate4"),
    ("time4", "slots2"), ("slots2", "slots1"), ("time4", "cpu2"), ("cpu2", "cpu1"),
]


def simulate(lengths, slots, cores, gate):
    """All jobs ready at zero except the optional barrier. CPU service is shared."""
    pending, active = deque(lengths), []
    if not pending or min(pending) <= 0 or min(slots, cores) < 1:
        raise ValueError("nonpositive work or capacity")
    wall = area = delay = 0
    if gate:
        wall = area = pending.popleft()
    while pending or active:
        while pending and len(active) < slots:
            active.append(pending.popleft())
        portion = min(active)
        elapsed = portion * max(1, len(active)/cores)
        wall += elapsed
        area += len(active)*elapsed
        delay += len(pending)*elapsed
        active = [x-portion for x in active if x > portion+1e-10]
    return wall, area, delay


def estimate(plan, sample, model):
    start, end, inner, cpu, times = sample
    setup = end-start-inner
    lengths = [setup + sum(times[x][1] for x in batch) for batch in plan["jobs"]]
    if model == "equal" and len(lengths) > 1:
        n = len(lengths)-1
        lengths[1:] = [sum(lengths[1:])/n] * n
    # Each model keeps the same gate. Add observed skew, slots, CPU sharing in turn.
    slots = plan["slots"] if model in ("slots", "full") else len(lengths)
    cores = plan["cores"] if model == "full" else len(lengths)
    if model == "no_setup":
        lengths = [x-setup for x in lengths]
        slots, cores = plan["slots"], plan["cores"]
    return simulate(lengths, slots, cores, plan["gate"])


def forecast():
    samples = read("calibration")["samples"]
    if len(samples) != 5 or any(list(s[-1]) != MODULES for s in samples):
        raise ValueError("different serial cohort")
    weights = {k: median(s[-1][k][1] for s in samples) for k in WORK}
    plans = designs(weights)
    preds = {}
    for method in ("equal", "skew", "slots", "full", "no_setup"):
        preds[method] = {}
        for name, plan in plans.items():
            series = [estimate(plan, s, method) for s in samples]
            preds[method][name] = [round(median(col), 6) for col in zip(*series, strict=True)]
    return dict(model="synthetic", input=digest(samples), plans=plans,
                contrasts=[list(pair) for pair in CONTRASTS], predictions=preds)
