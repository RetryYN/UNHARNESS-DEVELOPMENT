"""Reproducible CPU duration examples, in nanoseconds."""
from itertools import product
from random import Random

import cpu86


def grid(loads, seed):
    jobs = list(product(cpu86.TASKS, loads))
    Random(seed).shuffle(jobs)
    rows = {}
    for s, n in jobs:
        for w in cpu86.WIDTHS:
            unit = 100 + 7 * cpu86.TASKS.index(s) + w
            drift = (seed + n + w) % 17 - 8
            rows[cpu86.key(s, n, w)] = [
                n * (unit + drift + j) for j in range(-3, 4)]
    return rows
