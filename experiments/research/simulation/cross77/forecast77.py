"""Predict AT-33 using evidence received for this job at each explicit retry."""
from functools import lru_cache
from itertools import permutations
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import unharness74 as u

PACK = u.design()
MODES = ("live_slot", "stale_slot", "live_full", "stale_full")
ORDERS = sorted("".join(p) for p in permutations("FPCR"))
# X is an old child report, Y belongs to another job. D reserves the next slot.
EXTRA = ("FPCRRD", "FPCXRRD", "FPXRRD", "FYCRRD", "PCRRD")


@lru_cache(None)
def book(parent, child, slot):
    missing = tuple(k for k, present in (("parent", parent), ("child", child),
                                         ("reserved", slot)) if not present)
    return bool(u.forecast_book(PACK, True, missing)["starts"])


def forecast(trace, spare, *, skip_child=False):
    if set(trace) - set("FPCRXYD") or type(spare) is not bool:
        raise ValueError("invalid AT-33 observation")
    seen, attempts, start = set(), [], None
    for step, event in enumerate(trace, 1):
        seen.add(event)
        if event != "R":
            continue
        parent, child = "P" in seen, "C" in seen or skip_child
        reserved = spare or "D" in seen
        missing = [key for key, ok in (("finish", "F" in seen), ("parent", parent),
                   ("child", child), ("reserved", reserved)) if not ok]
        if start is not None:
            state = "duplicate"
        elif "F" in seen and book(parent, child, reserved):
            state, start = "started", step
        else:
            state = "held"
        attempts.append(dict(step=step, state=state, missing=missing))
    return dict(start=start, attempts=attempts)


def snapshot(trace, spare):
    """Transfer baseline. Assume a retry will be sent after the last report, as in 74."""
    return book("P" in trace, "C" in trace, spare or "D" in trace)


def cases(extended=False):
    if extended:
        for family in EXTRA:
            for order in sorted(set(permutations(family))):
                trace = "".join(order)
                yield family, trace, trace, False
    else:
        for mode in MODES:
            for order in ORDERS:
                trace = order if mode.startswith("live") else order.replace("C", "X")
                yield mode, order, trace, mode.endswith("slot")
