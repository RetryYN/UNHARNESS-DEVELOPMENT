"""Post-hoc checks: known service costs, FIFO slots, and within-block decisions."""
from collections import deque
from heapq import heappush, heappop
from statistics import mean

from speed27 import CASES, CALLS, latency
from speed27_score import report, score


def ideal_ms(case, n):
    count, release, delay = CASES[case]
    # Job = request, time occupying one slot, visits left (including current).
    a = (6, n) if release else (6*n, 1)
    ready = deque((i, t, k) for i in range(count) for t, k in (a, (delay, 1)))
    occupied = []
    finish = [0] * count
    clock = order = 0
    while ready or occupied:
        while ready and len(occupied) < 2:
            i, t, k = ready.popleft()
            order += 1
            heappush(occupied, (clock+t, order, i, t, k))
        clock, _, i, t, k = heappop(occupied)
        finish[i] = clock
        if k > 1:
            ready.append((i, t, k-1))
    return mean(finish)


def reaches(runs, case, n, virtual):
    count = CASES[case][0]
    ratio = n / 4 if virtual else 1
    return sum(latency(b[case][str(n)], count) * ratio <= .85 * latency(b[case]["4"], count)
               for b in runs)


def sensitivity(forecast, observed):
    ideal = {c: {"gain_pct": {str(n): 100 * (1 - ideal_ms(c, n) / ideal_ms(c, 4))
                              for n in CALLS[1:]}} for c in CASES}
    counts = {}
    for name, sample in (("forecast", forecast), ("observed", observed)):
        runs = sample["runs"]
        counts[name] = {c: {str(n): reaches(runs, c, n, name == "forecast")
                            for n in CALLS[1:]} for c in CASES}
    return dict(ideal=ideal, score=score(ideal, report(forecast, observed)["actual"], "gain_pct"),
                blocks_reaching_15pct=counts)
