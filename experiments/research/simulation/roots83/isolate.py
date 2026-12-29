"""Escalation on a reproducible offline fixture only. Do not operate a live service."""
from diagnose import BLOCKS, compatible, signatures, old


def peel(first, replay):
    """Ask for a new experiment only after identifying a current blocker.
    replay accepts a cause to isolate, not a list of ground-truth assignments.
    """
    row, isolated, trace = first, [], []
    while True:
        if not set(old.FIELDS).issubset(row) or any(type(row[k]) is not int or row[k]<0
                                                   for k in old.FIELDS):
            return dict(status="missing", trace=trace)
        pool = compatible(row)
        if len(pool)!=1:
            return dict(status="unmodeled",trace=trace)
        current, = signatures(pool,1)
        if not set(isolated).isdisjoint(current):
            return dict(status="not_isolated",trace=trace)
        trace.append(dict(active=current, counts=row))
        block = next((k for k in BLOCKS if k in current),None)
        if block is None:
            return dict(status="model_complete",factors=tuple(k for k in old.FACTORS
                        if k in current or k in isolated),trace=trace)
        if replay is None:
            return dict(status="masked",trace=trace,review=block)
        isolated.append(block)
        row = replay(block)
