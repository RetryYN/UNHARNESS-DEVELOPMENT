"""Measure one in-process reservation with a real contender on another thread."""
from concurrent.futures import Future, ThreadPoolExecutor
from threading import Lock
from time import monotonic_ns, sleep


def observe(plan):
    """Times in ms from B's first attempt. Only an expired acquisition can retry."""
    if set(plan) != {"hold_ms", "timeout_ms", "pause_ms", "retries", "shared"}:
        raise ValueError("expected an operation sheet only")
    owner = Lock()
    contender = owner if plan["shared"] else Lock()
    timeout = plan["timeout_ms"] / 1000
    pause = plan["pause_ms"] / 1000
    started = Future()
    rows = []

    def request():
        attempts = []
        origin = monotonic_ns()
        started.set_result(origin)
        for index in range(plan["retries"] + 1):
            if index and pause:
                sleep(pause)
            start = monotonic_ns() if index else origin
            ok = contender.acquire(timeout=timeout)
            try:
                end = monotonic_ns()
                if ok:
                    rows.append("B")
            finally:
                if ok:
                    contender.release()
            attempts.append({"start_ms": (start - origin) / 1e6,
                             "end_ms": (end - origin) / 1e6, "ok": ok})
            if ok:
                break
        return attempts

    # A owns the slot before B starts. Measure the actual release independently
    # of the requested delay and exclude thread startup from the hold interval.
    with ThreadPoolExecutor(max_workers=1) as worker:
        with owner:
            pending = worker.submit(request)
            origin = started.result()
            remaining = origin + plan["hold_ms"] * 1_000_000 - monotonic_ns()
            if remaining > 0:
                sleep(remaining / 1e9)
            rows.append("A")
        released = monotonic_ns()
        attempts = pending.result()
    return {"release_ms": (released - origin) / 1e6, "attempts": attempts, "rows": sorted(rows)}
