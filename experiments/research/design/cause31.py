"""SQLite diagnosis from measured single faults. No test labels in infer()."""
from contextlib import closing
from itertools import product
from math import log
import random
import sqlite3
from statistics import median
from time import process_time_ns

SIZES = (16384, 49152)
CARDS = (8, 32, 128)
CAUSES = "RSF"
KNOWN = ["".join(c for c, on in zip(CAUSES, flags) if on)
         for flags in product([0, 1], repeat=3)]
METRICS = ("cpu", "vm", "calls")


def compose(ref, mask):
    base = ref[""]
    factor = ref["R"]["calls"]/base["calls"] if "R" in mask else 1
    return {m: max(1, base[m] + sum(ref[c][m]-base[m] for c in "SF" if c in mask))*factor
            for m in METRICS}


def infer(ref, measured, metrics=METRICS):
    # Counterfactual profiles formed without observing any joint fault in ref.
    models = {mask: compose(ref, mask) for mask in KNOWN}
    def loss(mask):
        return sum(log(measured[m]/models[mask][m])**2 for m in metrics)
    mask = min(KNOWN, key=lambda k: (loss(k), len(k)))
    restored = {c: models[mask.replace(c, "")]["cpu"] for c in mask}
    return dict(mask=mask, first=min(restored, key=restored.get, default=""),
                expected_ns=round(models[mask]["cpu"]), loss=round(loss(mask), 6))


def workload(db, mode):
    amount = "convert(price)" if "F" in mode else "price"
    key = "owner+0" if "S" in mode else "owner"
    query = f"SELECT sum({amount}) FROM sale WHERE {key}=?"
    answers = []
    for owner in (0, 1, 2):
        for _ in range(3 if "R" in mode else 1):
            if mode == "U":
                cursor = db.execute("SELECT price FROM sale WHERE owner=?", (owner,))
                value = sum(row[0] for row in cursor)
            else:
                value = db.execute(query, (owner,)).fetchone()[0]
        answers.append(value)
    return answers


def observe(n, card, seed, modes, invoke=workload):
    rng = random.Random(seed+n+card)
    data = [(i % card, rng.randrange(100000)) for i in range(n)]
    rng.shuffle(data)
    expected = [sum(v for k,v in data if k == i) for i in (0, 1, 2)]
    def run(db, mode):
        start = process_time_ns()
        result = invoke(db, mode)
        elapsed = process_time_ns()-start
        if result != expected:
            raise ValueError("sales totals changed")
        return elapsed
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE sale(owner, price)")
        db.executemany("INSERT INTO sale VALUES(?,?)", data)
        db.execute("CREATE INDEX lookup ON sale(owner,price)")
        db.create_function("convert", 1, lambda x: int(str(x)))
        samples = {k: [] for k in modes}
        for i in range(6):
            for k in rng.sample(modes, len(modes)):
                elapsed = run(db, k)
                if i:
                    samples[k].append(elapsed)
        out = {}
        for k in modes:
            events, calls = [], []
            db.set_progress_handler(lambda: events.append(1), 100)
            db.set_trace_callback(lambda _: calls.append(1))
            run(db, k)
            db.set_trace_callback(None)
            db.set_progress_handler(None, 0)
            out[k] = dict(cpu=median(samples[k]), ns=samples[k], calls=len(calls), vm=len(events)*100)
        return out


def diagnose(ref, target):
    return {"time": infer(ref, target, ("cpu",)), "detail": infer(ref, target)}


def experiment():
    groups = []
    for n, card in product(SIZES, CARDS):
        ref = observe(n, card, 3100, ["", *CAUSES])
        labels = random.Random(n+card).sample(KNOWN+["U"], len(KNOWN)+1)
        measured = observe(n, card, 3110, labels)
        blind = [measured[k] for k in labels]
        calls = [diagnose(ref, t) for t in blind]
        groups.append(dict(n=n, card=card, ref=ref, blind=blind, diagnosis=calls, labels=labels))
    return dict(version=sqlite3.sqlite_version, groups=groups)


def intervene():
    return dict(version=sqlite3.sqlite_version,
                groups=[observe(n, card, 3120, KNOWN+["U"]) for n,card in product(SIZES, CARDS)])
