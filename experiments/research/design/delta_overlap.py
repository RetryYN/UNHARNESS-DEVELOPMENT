"""Fresh allocations. Learn a fraction of work outside the longest branch."""
from random import Random
from statistics import median

from delta_work import SYSTEMS, load, signature, WIDTHS
from delta_model import allocate, POLICIES, PAIRS

DIRECT = [["serial", f"long{n}"] for n in WIDTHS]
INDEX = list(range(-5,13))


def predict_system(system, previous, measured, pre):
    old = previous["weights_ms"]
    old_sum = sum(old.values())
    fraction = {1:0}
    for n in WIDTHS:
        keys = [f"{p}{n}" for p in POLICIES]
        def residual(k):
            raw = previous["times_ms"][k]["raw"]
            return (measured[k]-raw)/(old_sum-raw)
        fraction[n] = min(1, max(0, median(residual(k) for k in keys)))
    # The five probe inputs are the same size. Only use single-job samples.
    probe = median(s["probes"]["1"][0][0][2]/1e6 for s in pre["samples"])
    ids = INDEX.copy()
    Random(1200+SYSTEMS.index(system)).shuffle(ids)
    w = {i:old[str(k)] if k>=0 else probe for i,k in enumerate(ids)}
    plans = {"serial":[ids]}
    times = {"serial":dict(raw=sum(w.values()), overlap=sum(w.values()))}
    for n in WIDTHS:
        for policy in POLICIES:
            k = f"{policy}{n}"
            groups = allocate(w, n, policy)
            plans[k] = [[ids[i] for i in group] for group in groups]
            longest = max(sum(w[i] for i in group) for group in groups)
            times[k] = dict(raw=longest, overlap=longest+fraction[n]*(sum(w.values())-longest))
    return dict(fraction={str(i):v for i,v in fraction.items()}, plans=plans, times_ms=times)


def predict():
    previous, measured, pre = (load(n)["systems"] for n in ("forecast.json","results.json","serial.json"))
    return dict(hashes={"inputs": signature([previous, measured, pre])}, direct=DIRECT, changes=PAIRS,
                systems={k:predict_system(k, previous[k], measured[k]["actual_ms"], pre[k])
                         for k in SYSTEMS})
