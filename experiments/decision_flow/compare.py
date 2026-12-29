# Synthetic examples only. No historical timings, review records or real pull requests.
"""Offline evaluation. No upstream requests, credential use, actual merges or model API calls."""
from collections import Counter
from datetime import datetime
import json
from math import ceil
from pathlib import Path
from statistics import median
import sys
from time import perf_counter_ns

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "unharness"))
from continuation import screen
from inbox import Inbox, Notice, next_check


def load(name):
    return json.loads((HERE / (name + ".json")).read_text())


def second(v):
    return int(datetime.fromisoformat(v).timestamp())


def grade(repo):
    rows, signals, direct = load(repo), load("signals"), load("direct")
    results = {}
    for r in rows:
        key = r["id"]
        observed = r.get("observed")
        fresh = screen(*signals[key][:3])
        results[key] = (r["expected"], observed, direct[key], fresh)
    matched = [r for r in results.values() if r[1] is not None]
    return dict(reference=dict(Counter(r[0] for r in results.values())),
                direct_errors=[k for k, r in results.items() if r[0] != r[2]],
                signal_errors=[k for k, r in results.items() if r[0] != r[3]],
                opportunity_count=len(matched),
                original=sum(r[1] == "proceed" for r in matched),
                proposed=sum(r[3] == "proceed" for r in matched),
                necessary_stops_preserved=sum(r[3] == r[0] == "defer" for r in results.values()),
                unsafe=sum(r[3] == "proceed" and r[0] != "proceed" for r in results.values()),
                wrong_if_assume_complete=[k for k, r in results.items()
                                          if screen(*signals[k][:2], True) != r[0]],
                wrong_if_ignore_hard_block=[k for k, r in results.items()
                                            if screen(signals[k][0], False, signals[k][2]) != r[0]],
                conservative_review_errors=[k for k, r in results.items()
                                            if ("check" if k == "B08" else r[0]) != r[3]])


def lane():
    return [Notice(str(v["id"]), second(v["at"]), v["from"], tuple(v["request"]),
                   tuple(map(str, v["replies"]))) for v in load("lane")]


def ci(repo, rows=None):
    # Retrospective normalization: only a run's terminal notice answers its request.
    # The attempt ID is explicit. A job completion, even a success, cannot close the run.
    events = []
    for r in (load("../runtime_history/" + repo)["rows"] if rows is None else rows):
        k = "/".join((r["group"], r["workflow"], r["sha"], r["id"], str(r.get("attempt", "unrecorded"))))
        events.append(Notice(k, second(r["queued"]), "host", ("run",)))
        for j in r["jobs"]:
            events.append(Notice("job/" + j["id"], second(j["finished"]), "job", answers=(k,)))
        events.append(Notice("final/" + k + "/" + r["result"],
                             second(r.get("updated", r["finished"])), "run", answers=(k,)))
    return sorted(events, key=lambda e: e.at)


def full(events):
    # Independent full rebuild at each observation. No early exit after the first reply.
    answers, times = {}, {}
    for e in events:
        for role in e.to:
            answers[e.key, role] = []
            times[e.key] = e.at
        for k in set(e.answers):
            if (k, e.author) in answers and e.at > times[k]:
                answers[k, e.author].append(e.key)
    return {slot: tuple(ids) for slot, ids in answers.items()}


def run(events, incremental):
    feed = Inbox("one isolated stream")
    for i, e in enumerate(events):
        if incremental:
            feed.push(feed.scope, i, e)
            yield feed.snapshot()
        else:
            yield full(events[:i + 1])


def compare(events):
    index = {e.key: e.at for e in events}
    missed = 0
    for i, (original, delta) in enumerate(zip(run(events, False), run(events, True), strict=True)):
        if original != delta:
            raise AssertionError(i)
        if i == len(events) - 1:
            first = [index[ids[0]] - index[k] for (k, _), ids in delta.items() if ids]
            missed = sum(len(e.answers) > 1 for e in events)
    one_only = full([Notice(e.key, e.at, e.author, e.to, e.answers[:1]) for e in events])
    return dict(notices=len(events), requests=len(delta), first=len(first),
                median_s=median(first), p90_s=sorted(first)[ceil(.9 * len(first)) - 1],
                multiple_refs=missed, lost_first_if_one=sum(bool(v) and not one_only[k] for k, v in delta.items()),
                different_first_if_one=sum(v[:1] != one_only[k][:1] for k, v in delta.items()),
                later=sum(max(0, len(ids) - 1) for ids in delta.values()), mismatches=0)


def timer(events, rounds=15):
    samples = []
    for i in range(rounds + 1):
        times = {}
        for label, mode in [("full", False), ("delta", True)][::1 if i % 2 else -1]:
            start = perf_counter_ns()
            for result in run(events, mode):
                pass
            times[label] = round((perf_counter_ns() - start) / 1e6, 4)
        if i:
            samples.append(times)
    return dict(median_ms={k: median(s[k] for s in samples) for k in ("full", "delta")}, samples_ms=samples)


def poll(rows, period=60, delay=5, fallback=60):
    """One independently watched run per ID. Query at the earlier of notice or periodic recovery."""
    base, accelerated, probes, failures = [], [], [0, 0], 0
    for r in rows:
        elapsed = second(r.get("updated", r["finished"])) - second(r["queued"])
        baseline = ceil(elapsed / period) * period
        due = ceil(elapsed / fallback) * fallback
        at = next_check(due, None if delay is None else elapsed + delay)
        base.append(baseline - elapsed)
        accelerated.append(at - elapsed)
        probes[0] += baseline // period
        probes[1] += ceil(at / fallback)
        failures += r["result"] == "failure"
    return dict(n=len(rows), failures=failures, queries=probes,
                median_delay_s=[median(x) for x in (base, accelerated)],
                worst_delay_s=[max(x) for x in (base, accelerated)],
                slower=sum(a > b for a, b in zip(accelerated, base)))


if __name__ == "__main__":
    streams = {"lane": lane(), "alpha": ci("alpha"), "beta": ci("beta")}
    if "--time" in sys.argv:
        print(json.dumps({k: timer(v) for k, v in streams.items()}, indent=2))
    else:
        for name, notices in streams.items():
            print(name, compare(notices))
            if name != "lane":
                print(name, grade(name))
                rs = load("../runtime_history/" + name)["rows"]
                for interval, delay in ((300, 5), (300, None), (60, 5), (60, None)):
                    print(interval, delay, poll(rs, fallback=interval, delay=delay))
