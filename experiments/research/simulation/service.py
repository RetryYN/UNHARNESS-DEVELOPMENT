"""Local service with imposed capacities. Durations use measured monotonic time.

Each 180-ID burst is one in-memory frame. The net budget controls dequeue
after decoding. SQL stamps mark statement execution.
"""
from collections import deque
from contextlib import closing
import math
import sqlite3
import struct
from time import monotonic_ns, sleep


def run(net, db, period, batch, tick_ms=5):
    if any(type(v) is not int or v <= 0 for v in (net, db, period, batch)):
        raise ValueError("positive integer capacities and period required")
    if not math.isfinite(tick_ms) or tick_ms < 1e-6:
        raise ValueError("tick must be at least one nanosecond")
    interval = round(tick_ms * 1_000_000)
    frame = struct.Struct("!180H")
    arrived, served = {}, {}
    incoming, ready, active = deque(), deque(), deque()
    expected = [i for i in range(1080) if i % 9 >= 7]
    lag = 0

    with closing(sqlite3.connect(":memory:", timeout=0, isolation_level=None)) as store:
        store.create_function("stamp", 0, monotonic_ns)
        store.execute("CREATE TABLE items(id INTEGER PRIMARY KEY)")
        store.executemany("INSERT INTO items VALUES (?)", ((i,) for i in range(1080)))
        store.execute("CREATE TABLE jobs(id INTEGER PRIMARY KEY, copied INTEGER NOT NULL, done INTEGER)")
        count = "SELECT count(*) FROM jobs WHERE done IS NULL"

        start = monotonic_ns()
        for t in range(240):
            deadline = start + t * interval
            pause = deadline - monotonic_ns()
            if pause > 0:
                sleep(pause / 1e9)
            lag = max(lag, monotonic_ns() - deadline)
            if t < 120 and t % 20 == 0:
                first = t // 20 * 180
                ids = tuple(range(first, first + 180))
                payload = frame.pack(*ids)
                sent = monotonic_ns()
                received = frame.unpack(payload)
                if received != ids:
                    raise RuntimeError("burst mismatch")
                arrived.update(dict.fromkeys(received, sent))
                incoming.extend(received)
            for _ in range(min(net, len(incoming))):
                ready.append(incoming.popleft())

            # A scheduled dispatch reserves only writes that already exist.
            if t % period == 0 and not active:
                active.extend(row[0] for row in store.execute(
                    "SELECT id FROM jobs WHERE done IS NULL ORDER BY id LIMIT ?", (batch,)))
            used = min(db, len(active))
            for _ in range(used):
                changed = store.execute("UPDATE jobs SET done=stamp() WHERE id=? AND done IS NULL",
                                        (active.popleft(),))
                if changed.rowcount != 1:
                    raise RuntimeError("missing or repeated job")
            for _ in range(min(db - used, len(ready))):
                key = ready.popleft()
                if key % 9 < 7:
                    row = store.execute("SELECT id,stamp() FROM items WHERE id=?", (key,)).fetchone()
                    if not row or row[0] != key:
                        raise RuntimeError("read mismatch")
                    served[key] = row[1]
                else:
                    if store.execute(count).fetchone()[0] >= 200:
                        raise RuntimeError("write refused at stock limit, incomplete cohort")
                    store.execute("INSERT INTO jobs(id,copied) VALUES (?,stamp())", (key,))
            if t == 119:
                pending_front = len(incoming) + len(ready)
                pending_jobs = store.execute(count).fetchone()[0]
            lag = max(lag, monotonic_ns() - deadline - interval)
            if t >= 119 and not incoming and not ready and not store.execute(count).fetchone()[0]:
                break
        rows = store.execute("SELECT id,copied,done FROM jobs ORDER BY id").fetchall()
    if [r[0] for r in rows] != expected or any(done is None or done < copied for _,copied,done in rows):
        raise RuntimeError("incomplete write or job cohort after 240 ticks")
    served.update((key,copied) for key,copied,_ in rows)
    if sorted(arrived) != list(range(1080)) or served.keys() != arrived.keys() or any(
            served[k] < arrived[k] for k in arrived):
        raise RuntimeError("foreground mismatch")
    return dict(front_ms=[(served[k] - arrived[k])/1e6 for k in range(1080)],
                job_ms=[(done - copied)/1e6 for _,copied,done in rows],
                write_ms=[(done - arrived[key])/1e6 for key,_,done in rows],
                pending_jobs=pending_jobs, pending_front=pending_front, rejected=0, max_lag_ms=lag/1e6)
