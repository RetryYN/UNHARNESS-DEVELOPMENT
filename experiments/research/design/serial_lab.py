"""Deterministic cost curves for synthetic single-worker inputs. Times are in ns."""
from contextlib import contextmanager
from random import Random

# Per system: 4 coefficient fits, 9 interval calibration, 8 target workloads.
SETS = {
    "S": ([(24000,6),(48000,20),(60000,50),(84000,80)],
          [(30000,5),(40000,10),(50000,14),(60000,23),(70000,31),
           (80000,55),(86000,75),(65000,9),(38000,60)],
          [(27000,4),(36000,8),(45000,12),(54000,18),(63000,26),(72000,44),(81000,65),(90000,90)]),
    "J": ([(2000,5),(3400,12),(4400,18),(6200,28)],
          [(2200,4),(2800,7),(3200,10),(3700,13),(4100,16),
           (4900,19),(5300,23),(5800,27),(6000,29)],
          [(2400,3),(3100,6),(3900,8),(4500,9),(4800,14),(5200,21),(5600,25),(6400,30)]),
    "G": ([(16,8),(32,48),(48,192),(64,400)],
          [(15,16),(22,32),(31,8),(37,72),(44,96),(48,224),(53,320),(62,480),(71,416)],
          [(19,4),(26,16),(33,32),(41,64),(49,128),(58,256),(67,384),(77,512)]),
    "N": ([(30,8),(64,48),(90,112),(128,288)],
          [(20,8),(34,24),(54,40),(70,96),(84,80),(102,160),(112,224),(122,320),(140,352)],
          [(24,4),(42,16),(60,32),(78,64),(96,128),(114,192),(132,256),(150,384)])
}
PHASES = ("fit","band","test")
LABELS = ("keep","a","b")


def load(name):
    from serial_predict import examples, decode, predict
    if name == "pilot.json":
        return prepare()
    if name == "design.json":
        return examples()
    if name == "inferred.json":
        return decode(examples())
    if name == "briefs.json":
        return {key: f"{n} x {k}" for key, (n,k) in cases("test").items()}
    if name == "forecast.json":
        return predict()
    if name == "runs.json":
        return collect("test", 9)
    if name in ("field-forecast.json", "field-runs.json"):
        from serial_field import run
        return run(name == "field-forecast.json")
    raise ValueError("unknown synthetic input")


def env():
    return {"workload": "synthetic"}


def cases(phase):
    return {s+str(i):pair for s,groups in SETS.items()
            for i,pair in enumerate(groups[PHASES.index(phase)],1)}


def plans(system,n,k):
    return {"S":[None,"g","g,v"],"J":[0,8,24],"G":[1,4,min(32,max(8,n//2))],
            "N":["fresh","reuse","small"]}[system]


def ensure(ok):
    if not ok:
        raise ValueError("fixture or result mismatch")


def order(name,phase,repeats,sizes):
    rng = Random(f"nonparallel-v1-{name}-{phase}")
    for _ in range(repeats):
        ids = list(range(sizes))
        rng.shuffle(ids)
        yield ids


@contextmanager
def fixture(key, phase, n, k):
    """Mixed cost curves for calibration, interval estimation and evaluation."""
    from math import ceil, log2
    system = key[0]
    def measure(choice):
        i = plans(system, n, k).index(choice)
        if system == "S":
            build = n * (1 if not i else round(log2(n) * (3+i)))
            return build + n*k*(4 if i == 0 else 3-i), build
        if system == "J":
            per_item = 60 if not i else 10+i if k <= choice else 65+i
            return n*per_item, 0
        if system == "G":
            return ceil(n/choice)*6000 + n*k*5, 0
        return 9000 + 6*n*k + (n*3000, 3000, n*24)[i], 0
    yield measure


def collect(phase,repeats,baseline=False):
    out = {}
    names = list(cases(phase))
    Random(6621).shuffle(names)
    for key in names:
        n,k = cases(phase)[key]
        choices = plans(key[0],n,k)[:1 if baseline else 3]
        trials = []
        with fixture(key,phase,n,k) as run:
            for ids in order(key,phase,repeats,len(choices)):
                trials.append([[i,*run(choices[i])] for i in ids])
        out[key] = trials
    return out


def validate(data,phase,repeats,baseline=False):
    ensure(data.keys() == cases(phase).keys())
    for key,trials in data.items():
        schedule = order(key,phase,repeats,1 if baseline else 3)
        for expected,row in zip(schedule,trials,strict=True):
            ensure([a for a,b,c in row] == expected)
            for i,ns,build in row:
                ensure(type(ns) is int and type(build) is int and 0 <= build < ns)
                ensure((build > 0) == key.startswith("S"))


def prepare():
    out = dict(environment=env())
    for phase in ("fit","band"):
        out[phase] = collect(phase,5)
    out["before"] = collect("test",5,True)
    return out
