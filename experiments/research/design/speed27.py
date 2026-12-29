"""Virtual speedup by stretching the competing lane in a local async service."""
import asyncio
from random import Random
from statistics import mean, median
from time import perf_counter_ns

CASES = {f"{kind}-{delay}": (count, release, delay)
         for kind, count, release in (("single", 1, False), ("held", 3, False),
                                      ("yield", 3, True))
         for delay in (9, 18, 30)}
CALLS = (4, 3, 2)
BLOCKS = 7
DATA = tuple(f"record {i}".encode() for i in range(12))


def check(ok):
    if not ok:
        raise ValueError("inconsistent wave or forecast")


async def lookup(keys):
    await asyncio.sleep(.006)  # controlled per-call latency
    return tuple(DATA[key] for key in keys)


def original(keys, calls):
    check(calls == 4)
    return [(k,) for k in keys]


async def wave(case, calls, virtual, group):
    count, release, delay = CASES[case]
    pool = asyncio.Semaphore(2)
    start = perf_counter_ns()

    async def service(i):
        keys = tuple(range(i * 4, i * 4 + 4))
        groups = group(keys, 4 if virtual else calls)
        check(len(groups) == (4 if virtual else calls))
        out = ()
        if release:
            for chunk in groups:
                async with pool:
                    out += await lookup(chunk)
        else:
            async with pool:
                for chunk in groups:
                    out += await lookup(chunk)
        stop = perf_counter_ns()
        check(out == DATA[i*4:i*4+4])
        return stop - start

    async def competitor():
        async with pool:
            await asyncio.sleep((delay * 4 / calls if virtual else delay) / 1000)
        return perf_counter_ns() - start

    async def request(i):
        return await asyncio.gather(service(i), competitor())

    return await asyncio.gather(*(request(i) for i in range(count)))


async def collect(virtual, group):
    rng = Random(2700 + int(virtual))
    runs = []
    for _ in range(BLOCKS):
        jobs = [(case, calls) for case in CASES for calls in CALLS]
        rng.shuffle(jobs)
        block = {case: {} for case in CASES}
        for case, calls in jobs:
            block[case][str(calls)] = await wave(case, calls, virtual, group)
        runs.append(block)
    return runs


def latency(pairs, count, subtract=0):
    check(len(pairs) == count and all(min(a,b) > 0 for a,b in pairs))
    return mean(max(a - subtract, b) for a,b in pairs) / 1e6


def predict(runs, virtual):
    check(len(runs) == BLOCKS)
    predictions = {}
    for case, (count, _, _) in CASES.items():
        by_plan = {}
        for n in CALLS:
            raw = median(latency(block[case][str(n)], count) for block in runs)
            by_plan[n] = raw * (n / 4 if virtual else 1)
        base = by_plan[4]
        results = {str(n): 100 * (1 - by_plan[n] / base) for n in CALLS[1:]}
        record = {"base_ms": base, "gain_pct": results}
        if virtual:
            record["static_pct"] = {
                str(n): 100 * (1 - median(latency(block[case]["4"], count,
                                                  (4-n)*6000000) for block in runs) / base)
                for n in CALLS[1:]}
        predictions[case] = record
    return predictions
