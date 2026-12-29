"""Measure CPU times with the same inputs in five orders. Does not train on trials."""
from itertools import permutations, product
from random import Random
from statistics import median
from time import process_time_ns

from pathlib import Path
import sys

_RESEARCH = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_RESEARCH / "design"))
sys.path.insert(0, str(_RESEARCH / "lean45/minimum"))
import cost
import runner40
import tasks40
import targets

HERE = Path(__file__).resolve().parent
SETS = ((121,239,463,839,1123,1667,2251,3347), (109,227,443,821,1097,1637,2213,3299))
TASKS = "ABCDEFGH"
WIDTHS = (1,2,4,6,12,24,48,96,128)
BASE = 4
OTHERS = tuple(w for w in WIDTHS if w!=BASE)
ARMS = ("spread","group","cycle","blocks","abba")
ORDERS = tuple(permutations(range(3)))


def adapter(s):
    return runner40 if s in "ABCD" else tasks40 if s in "EF" else targets


def forecast(samples):
    rows = {}
    for s in TASKS:
        series = dict(zip(cost.POINTS,samples[s],strict=True))
        fit = cost.calibrate(lambda n,w:median(series[n,w]))
        rows[s] = [[round(cost.predict(fit,n,w),4) for w in WIDTHS]
                   for loads in SETS for n in loads]
    return rows


def lock():
    samples = {s:[adapter(s).measure(s,n,w,7) for n,w in cost.POINTS] for s in TASKS}
    return dict(calibration=samples,forecast=forecast(samples),python=list(sys.version_info[:3]))


def layout(arm,seed,reverse):
    """Return an order of indices into each arm's stored rows."""
    rng = Random(seed)
    size = 9 if arm in ("cycle","group") else 8
    order = rng.sample(range(size),size)
    if arm=="group":
        return [i for i in order for _ in range(7)]
    if arm=="cycle":
        return order + [i for _ in range(6) for i in rng.sample(range(size),size)]
    if arm not in ("blocks","abba"):
        raise ValueError(arm)
    pattern = (0,0,0,0,1,1,1,1) if arm=="blocks" else (0,1,1,0,1,0,0,1)
    return [2*i+(d^reverse^(i%2)) for i in order for d in pattern]


def run(set_id,r,cycle_loads=None):
    jobs = list(product(TASKS,SETS[set_id] if cycle_loads is None else cycle_loads))
    data = [adapter(s).fixture(s,n) for s,n in jobs]
    def measure(j,w):
        fn,k,*_ = adapter(jobs[j][0]).TASKS[jobs[j][0]]
        inputs,expected = data[j]
        start = process_time_ns()
        output = [fn(inputs,w) for _ in range(k)]
        ns = process_time_ns()-start
        if ns<=0 or any(v!=expected for v in output):
            raise ValueError("invalid measurement or output")
        return ns

    seed = 53000 + 1000*set_id + 100*r
    out = {a:[[] for _ in jobs] for a in ARMS}
    for phase in (ORDERS[r] if cycle_loads is None else (1,)):
        rng = Random(seed+phase)
        # Each phase preheats once on all 9 widths, in fixed input order.
        for j in range(len(jobs)):
            for w in WIDTHS:
                measure(j,w)
        if phase==0:
            work = list(product(range(len(jobs)),range(9)))
            rng.shuffle(work)
            out["spread"] = [[None]*9 for _ in jobs]
            for j,i in work:
                out["spread"][j][i] = [measure(j,WIDTHS[i]) for _ in range(7)]
            continue
        arms = ("group","cycle") if phase==1 else ("blocks","abba")
        if cycle_loads is not None:
            arms = ("cycle",)
        widths = WIDTHS if phase==1 else tuple(v for w in OTHERS for v in (BASE,w))
        for j in rng.sample(range(len(jobs)),len(jobs)):
            # Balance both arm order and first width within a pair.
            for arm in (arms[::-1] if (j+r)%2 else arms):
                times = [[] for _ in widths]
                for i in layout(arm,seed+j,(j//2+r)%2):
                    times[i].append(measure(j,widths[i]))
                out[arm][j] = times
    if cycle_loads is not None:
        return out["cycle"]
    return dict(panel=set_id,repeat=r,python=list(sys.version_info[:3]),ns=out)
