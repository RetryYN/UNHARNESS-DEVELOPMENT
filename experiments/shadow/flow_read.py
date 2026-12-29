"""Read a completed flow_watch snapshot locally. Report counts only, never edit or advance it.

flow.json beside this module is a synthetic example, not an observation of a real project.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from math import isfinite
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
RUN = "t case key how stop min".split()
CASE = "id t sid owner case kind step verdict cond judged resumed by free".split()


def percent(n, d):
    return round(100 * n / d, 2) if d else None


def instant(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("offset required")
    return dt.timestamp()


def published():
    data = json.loads((HERE / "flow.json").read_text(encoding="utf-8"))
    before, after = data["before"], data["after"]
    matched = [before["lanes"][k] for k, v in after["lanes"].items() if v is not None]
    good, eligible = (sum(values) for values in zip(*matched))
    # Direct standardization, using the observed post-period mix, then adding the known long-form wait.
    active = {k: v[1] for k, v in after["lanes"].items() if v is not None}
    if sum(active.values()) != after["eligible"]:
        raise ValueError("inconsistent after-period denominator")

    def standardized(extra_long):
        total = 0.0
        for k, n in active.items():
            advanced, opportunities = before["lanes"][k]
            total += advanced / opportunities * (n + (extra_long if k == "long" else 0))
        return percent(total, sum(active.values()) + extra_long)

    # Scenarios only. Additional unadvanced opportunities are not confirmed failures.
    sensitivity = [percent(after["advanced"], after["eligible"] + missing) for missing in range(4)]
    start, resume = (instant(data["wait"][k]) for k in ("from", "until"))
    opened, merged = (instant(data["pull"][k]) for k in ("opened", "merged"))
    cutoff = instant(after["until"])
    return dict(before_same_six=[good, eligible], before_pct=percent(good, eligible),
                before_weighted_like_after_pct=standardized(0),
                before_weighted_with_one_long_pct=standardized(1),
                after_if_zero_to_three_additional_eligible_pct=sensitivity,
                reported_after=[after["advanced"], after["eligible"]],
                if_one_additional_eligible_pct=percent(after["advanced"], after["eligible"] + 1),
                pending_at_cutoff_min=(cutoff-start)/60, answered_after_min=(resume-start)/60,
                overlap_with_open_pr_min=max(0, min(merged, resume)-max(opened, start))/60,
                causal_speed_gain=None, causal_autonomy_gain=None)


def epoch(value):
    t = float(value)
    if not isfinite(t) or t < 0:
        raise ValueError("invalid timestamp")
    return t


def rows(content, fields):
    for line in content.splitlines():
        yield dict(zip(fields, line.split("\t"), strict=True))


def aggregate(state, runs, cases, since):
    end = epoch(state["at"])
    if not since < end:
        raise ValueError("empty window")
    unique, duplicates = {}, 0
    for r in rows(runs, RUN):
        t = epoch(r["t"])
        if not since <= t <= end:
            continue
        if r["how"] not in ("自走", "PO", "合否") or not r["case"] or " → " not in r["key"]:
            raise ValueError("unknown transition")
        key = (round(t), r["case"], r["key"])
        if key in unique:
            if unique[key] != r:
                raise ValueError("cannot disambiguate transitions")
            duplicates += 1
        unique[key] = r
    tally = Counter(r["how"] for r in unique.values())
    eligible = tally["自走"] + tally["PO"]

    # Completed transitions and outstanding handoffs have different units.
    ages = []
    for tail in state["tails"].values():
        for s in tail if isinstance(tail, list) else [tail]:
            at = epoch(s["t"])
            if at > end:
                raise ValueError("future tail")
            if s["step"] == "引き渡し":
                if type(s["got"]) is not bool:
                    raise ValueError("unknown receipt state")
                if not s["got"]:
                    ages.append(end - at)

    questions = {}
    for r in rows(cases, CASE):
        t, judged = epoch(r["t"]), epoch(r["judged"])
        if t > end or judged > end:
            continue
        prev = questions.get(r["id"])
        if not r["id"] or (prev and any(r[k] != prev[k] for k in CASE[1:7])):
            raise ValueError("candidate identity collision")
        questions[r["id"]] = r  # newest revision of a single question, not a wait group
    opened, resumed, by_po, unresolved = [], [], 0, 0
    for r in questions.values():
        at = epoch(r["t"])
        if r["verdict"] == "要調査":
            unresolved += 1
        if r["verdict"] not in ("不要な確認", "独自条件"):
            continue
        restart = epoch(r["resumed"]) if r["resumed"] else None
        if restart is None or restart > end:
            opened.append(end - at)  # also includes waits carried in from before the start
        elif at >= since:
            if restart < at - 0.5:
                raise ValueError("reversed wait interval")
            resumed.append(max(0, restart - at))
            by_po += int(r["by"] == "PO")
    return dict(as_of_utc=datetime.fromtimestamp(end, timezone.utc).isoformat(),
                transitions=dict(autonomous=tally["自走"], owner_intervention=tally["PO"],
                                 owner_decision=tally["合否"], duplicates=duplicates,
                                 closed_only_pct=percent(tally["自走"], eligible)),
                unreceived_handoffs=len(ages), max_handoff_age_s=max(ages, default=None),
                judged_questions_open=len(opened), max_open_question_age_s=max(opened, default=None),
                unresolved_classifications=unresolved, resumed_questions=len(resumed),
                resumed_by_owner=by_po, median_resumed_s=median(resumed) if resumed else None,
                all_opportunities_pct=None, causal_speed_gain=None, causal_autonomy_gain=None)


def snapshot(root, since):
    """Use only completed ledgers. Refuse unstable, missing, or partially written copies."""
    paths = [root / x for x in ("flow_watch.json", "flow_runs.tsv", "flow_cases.tsv")]
    if any(path.is_symlink() or not path.is_file() for path in paths):
        raise ValueError("incomplete ledger")
    contents = [p.read_bytes() for p in paths]
    if any(p.read_bytes() != content for p, content in zip(paths, contents)):
        raise ValueError("snapshot changed")
    if any(blob and not blob.endswith(b"\n") for blob in contents[1:]):
        raise ValueError("partial row")
    return aggregate(json.loads(contents[0]), contents[1].decode(), contents[2].decode(), since)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ops", type=Path, help="out/ops snapshot with three completed ledger files")
    ap.add_argument("--since", help="timestamp with UTC offset, e.g. 2030-01-01T04:30:00+09:00")
    args = ap.parse_args()
    if (args.ops is None) != (args.since is None):
        ap.error("supply both --ops and --since, or neither for the synthetic comparison")
    try:
        result = published() if args.ops is None else snapshot(args.ops, instant(args.since))
    except (KeyError, TypeError, OSError, ValueError, AttributeError, OverflowError):
        print(json.dumps({"status": "unobserved", "reason": "missing, incomplete or inconsistent snapshot"}))
        raise SystemExit(2)
    print(json.dumps(result, indent=2))
