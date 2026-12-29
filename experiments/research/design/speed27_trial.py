"""Post-forecast change: batch the reads, keep the competitor unchanged."""

from speed27 import check


def batch(keys, calls):
    check(len(keys) == 4 and calls in (2, 3, 4))
    groups = [(k,) for k in keys]
    if calls <= 3:
        groups[:2] = [keys[:2]]
    if calls == 2:
        groups[1:] = [keys[2:]]
    return groups
