"""Second experiment. Fit on the first 90 runs. Hold out entire new partitions."""
from random import Random
from statistics import median

from replay_lab import MODULES, read, digest
from replay_model import estimate

WIDTHS = (2, 3, 4, 5)
POLICIES = ("chunk", "round", "long")
BLOCKS = 5


def groups(weights, n, policy):
    bins = [[] for _ in range(n)]
    if policy == "long":
        for task in sorted(MODULES, key=lambda k: -weights[k]):
            min(bins, key=lambda b: sum(weights[k] for k in b)).append(task)
    elif policy in ("round", "chunk"):
        for i, task in enumerate(MODULES):
            bins[i % n if policy == "round" else i*n//len(MODULES)].append(task)
    else:
        raise ValueError("unknown allocation")
    return [sorted(batch, key=MODULES.index) for batch in bins]


def order(plans):
    rng = Random(122311)
    for block in range(BLOCKS):
        keys = list(plans)
        rng.shuffle(keys)
        for key in keys:
            yield block, key


def fingerprint(groups):
    return tuple(sorted(tuple(g) for g in groups))


def predict():
    old = read("lab-forecast")
    old_times = read("lab-results")["medians"]
    fixed = read("calibration")["samples"]
    w = {k:median(s[-1][k][1] for s in fixed) for k in MODULES}
    seen = {fingerprint(p["jobs"]) for p in old["plans"].values()}
    plans, factors, raw, corrected = {}, {}, {}, {}
    for n in WIDTHS:
        refs = ["one"] if n == 2 else [f"count{n-1}", f"time{n-1}"]
        ratio = factors[str(n)] = [
            median(old_times[k][i] / old["predictions"]["full"][k][i] for k in refs)
            for i in (0, 1)]
        for policy in POLICIES:
            k = f"{policy}{n}"
            jobs = groups(w, n, policy)
            if fingerprint(jobs) in seen:
                raise ValueError("previously measured partition")
            seen.add(fingerprint(jobs))
            plan = plans[k] = dict(jobs=jobs, slots=5, cores=5, gate=False)
            base = [estimate(plan, s, "full") for s in fixed]
            raw[k] = [median(s[i] for s in base) for i in (0,1)]
            corrected[k] = [t*m for t,m in zip(raw[k], ratio)]
    pairs = [[f"{p}{n}", f"long{n}"] for n in WIDTHS for p in ("chunk", "round")]
    pairs += [[f"{p}{n}", f"{p}{n+1}"] for p in POLICIES for n in WIDTHS[:-1]]
    return dict(hashes={"inputs": digest([old, old_times, fixed])}, factors=factors, plans=plans,
                pairs=pairs, raw=raw, corrected=corrected)
