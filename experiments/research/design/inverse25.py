"""SQLite inverse design from five single-index probes. No third-party dependencies."""
from contextlib import closing
from itertools import product
import random
import sqlite3
import statistics
from time import process_time_ns


PILOT = 32768
SIZES = (65536, 131072)
DESIGNS = [a+b or "-" for a, b in product(("", "a", "A"), ("", "b", "B"))]
PROFILES = {"owner": (9, 1, 128), "region": (1, 9, 128), "ingest": (5, 5, 1024)}
# CPU budget in ms per batch and maximum extra bytes per initial row
LIMITS = [(7, 16), (4, 22), (4, 36), (2, 26), (1, 36), (0.6, 36)]
INSERT = "INSERT INTO sale VALUES (?,?,?)"


def rows(n, seed):
    rng = random.Random(seed)
    return [(rng.randrange(401), rng.randrange(31), rng.randrange(100000)) for _ in range(n)]


def setup(db, data, design):
    if design not in DESIGNS:
        raise ValueError("unknown design")
    db.execute("CREATE TABLE sale(a,b,price)")
    db.executemany(INSERT, data)
    db.commit()
    pages = lambda: db.execute("PRAGMA page_count").fetchone()[0]
    before = pages()
    for key in design.strip("-"):
        column = key.lower()
        suffix = ",price" if key.isupper() else ""
        db.execute(f"CREATE INDEX idx_{column} ON sale({column}{suffix})")
    return (pages()-before)*db.execute("PRAGMA page_size").fetchone()[0]/len(data)


def bench(db, workload, writes):
    na, nb, count = workload
    answers, times = [], []
    for step in range(6):
        result = []
        start = process_time_ns()
        for key, num, card in (("a", na, 401), ("b", nb, 31)):
            for i in range(num):
                query = f"SELECT sum(price) FROM sale WHERE {key}=?"
                result.append(db.execute(query, ((step*47 + i*13) % card,)).fetchone()[0])
        if count:
            db.executemany(INSERT, writes[:count])
        elapsed = (process_time_ns()-start)/1e6
        if count:
            db.rollback()
        if step:
            times.append(elapsed)
        answers.extend(result)
    return times, answers


def measure(n, pilot):
    probes = {"read_a": (16, 0, 0), "read_b": (0, 16, 0), "insert": (0, 0, 1024)}
    data, writes = rows(n, n), rows(1024, n+1)
    records, check = {}, {}
    designs = [d for d in DESIGNS if not pilot or len(d) == 1]
    random.Random(n).shuffle(designs)
    for d in designs:
        with closing(sqlite3.connect(":memory:")) as db:
            record = {"extra": setup(db, data, d)}
            for name, workload in (probes if pilot else PROFILES).items():
                record[name], answers = bench(db, workload, writes)
                if answers != check.setdefault(name, answers):
                    raise ValueError("inconsistent query results")
            records[d] = record
    return records


def estimate(pilot, n, profile):
    na, nb, writes = PROFILES[profile]
    med = lambda d, k: statistics.median(pilot[d][k])
    prediction = {}
    for d in DESIGNS:
        a = next((key for key in d if key.lower() == "a"), "-")
        b = next((key for key in d if key.lower() == "b"), "-")
        read = (na*med(a, "read_a") + nb*med(b, "read_b")) * n/PILOT/16
        insert = (med(a, "insert")+med(b, "insert")-med("-", "insert")) * writes/1024
        # Approximate change of the stored rowid width above 32767.
        extra = sum(pilot[key]["extra"] + 1-PILOT/n for key in d.strip("-"))
        prediction[d] = {"ms": round(read+insert, 6), "extra": extra}
    return prediction


def minimum(costs, limits, priority):
    """Filter on all limits first. Keep the measurement units on separate axes."""
    feasible = [k for k,v in costs.items()
                if all(v[axis] is not None and v[axis] <= bound for axis,bound in limits.items())]
    return min(feasible, key=lambda k: (*[costs[k][a] for a in priority], k), default=None)


def choose(costs, ms, extra):
    return minimum(costs, {"ms":ms, "extra":extra}, ("extra","ms"))


def forecast(pilot):
    predictions = {}
    for n, p in product(SIZES, PROFILES):
        costs = estimate(pilot, n, p)
        predictions[f"{n}/{p}"] = {"costs": costs, "plans": [choose(costs, *t) for t in LIMITS]}
    return {"limits": LIMITS, "pilot": pilot, "predictions": predictions}
