"""SQLite serial_lab extension. Separate the pre-measurement and candidate phases."""
from contextlib import closing
from math import log2, isfinite
import platform
from random import Random
import sqlite3
from statistics import median
from time import perf_counter_ns

PLANS = ("keep", "C", "I", "V", "CI", "CV")
LOADS = [(4, 4), (10, 10), (16, 2), (16, 16), (32, 4),
         (32, 13), (56, 12), (56, 56), (88, 27), (192, 96)]
CASES = {f"{n}-{q}-{u}": (n, q, u)
         for n in (14000, 39000) for q, u in LOADS}
METHODS = ("add", "overlap")


def check(ok):
    if not ok:
        raise ValueError("unexpected workload, prediction, output or recording")


def prior(old):
    return {p: {k: c[k] for k in ("build", "read")}
            for p, c in zip(("I", "V"), old["coefficients"]["S"], strict=True)}


def forecast(before, baseline):
    cost = prior(baseline)
    check(before.keys() == CASES.keys())
    rows = {}
    for key, (n, q, u) in CASES.items():
        sample = before[key]
        check(len(sample) == 7 and all(isfinite(x) and x > 0 for x in sample))
        base = median(sample) / 1e6
        common = dict(keep=0.0, C=base * (1 - u/q))
        add, overlap, raw = {}, {}, {}
        for p, c in cost.items():
            build, unit = c["build"] * n * log2(n), c["read"] * n
            common[p] = base - build - unit * q
            raw["C"+p] = common["C"] + common[p]
            add["C"+p] = min(base, raw["C"+p])
            overlap["C"+p] = base - build - unit * u
        row = dict(base_ms=base, raw_add_ms=raw)
        for m, gains in zip(METHODS, (add, overlap)):
            gains = {**common, **gains}
            best = max(PLANS, key=gains.get)
            row[m] = dict(ms=gains, pick=best if gains[best] >= .05*base else "keep")
        rows[key] = row
    return dict(prior=cost, rows=rows)


def fixture(db, key):
    n, q, u = CASES[key]
    rng = Random("mix23:"+key)
    groups = rng.sample(range(100), u)
    queries = [groups[i % u] for i in range(q)]
    rng.shuffle(queries)
    values = [(i % 100, rng.randrange(8191)) for i in range(n)]
    rng.shuffle(values)
    totals = [0] * 100
    for group, value in values:
        totals[group] += value
    expected = [totals[g] for g in queries]
    db.execute("CREATE TABLE t(g INTEGER,v INTEGER)")
    db.executemany("INSERT INTO t VALUES (?,?)", values)
    db.commit()

    def timed(p):
        check(p in PLANS)
        db.execute("BEGIN")
        start = perf_counter_ns()
        if "I" in p:
            db.execute("CREATE INDEX ix ON t(g)")
        if "V" in p:
            db.execute("CREATE INDEX ix ON t(g,v)")
        result = []
        cache = {} if "C" in p else None
        for g in queries:
            if cache is not None and g in cache:
                v = cache[g]
            else:
                v = db.execute("SELECT sum(v) FROM t WHERE g=?", (g,)).fetchone()[0]
                if cache is not None:
                    cache[g] = v
            result.append(v)
        elapsed = perf_counter_ns() - start
        db.rollback()
        check(result == expected)
        check(not db.execute("PRAGMA index_list(t)").fetchall())
        return elapsed
    return timed


def prepare(baseline):
    before = {}
    for key in CASES:
        with closing(sqlite3.connect(":memory:")) as db:
            measure = fixture(db, key)
            before[key] = [measure("keep") for _ in range(7)]
    return dict(python=platform.python_version(), sqlite=sqlite3.sqlite_version,
                before_ns=before, predictions=forecast(before, baseline))


def frozen(old, baseline):
    check(old["predictions"] == forecast(old["before_ns"], baseline))
    return old


def orders(key):
    rng = Random("mix23:order:"+key)
    for _ in range(9):
        yield rng.sample(PLANS, len(PLANS))


def run(old, baseline):
    old = frozen(old, baseline)
    check((old["python"], old["sqlite"]) == (platform.python_version(), sqlite3.sqlite_version))
    trials = {}
    for key in CASES:
        with closing(sqlite3.connect(":memory:")) as db:
            measure = fixture(db, key)
            trials[key] = [[[p, measure(p)] for p in order] for order in orders(key)]
    return trials
