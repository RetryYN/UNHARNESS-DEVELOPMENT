"""Local PR replay. Node's review core and the SQLite host; no GitHub writes."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from math import ceil
from pathlib import Path
import subprocess
import sys
from threading import Event
from time import perf_counter, perf_counter_ns, process_time
from uuid import uuid4

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from ci_coverage import Batch, assess, triggered
from machine_soak import LIMITS, host_stats, observe
from pr_recovery import recover, reports_match

# The observer's list is independent of both design.yml and the selection under test.
# Durations are illustrative ticks, not measurements. gui_regression has no history.
TICKS = dict(design=2, tools=7, unharness=3, cli=2, python_runtime=11, gui_regression=5)
REQUIRED = tuple(TICKS)
HISTORY = {k: v for k, v in TICKS.items() if k != "gui_regression"}


def replay(scenarios):
    result = subprocess.run(["node", str(HERE / "pr_replay.ts")],
                            input=json.dumps(scenarios), capture_output=True, text=True,
                            check=True, timeout=40)
    rows = json.loads(result.stdout)
    if len(rows) != len(scenarios) or not all(row["simulated"] is True for row in rows):
        raise ValueError("incomplete fixture")
    return rows


def evidence(trial, *, selected=REQUIRED, observed=None, layout=None):
    """Compare the report with the planned run. Never re-label a late report."""
    def batch(row):
        return Batch(row["tree"], row["runId"], row["revision"], "node24-fixture", "all")
    seen = trial if observed is None else observed
    if not isinstance(seen.get("checks"), list) or not all(isinstance(c, dict) for c in seen["checks"]):
        raise ValueError("missing check reports")
    events = [(batch(seen), entry.get("name"), entry.get("result")) for entry in seen["checks"]]
    comparison = assess(batch(trial), REQUIRED, selected, events)
    assigned = trial.get("layout") if layout is None else layout
    if comparison["status"] in {"observed", "defect"} and (
            seen.get("required") != list(REQUIRED) or not reports_match(seen, assigned)):
        comparison["status"] = "invalid_evidence"
        comparison["reasons"].append("invalid_evidence")
    comparison["reports"] = [dict(c) for c in seen["checks"]]
    return comparison


def allocate(checks, width, *, split):
    if type(width) is not int or width < 1 or Counter(checks) != Counter(REQUIRED):
        raise ValueError("invalid check assignment")
    ordered = sorted(checks, key=lambda name: -HISTORY.get(name, 0)) if split else checks
    work = [[] for _ in range(width)]
    loads = [0] * width
    for i, check in enumerate(ordered):
        lane = loads.index(min(loads)) if split else i % width
        work[lane].append(check)
        loads[lane] += TICKS[check]
    return dict(lanes=work, elapsed=max(loads), runner_ticks=sum(loads))


def assignment(slots, variant, *, initial=False, ahead=0, speculative=False):
    """Reserve UI and review first. Only the first wave can use all spare slots."""
    room = slots - 2 - ahead
    if room < 3:
        raise ValueError("speculation encroaches on required work")
    width = room if initial and variant in ("allocation", "combined") else 3
    if speculative or variant == "serial":
        width = 1
    return allocate(REQUIRED, width, split=variant in ("split", "combined"))


def compare(row, slots, variant, *, deadline=48):
    """Replay an ordered queue. One fixture slot each for UI and review, never borrowed."""
    if slots not in LIMITS:
        raise ValueError("unknown comparison")
    if len({t["runId"] for t in row["trials"]}) != len(row["trials"]):
        raise ValueError("duplicate attempt")
    elapsed = runner = discarded = fallbacks = 0
    completion, finished, attempts = [], [], []
    waves = []
    for trial in row["trials"]:
        if not trial["speculative"]:
            waves.append([])
        waves[-1].append(trial)
    for index, wave in enumerate(waves):
        end = elapsed
        for pos, trial in enumerate(wave):
            selected = REQUIRED
            if variant in ("selection", "combined"):
                selected = triggered(trial["paths"])
                # Check coverage before launch, without giving a selector credit for a missing run.
                if Counter(selected) != Counter(REQUIRED):
                    fallbacks += 1
                    selected = REQUIRED
            plan = assignment(slots, variant, initial=index == 0, ahead=len(wave)-1, speculative=pos > 0)
            proof = evidence(trial, selected=selected, layout=plan["lanes"])
            if proof["status"] not in {"observed", "defect"}:
                raise ValueError(proof["status"])
            if trial["verdict"] == "pass" and proof["status"] != "observed":
                raise ValueError("incorrect verdict")
            runner += plan["runner_ticks"]
            if trial["discarded"]:
                discarded += plan["runner_ticks"]
            # Concurrent machine work, ordered decisions on the reserved reviewer.
            end = max(end, elapsed + plan["elapsed"])
            if trial["reviewer"] is not None and not trial["discarded"]:
                end += 1
            if not trial["discarded"] and trial["verdict"] == "pass":
                if trial["reviewer"] in trial["writers"] or trial["reviewer"] not in trial["eligible"]:
                    raise ValueError("self-review")
                finished.extend(trial["members"])
                completion.extend([end] * len(trial["members"]))
            attempts.append(dict(run=trial["runId"], coverage=proof["status"], slots=len(plan["lanes"]),
                                 discarded=trial["discarded"], end=end))
        elapsed = end
    submitted = row["submitted"]
    if (finished != row["accepted"] or len(finished) != len(set(finished))
            or len(submitted) != len(set(submitted)) or not set(finished) <= set(submitted)):
        raise ValueError("receipt mismatch")
    def percentile(p):
        return completion[ceil(len(completion)*p)-1] if completion else None
    selection = ("all-fell-back" if fallbacks == len(row["trials"]) and fallbacks
                 else "not-measured" if not fallbacks else "partial")
    return dict(variant=variant, slots=slots, runner_ticks=runner, discarded_ticks=discarded,
                submitted=len(submitted), unfinished=len(submitted)-len(finished), selection=selection,
                elapsed_ticks=elapsed, accepted=finished, by_deadline=sum(t <= deadline for t in completion),
                p50_ticks=percentile(.5), p90_ticks=percentile(.9), full_fallbacks=fallbacks,
                attempts=attempts)


def scenarios(slots, attempt):
    spare = min(2, slots - 2 - min(3, slots - 2))
    prs = [dict(id=label, author=author, path=path, before="1", after="2")
           for label, author, path in (("A", "codex", "experiments/independent/gui_notify.py"),
                                       ("B", "claude", "unharness/runtime.py"),
                                       ("C", "codex", "docs/notes.md"))]

    def scenario(name, options):
        job = dict(checks=REQUIRED, prs=prs, attempt=f"{attempt}-{slots}-{name}", **options)
        job["layout"] = assignment(slots, name)["lanes"]
        if job.get("mode") == "prefetch":
            job["speculativeLayout"] = assignment(slots, name, speculative=True)["lanes"]
        if name in ("allocation", "combined"):
            job["firstLayouts"] = [assignment(slots, name, initial=True, ahead=i)["lanes"]
                                   for i in range(job.get("spare", 0) + 1)]
        return job

    return {name: scenario(name, options) for name, options in {
        "serial": {}, "fixed": {}, "selection": {}, "split": {}, "batch": {"mode": "batch"},
        "prefetch": {"mode": "prefetch", "spare": spare}, "allocation": {},
        "combined": {"mode": "prefetch", "spare": spare},
        "failure": {"mode": "batch", "fail": [["A", "B"]]},
        "drop": {"mode": "prefetch", "spare": spare, "drop": "A"},
        "solo": {"families": ["codex"]}, "duo": {"families": ["codex", "claude"]},
    }.items()}


def handover(row, slots, inputs):
    """Lose a prerequisite and a reviewer; recheck on the target actually retained."""
    compare(row, slots, "drop")
    trials = iter(row["trials"])
    discarded = next((t for t in trials if t["discarded"] and inputs.get("drop") in t["members"]), None)
    current = next((t for t in trials if not t["discarded"]), None)
    if (discarded is None or current is None or current["verdict"] != "pass"
            or len(current["members"]) != 1 or inputs["drop"] in current["ids"]
            or current["ids"] != row["accepted"][:len(current["ids"])]
            or current["ids"][-1:] != current["members"]):
        raise ValueError("no verified successor after drop")
    mismatch = evidence(current, selected=(*REQUIRED[:-1], "wrong-id"))
    late = evidence(current, observed=discarded)
    if mismatch["status"] != "selection_gap" or late["status"] != "wrong_run":
        raise AssertionError("incorrectly reused checks")
    allocation = fallback(current, slots)
    scheduled = [key for lane in allocation["fixed"] for key in lane]
    # Replay the retained PR on its actual new base after assignment, never
    # passing any old check results into the new attempt.
    # Keep the source base, family restrictions and blind-review settings.
    # A failure condition applies to the exact retained sequence, never a subset.
    retry_input = {k: v for k, v in inputs.items()
                   if k not in {"mode", "drop", "spare", "firstLayouts", "speculativeLayout", "retained"}}
    prefix = current["ids"][:-1]
    if prefix:
        source = next((t for t in row["trials"] if t["ids"] == prefix and not t["discarded"]
                       and t["verdict"] == "pass"), None)
        if source is None or source["tree"] != current["base"]:
            raise ValueError("unverified retained base")
        retry_input["retained"] = dict(ids=prefix, tree=source["tree"])
    retry_input.update(prs=[p for p in inputs["prs"] if p["id"] in current["ids"]],
                       fail=[seq for seq in inputs.get("fail", []) if seq == current["ids"]],
                       layout=allocation["fixed"], attempt=allocation["attempt"])
    replayed, = replay([retry_input])
    if len(replayed["trials"]) != 1 or replayed["submitted"] != current["members"]:
        raise ValueError("wrong retry scope")
    retry, = replayed["trials"]
    if (any(current[k] != retry[k] for k in ("revision", "ids", "members", "head", "base", "tree"))
            or retry["runId"] in {t["runId"] for t in row["trials"]}):
        raise ValueError("wrong retry target or attempt")
    if not set(retry["eligible"]) <= set(current["eligible"]):
        raise ValueError("unexpected retry reviewer")
    check = evidence(retry, selected=scheduled, layout=allocation["fixed"])
    if check["status"] != "observed" or retry["verdict"] != "pass":
        raise ValueError("failed re-selection")
    return dict(rejected=[mismatch["status"], late["status"]], allocation=allocation,
                retry=retry, recovery=recover(retry, check, allocation))


def fallback(trial, slots):
    """Restore the baseline after a simulated load rise. Reassign only unstarted work."""
    if slots not in LIMITS:
        raise ValueError("unknown capacity")
    width = min(3, slots - 2)
    # A speculative plan is provisional until the real slots are observed.
    initial = allocate(REQUIRED, slots-2, split=True)
    restored = allocate(REQUIRED, width, split=False)
    return dict(revision=trial["revision"], attempt=uuid4().hex, slots=slots, offered=len(initial["lanes"]),
                fixed=restored["lanes"], reason="simulated-foreground-load", ui_reserved=1,
                review_reserved=1, lookahead=0)


def exercise(slots, *, reverse=False):
    start, cpu = perf_counter(), process_time()
    inputs = scenarios(slots, uuid4().hex)
    if reverse:
        inputs = dict(reversed(inputs.items()))
    rows = dict(zip(inputs, replay(list(inputs.values())), strict=True))
    comparisons = [compare(rows[name], slots, name) for name in inputs]
    return dict(slots=slots, reverse=reverse, comparisons=comparisons, **handover(rows["drop"], slots, inputs["drop"]),
                queue=rows, driver_wall_s=round(perf_counter()-start, 4),
                python_cpu_s=round(process_time()-cpu, 4))


def sample(reverse):
    """Use the existing host counters, not a GUI input or a screen capture."""
    stop = Event()
    with ThreadPoolExecutor(1) as pool:
        probe = pool.submit(observe, stop)
        windows, runs = [], []
        try:
            for n in reversed(LIMITS) if reverse else LIMITS:
                begin = perf_counter_ns()
                runs.append(exercise(n, reverse=reverse))
                windows.append((begin, perf_counter_ns()))
        finally:
            stop.set()
        _, counters = probe.result()
    for result, window in zip(runs, windows, strict=True):
        result["host"] = host_stats(counters, [window])
    return runs


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host-samples", action="store_true",
                        help="Windows only. Repeat in reverse order and sample CPU, RAM and DWM.")
    args = parser.parse_args()
    if args.host_samples and sys.platform != "win32":
        parser.error("the DWM sampler requires Windows")
    runs = sample(False) + sample(True) if args.host_samples else [exercise(n) for n in LIMITS]
    print(json.dumps(dict(simulated=True, charges="fixture units", merge=False, display_p95_ms=None,
                          automatic_adoption=False, runs=runs), indent=2))
