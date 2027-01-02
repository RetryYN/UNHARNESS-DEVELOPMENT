"""Forecast merges from a fixed start and compare later observations. No API clients, shell, locks or writes.

The JSON files beside this module are synthetic. They show the calculation, not the speed of any real project.
"""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from statistics import median
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "unharness"))
from continuation import screen


def read(name):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def sec(iso):
    value = datetime.fromisoformat(iso)
    if value.tzinfo is None:
        raise ValueError("timezone required")
    return value.timestamp()


def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat().replace("+00:00", "Z")


def index(rows, cutoff):
    by_number = {}
    for item in rows:
        n = item["n"]
        if type(n) is not int or n <= 0 or n in by_number or type(item["draft"]) is not bool:
            raise ValueError("incomplete or conflicting collection")
        created = sec(item["created"])
        if not created <= sec(item["updated"]) <= cutoff:
            raise ValueError("future record")
        if item["closed"] and not created <= sec(item["closed"]) <= cutoff:
            raise ValueError("invalid close")
        if item["merged"] and (not item["closed"] or not created <= sec(item["merged"]) <= cutoff):
            raise ValueError("invalid merge")
        by_number[n] = item
    return by_number


def coverage(meta, table):
    others = meta["excluded"]
    numbers = others["open"] + others["closed"]
    if len(numbers) != len(set(numbers)) or table.keys() & set(numbers):
        raise ValueError("duplicate PR")
    n = sum(r["closed"] is None for r in table.values())
    if n + len(others["open"]) != meta["total_open"] or len(table) - n + len(others["closed"]) != meta["total_closed"]:
        raise ValueError("incomplete page pair")
    if meta["total_open"] >= 100:
        raise ValueError("open page might be truncated")


def completed(rows):
    return sorted((x for x in rows if x["merged"]), key=lambda x: sec(x["merged"]))


def cadence(done):
    if len(done) < 10:
        raise ValueError("need ten observed merges")
    times = [sec(x["merged"]) for x in done[-10:]]
    return median(b-a for a, b in zip(times, times[1:]))


def pending(rows, time):
    # Retrospective proxy, not the live queue of a gate. No closed outcomes used for ranking.
    return sorted([r for r in rows if sec(r["created"]) <= time and
                   (not r["closed"] or sec(r["closed"]) > time)], key=lambda r: (r["created"], r["n"]))


def project(start):
    now = sec(start["as_of"])
    initial = index(start["rows"], now)
    coverage(start, initial)
    queue = [r for r in pending(initial.values(), now) if not r["draft"]]
    if [r["n"] for r in queue] != start["forecast"]["eligible"]:
        raise ValueError("cohort changed")
    done = completed(initial.values())
    step = cadence(done)
    last = sec(done[-1]["merged"])
    # Open is not proof of an unreceived review, a PO decision, successful tests or a grant.
    return [dict(n=r["n"], head=r["head"], order=i, eta=iso(max(now, last+i*step)),
                 elapsed_s=int(now-sec(r["created"])), decision=screen("?", False, False))
            for i, r in enumerate(queue, 1)]


def window(rows, a, b, incidents=()):
    merges = [r for r in completed(rows) if a < sec(r["merged"]) <= b]
    opened = [r for r in rows if a < sec(r["created"]) <= b]
    closed = [r for r in rows if r["closed"] and not r["merged"] and a < sec(r["closed"]) <= b]
    durations = [sec(r["merged"]) - sec(r["created"]) for r in merges]
    # PRs with documented retries. Retain in the headline number.
    sensitivity = [duration for duration, r in zip(durations, merges, strict=True)
                   if r["n"] not in incidents]
    prior, after = len(pending(rows, a)), len(pending(rows, b))
    if after != prior + len(opened) - len(merges) - len(closed):
        raise ValueError("unreconciled changes")
    return dict(start=iso(a), end=iso(b), opened=len(opened), merged=len(merges),
                withdrawn=len(closed), open_before=prior, open_after=after,
                median_open_to_merge_s=median(durations) if durations else None,
                without_incident_count=len(sensitivity),
                without_incident_median_s=median(sensitivity) if sensitivity else None,
                prs=[r["n"] for r in merges])


def retrospective(start):
    now = sec(start["as_of"])
    rows = list(index(start["rows"], now).values())
    # The replay starts with the recorded rollout.
    history = completed(rows)
    history = history[next(i for i, r in enumerate(history) if r["n"] == start["rollout"]):]
    trials = []
    for i in range(10, len(history)):
        train, later = history[:i], history[i]
        cut = sec(train[-1]["merged"])
        queue = pending(rows, cut)
        estimate = cut + cadence(train)
        trials.append(dict(as_of=iso(cut), first=queue[0]["n"] if queue else None, merged=later["n"],
                           abs_error_s=abs(sec(later["merged"]) - estimate)))
    # Same-length contiguous windows fixed in the input, not chosen from observed success or failure.
    a, b, c = map(sec, start["windows"])
    if b-a != c-b or a >= b or c > now:
        raise ValueError("windows must be contiguous, equal and observed")
    return dict(windows=[window(rows, *pair, start["incidents"]) for pair in ((a, b), (b, c))],
                merges_since_rollout=len(history), next_trials=len(trials),
                first_correct=sum(t["first"] == t["merged"] for t in trials),
                next_median_abs_error_s=median(t["abs_error_s"] for t in trials),
                typical_gap_s=cadence(history), backtest=trials)


def first_parents(entries):
    if not entries or len({r["commit"] for r in entries}) != len(entries):
        raise ValueError("missing or duplicate merge")
    links = {}
    for a, b in zip(entries, entries[1:]):
        if b["first_parent"] != a["commit"] or sec(b["merged"]) < sec(a["merged"]):
            raise ValueError("gap in main")
        links[b["n"]] = a["n"]
    return links


def wait_sensitivity(start, entries):
    """Only the fixed-order gate-start scenario. A separate delivery can remain blocked longer."""
    rows = index(start["rows"], sec(start["as_of"]))
    episode = start["episode"]
    numbers = [entry["n"] for entry in entries]
    if any(type(n) is not int or n <= 0 for n in numbers) or len(set(numbers)) != len(numbers):
        raise ValueError("invalid or duplicate parent PR")
    links = first_parents(entries)
    if any(type(episode[k]) is not int for k in ("n", "previous")) or links.get(episode["n"]) != episode["previous"]:
        raise ValueError("different episode")
    before, current = rows[episode["previous"]], rows[episode["n"]]
    for row in (before, current):
        parent = entries[numbers.index(row["n"])]
        if any(sec(row[k]) != sec(parent[k]) for k in ("created", "merged")):
            raise ValueError("parent time differs from PR")
    begin, end = sec(episode["waited_from"]), sec(episode["waited_until"])
    opened, last, merged = sec(current["created"]), sec(before["merged"]), sec(current["merged"])
    if not opened <= begin < end <= merged:
        raise ValueError("different episode")
    # AT-43: release the gate at the beginning of the wait instead of the answer.
    # In both scenarios the previous merge must already have happened.
    baseline, shifted = max(last, end), max(last, begin)
    service = merged - baseline
    possible = baseline - shifted
    return dict(previous=before["n"], previous_merged=before["merged"], wait_s=end-begin,
                before_previous_merge_s=end-begin-possible, overlap_adjusted_s=possible,
                gate_start=iso(baseline), shifted_start=iso(shifted),
                fixed_service_s=service, shifted_merge=iso(shifted + service),
                actual_speed_gain=None)


def overlap(start, tips, entries):
    """Fixed-order sensitivity. Only shift PR availability, keep the measured gate service unchanged."""
    links = first_parents(entries)
    by_sha = {(r["n"], r["sha"]): r for r in tips}
    if len(by_sha) != len(tips):
        raise ValueError("duplicate tip")
    rows = list(index(start["rows"], sec(start["as_of"])).values())
    done = completed(rows)
    cohort = {r["n"] for r in rows if sec(r["created"]) >= sec(start["cohort_from"])}
    if set(by_sha) != {(r["n"], r["head"]) for r in rows if r["n"] in cohort}:
        raise ValueError("missing or different tip")
    episodes, later_version = [], []
    for previous, item in zip(done, done[1:]):
        if item["n"] not in cohort:
            continue
        if links.get(item["n"]) != previous["n"]:
            raise ValueError("unverified preceding merge")
        commit = by_sha[(item["n"], item["head"])]
        tip = sec(commit["committer"])
        registered = sec(item["created"])
        if tip > registered:
            later_version.append(item["n"])
            continue
        prior = sec(previous["merged"])
        # Assume the service time and order do not change if this one PR opens sooner.
        advance = max(registered, prior) - max(tip, prior)
        episodes.append(dict(n=item["n"], previous=previous["n"], pre_open_s=registered-tip,
                             overlap_s=max(0, prior-registered), advance_s=advance))
    return dict(created=len(cohort), merged=sum(r["n"] in cohort for r in done),
                excluded_newer_head=later_version, comparable=len(episodes),
                median_commit_to_open_s=median(x["pre_open_s"] for x in episodes) if episodes else None,
                masked=sum(x["overlap_s"] > 0 for x in episodes),
                any_advance=sum(x["advance_s"] > 0 for x in episodes), details=episodes)


def compare(start, snapshot):
    """Each observation is a delta from the fixed start, never from a moving forecast."""
    if not sec(start["as_of"]) < sec(snapshot["begin"]) <= sec(snapshot["as_of"]):
        raise ValueError("overlapping or reversed window")
    cut = sec(snapshot["as_of"])
    initial = index(start["rows"], sec(start["as_of"]))
    projections = project(start)
    records = index(snapshot["rows"], cut)
    seen = set(snapshot["seen"])
    if len(seen) != len(snapshot["seen"]) or not records.keys() <= seen or not seen <= initial.keys() | records.keys():
        raise ValueError("invalid observation")
    current = {k: records.get(k, initial.get(k)) for k in seen}
    coverage(snapshot, current)
    scored, unknown, active, withdrawn, changes = [], [], [], [], []
    for item in projections:
        n = item["n"]
        r = current.get(n)
        if not r or r["created"] != initial[n]["created"] or r["updated"] < initial[n]["updated"]:
            unknown.append(n)
            continue
        if r["head"] != item["head"] or r["draft"] != initial[n]["draft"]:
            changes.append(n)
            continue
        if r["merged"]:
            if sec(r["merged"]) <= sec(start["as_of"]):
                unknown.append(n)
                continue
            scored.append(dict(n=n, merged=r["merged"], predicted=item["eta"],
                               error_s=sec(r["merged"])-sec(item["eta"]),
                               lead_s=sec(r["merged"])-sec(r["created"])))
        elif r["closed"]:
            withdrawn.append(n)
        else:
            active.append(dict(n=n, open_s=int(cut-sec(r["created"]))))
    scored.sort(key=lambda x: x["merged"])
    clean = not (changes or unknown or withdrawn)
    return dict(as_of=snapshot["as_of"], merged=scored, pending=active,
                first_ok=(scored[0]["n"] == projections[0]["n"] if clean and scored and projections else None),
                revision_or_draft_changed=changes, no_match=unknown, withdrawn=withdrawn,
                new=sorted(seen-initial.keys()), autonomous_gain=None, causal_speed_gain=None)


def report(start, observations):
    last = sec(start["as_of"])
    results = []
    confirmed = {}
    for snap in observations:
        if sec(snap["begin"]) <= last:
            raise ValueError("unordered observations")
        result = compare(start, snap)
        latest = {r["n"]: r for r in result["merged"]}
        if not all(latest.get(n) == v for n, v in confirmed.items()):
            raise ValueError("a prior merge changed or disappeared, reconcile the source")
        confirmed.update(latest)
        results.append(result)
        last = sec(snap["as_of"])
    return dict(baseline=retrospective(start), forecast=project(start), observations=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=Path, default=HERE / "samples.json")
    args = parser.parse_args()
    start = read("start.json")
    output = report(start, json.loads(args.samples.read_text(encoding="utf-8")))
    parents = read("parents.json")
    output["fixed_order"] = overlap(start, read("tips.json"), parents)
    output["wait_sensitivity"] = wait_sensitivity(start, parents)
    print(json.dumps(output, ensure_ascii=False, indent=2))
