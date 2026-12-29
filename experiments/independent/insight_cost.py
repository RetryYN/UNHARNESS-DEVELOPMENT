"""Replay only the completed SQLite writes. Excludes clocks, scheduler, network and model calls."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import process_time_ns


def measure(path, batches, count=15552):
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=NORMAL")
        db.execute("CREATE TABLE records(id INTEGER PRIMARY KEY, done INTEGER DEFAULT 0)")
        with db:
            db.executemany("INSERT INTO records(id) VALUES(?)", [(i,) for i in range(count)])
        position = 0
        start = process_time_ns()
        for n in batches:
            with db:
                db.execute("UPDATE records SET done=1 WHERE id>=? AND id<?", (position, position+n))
            position += n
        cost = process_time_ns() - start
        if db.execute("SELECT sum(done) FROM records").fetchone()[0] != position or position != count:
            raise ValueError("incomplete update")
        return cost / 1e6


def study(adaptive=False, pressure=False):
    script = Path(__file__).with_name("insight_adaptive.mjs" if adaptive else "insight_probe.mjs")
    if pressure and not adaptive:
        raise ValueError("use --adaptive with --pressure")
    args = ["--pressure"] if pressure else []
    orders = json.loads(subprocess.check_output(["node", script, "--batches", *args]))
    repetitions, count = (43, 360) if pressure else (1, 15552)
    if any(sum(order) != count for order in orders.values()):
        raise ValueError("unequal workload")
    rounds = 20 if adaptive else 12
    labels = list(orders)
    samples = {k: [] for k in labels}
    # Rotate the first runner, discard warmup, use a fresh, identically seeded DB every time.
    for i in range(-1, rounds):
        k = i % len(labels)
        for key in labels[k:]+labels[:k]:
            with TemporaryDirectory() as tmp:
                cost = measure(Path(tmp)/"sample.sqlite", orders[key]*repetitions, count*repetitions)
            if i >= 0:
                samples[key].append(cost)
    return {key: dict(commits=len(orders[key])*repetitions, median_cpu_ms=round(median(x), 2),
                      low=round(min(x), 2), high=round(max(x), 2)) for key,x in samples.items()}


if __name__ == "__main__":
    adaptive, pressure = "--adaptive" in sys.argv, "--pressure" in sys.argv
    print(json.dumps(dict(sqlite=sqlite3.sqlite_version, rounds=20 if adaptive else 12,
                          results=study(adaptive, pressure)), indent=2))
