"""Isolated FIFO slot experiment. Times are ms from a simulated first failure."""
import random
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from math import ceil, isfinite
from statistics import mean
from threading import Barrier, Condition
from time import monotonic_ns, sleep
from typing import NamedTuple

DEADLINE = 13
NOMINAL = (22, 12)


class Snapshot(NamedTuple):
    capacity: int
    ahead: int
    free: int
    request_ms: float


def estimate(state, hold, service, omit=None):
    """Simultaneous first wave, equal subsequent services, no later overtaking."""
    capacity, ahead, free, elapsed = state
    if free and omit != "no_free":
        return 0
    waves = 0 if omit == "no_queue" else ahead // capacity
    assumed = {"no_time": 0, "typical_time": 8}.get(omit, elapsed)
    return max(0, hold - assumed) + waves * service


def observe(capacity, load, hold, service, delay):
    """Real workers consume the deque. No forecast enters the receiver."""
    busy = min(load, capacity)
    queue = deque(range(busy, load))
    lock = Condition()
    start = []
    ready = Barrier(capacity + 1, action=lambda: start.append(monotonic_ns()), timeout=5)
    submitted = False
    claimed = []

    def worker(occupied):
        nonlocal busy
        ready.wait()
        if occupied:
            sleep(hold / 1000)
        while True:
            with lock:
                busy -= occupied
                if not lock.wait_for(lambda: queue or submitted, timeout=5):
                    raise TimeoutError("missing retry")
                if not queue:
                    return
                item = queue.popleft()
                if item == load:
                    claimed.append(monotonic_ns())
                    return
                busy += 1
                occupied = True
            sleep(service / 1000)

    with ThreadPoolExecutor(max_workers=capacity) as pool:
        workers = [pool.submit(worker, i < busy) for i in range(capacity)]
        ready.wait()
        origin, = start
        sleep(delay / 1000)
        with lock:
            ahead, free = len(queue), capacity - busy
            request = monotonic_ns()
            queue.append(load)
            submitted = True
            lock.notify_all()
        for task in workers:
            task.result()
    claim, = claimed
    return [capacity, load, hold, service, delay, ahead, free,
            (request - origin) / 1e6, (claim - origin) / 1e6]


def score(rows):
    predictions = {}
    actual = []
    for cap, load, hold, service, delay, ahead, free, request, claim in rows:
        if not (0 <= request <= claim and isfinite(claim) and cap > 0
                and 0 <= ahead <= load and 0 <= free <= cap):
            raise ValueError("invalid observation")
        state = Snapshot(cap, ahead, free, request)
        actual.append(claim - request)
        predictions.setdefault("immediate", []).append(0)
        for mode, times in (("planned", (hold, service)), ("nominal", NOMINAL)):
            for omit in (None, "no_free", "no_queue", "no_time", "typical_time"):
                name = mode if not omit else mode + "_" + omit
                predictions.setdefault(name, []).append(estimate(state, *times, omit))
    result = {}
    for name, values in predictions.items():
        errors = sorted(abs(p - a) for p, a in zip(values, actual))
        fp = sum(p <= DEADLINE < a for p, a in zip(values, actual))
        fn = sum(a <= DEADLINE < p for p, a in zip(values, actual))
        result[name] = dict(n=len(rows), mae_ms=round(mean(errors), 3),
                            p95_ms=round(errors[ceil(len(errors) * .95) - 1], 3),
                            hit=len(rows) - fp - fn, false_ready=fp, missed=fn)
    return result


def cases():
    plans = [(c, load, hold, service, delay) for c in (2, 4)
             for load in (0, c - 1, c, c + 1, 2 * c, 3 * c, 7)
             for hold, service in ((16, 9), NOMINAL, (28, 15))
             for delay in (2, 8, 13)]
    random.Random(12).shuffle(plans)
    return plans
