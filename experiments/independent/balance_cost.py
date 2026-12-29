"""CPU of the same durable updates, including work after the deadline."""
import json
from pathlib import Path
from statistics import median
import sqlite3
import subprocess
from tempfile import TemporaryDirectory

from insight_cost import measure


def profile(orders):
    count = sum(orders["fixed"])
    if not count or any(sum(batches) != count for batches in orders.values()):
        raise ValueError("unequal workload")
    names = list(orders)
    rounds = 2 * len(names)
    times = {key: [] for key in names}
    for i in range(-1, rounds):
        first = i % len(names)
        for name in names[first:] + names[:first]:
            with TemporaryDirectory() as tmp:
                cpu = measure(Path(tmp)/"bench.sqlite", orders[name], count)
            if i >= 0:
                times[name].append(cpu)
    return dict(updates=count, rounds=rounds, ms={
        k: dict(commits=len(orders[k]), median=round(median(v), 3),
                low=round(min(v), 3), high=round(max(v), 3))
        for k, v in times.items()
    })


if __name__ == "__main__":
    script = Path(__file__).with_name("insight_balance.mjs")
    data = json.loads(subprocess.check_output(["node", script, "--batches"]))
    print(json.dumps(dict(sqlite=sqlite3.sqlite_version,
                          results={k: profile(v) for k,v in data.items()}), indent=2))
