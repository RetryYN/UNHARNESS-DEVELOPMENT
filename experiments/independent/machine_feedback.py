"""Compare a local feedback trial with a fixed width. Real pipes and DB, synthetic actors."""
import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import importlib.metadata
from itertools import permutations
import json
from math import isfinite
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import perf_counter_ns as tick

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from machine_soak import LIMITS, PERIOD, ROOT, host_stats, observe
from machine_soak_relay import burst, measure, trial_meter
from soak import stats

FIXED = max(LIMITS)
COSTS = ("cpu_percent", "used_mib", "dwm_ms", "db_ms")


def plan(first, rounds):
    orders = list(permutations(LIMITS))
    for i in range(first, first + rounds):
        for width in orders[i % len(orders)]:
            yield i, "probe", width
        reverse = (i + i // len(orders)) % 2
        for label in (("feedback", "fixed") if reverse else ("fixed", "feedback")):
            yield i, label, None


def frame_stats(samples, span):
    """Cover the full interval, retaining slow or failed edge calls even outside the CPU span."""
    begin, end = span
    readings = host_stats(samples, [span])
    overlap = [s for s in samples if s[0] < end and s[1] > begin]
    due = [s[0] for s in overlap if s[0] >= begin]
    # A short call can cross an edge in a healthy trace. Report those separately.
    readings["edges"] = len(overlap) - readings["samples"]
    readings["gap"] = (not due or len(due) < (end-begin)//PERIOD or due[0]-begin >= PERIOD
                       or end-due[-1] > PERIOD or any(b-a != PERIOD for a, b in zip(due, due[1:])))
    readings["missed_ticks"] = sum((s[1]-s[0])//PERIOD for s in overlap)
    readings["flush_errors"] = sum(s[5] is None for s in overlap)
    readings["dwm_ms"] = stats([s[5] for s in overlap if s[5] is not None])
    return readings


def complete(row):
    for key in ("rate", *COSTS):
        value = row[key]
        if type(value) not in (float, int) or not isfinite(value) or value < 0:
            return False
    return (row["samples"] >= 2 and not row["gap"] and not row["flush_errors"]
            and not row["missed_ticks"] and row["rate"] > 0 and row["cpu_percent"] <= 100)


def choose(probes):
    """Pick before either comparison block, never using the control's outcome."""
    if len(probes) != len(LIMITS) or {r["limit"] for r in probes} != set(LIMITS):
        raise ValueError("expected one probe per width")
    if not all(map(complete, probes)):
        return FIXED, "incomplete"
    ref = next(r for r in probes if r["limit"] == FIXED)
    eligible = [r for r in probes if all(r[k] <= ref[k] for k in COSTS)]
    best = max(eligible, key=lambda r: (r["rate"], -r["limit"]))
    return best["limit"], "measured"


def metrics(limit, readings, timings):
    begin, end = timings["span"]
    rows = timings["durations"]
    queue, service, total = zip(*rows)
    return dict(limit=limit, jobs=len(rows), ns=end-begin, rate=len(rows)*1e9/(end-begin),
                samples=readings["samples"], flush_errors=readings["flush_errors"],
                gap=readings["gap"], edges=readings["edges"],
                missed_ticks=readings["missed_ticks"], cpu_percent=readings["cpu_percent"],
                used_mib=readings["used_mib"] and readings["used_mib"]["max"],
                dwm_ms=readings["dwm_ms"] and readings["dwm_ms"]["p90"],
                db_ms=stats(timings["db_ms"])["p90"], retries=timings["retries"],
                held_ms=stats(timings["held_ms"])["p90"], queue_ms=stats(queue)["p90"],
                service_ms=stats(service)["p90"], total_ms=stats(total)["p90"])


def comparison(rows):
    """Do not treat fallback, incomplete pairs or probe work as speedup."""
    ordered = {r["label"]: r for r in rows if r["label"] != "probe"}
    probes = [r for r in rows if r["label"] == "probe"]
    if (len(rows) != len(LIMITS) + 2 or len({r["round"] for r in rows}) != 1
            or set(ordered) != {"feedback", "fixed"} or ordered["fixed"]["limit"] != FIXED
            or ordered["feedback"]["limit"] != choose(probes)[0]):
        raise ValueError("mismatched comparison")
    return dict(round=rows[0]["round"], complete=all(map(complete, rows)),
                probe_wall_ns=sum(r["wall_ns"] for r in probes),
                fixed_wall_ns=ordered["fixed"]["wall_ns"],
                feedback_wall_ns=ordered["feedback"]["wall_ns"])


def exclusions(blocks):
    causes = [dict(round=r["round"], label=r["label"], limit=r["limit"])
              for r in blocks if not complete(r)]
    return dict(excluded_pairs=len({r["round"] for r in causes}), incomplete_blocks=causes)


def inputs():
    here = Path(__file__).resolve().parent
    names = ("machine_feedback", "machine_soak", "machine_soak_relay", "gui_load", "gui_journey", "soak")
    return {name: sha256((here / (name + ".py")).read_bytes()).hexdigest() for name in names}


async def trial(folder, jobs, first, rounds):
    from runtime import baseline

    blocks, probes, choices = [], [], {}
    steps = list(plan(first, rounds))

    async def controller(step, run):
        started = tick()
        i, label, width = step
        if label != "probe":
            width = FIXED if label == "fixed" else choices[i][0]
        stop = Event()
        with ThreadPoolExecutor(1) as pool:
            capture = pool.submit(observe, stop)
            try:
                span, durations = await run(width, jobs)
            finally:
                stop.set()
            _, samples = capture.result()
        row = metrics(width, frame_stats(samples, span), measure(folder, span, durations))
        if label == "probe":
            probes.append(row)
            if len(probes) == len(LIMITS):
                choices[i] = choose(probes)
                probes.clear()
        blocks.append(dict(round=i, label=label, wall_ns=tick()-started, **row))

    sources, digest = inputs(), baseline()
    start = tick()
    with (folder / "host.timing").open("xb", buffering=0) as log, trial_meter(log, "standard"):
        result = await burst(ROOT, folder, "standard", steps, jobs, controller=controller)
    elapsed = tick()-start
    assert sources == inputs() and digest == baseline()
    size = len(LIMITS) + 2
    pairs = [comparison(blocks[i:i+size]) for i in range(0, len(blocks), size)]
    return dict(baseline=digest, scripts=sources, sdk=importlib.metadata.version("mcp"),
                logical_cpus=os.cpu_count(), affinity="inherited", python=sys.version.split()[0],
                wall_ns=elapsed, choices=choices, pairs=pairs, blocks=blocks,
                **exclusions(blocks), **result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--first", type=int, default=0)
    parser.add_argument("--rounds", type=int, default=6)
    parser.add_argument("--jobs", type=int, default=24)
    args = parser.parse_args()
    if not __debug__ or sys.platform != "win32":
        parser.error("requires Windows with assertions enabled")
    if args.first < 0 or args.rounds < 1 or args.jobs < FIXED or args.jobs % 6:
        parser.error("use a nonnegative starting round and batches of at least 12 in multiples of 6")
    sys.path.insert(0, str(ROOT / "unharness"))
    with TemporaryDirectory(prefix="relay-feedback-") as tmp:
        print(json.dumps(asyncio.run(trial(Path(tmp), args.jobs, args.first, args.rounds)),
                         allow_nan=False))


if __name__ == "__main__":
    main()
