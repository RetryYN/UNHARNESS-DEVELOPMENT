"""Defer explicit retry requests until other notices for that second are read."""
from collections import defaultdict
from copy import deepcopy


def delayed(case):
    """Return an independent copy, preserving time slots and order within each class."""
    result = deepcopy(case)
    messages = result["messages"]
    positions = defaultdict(list)
    for i, (second, _) in enumerate(messages):
        positions[second].append(i)
    for indices in positions.values():
        batch = sorted((messages[i] for i in indices), key=lambda item: item[1] == "R")
        for i, message in zip(indices, batch):
            messages[i] = message
    return result
