
"""Synthetic CPU and wall-time components for an ordered batch of tasks."""


def measure(batch, tasks):
    if not batch or len(set(batch)) != len(batch):
        raise ValueError("empty or duplicate batch")
    items = {}
    for task in batch:
        i = tasks.index(task)
        cost = (20, 17, 13, 4, 9, 1, 19, 2, 5, 8, 11, 16, 14)[i]
        items[task] = [1, cost, cost]
    elapsed = sum(v[1] for v in items.values())
    return elapsed, elapsed, items
