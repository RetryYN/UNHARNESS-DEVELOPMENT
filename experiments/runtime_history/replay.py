# Synthetic examples only. No historical timings, review records or real pull requests.
"""Replay only the version and final-record branches observable in GitHub Actions."""
from collections import Counter, defaultdict
from datetime import datetime
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "unharness"))
from runtime import version_action, disposition


def second(v):
    return int(datetime.fromisoformat(v.replace("Z", "+00:00")).timestamp())


def replay(data):
    groups, events, runs, jobs = defaultdict(dict), [], {}, {}
    for run in data["rows"]:
        rid = run["id"]
        if rid in runs or run["event"] != "pull_request":
            raise ValueError("unexpected run")
        runs[rid] = run
        group = (data["repo"], run["workflow"], run["group"])
        queued = second(run["queued"])
        if queued in groups[group]:
            raise ValueError("cannot order arrivals at same second")
        groups[group][queued] = run["sha"]
        # A finish at the same second as a replacement is not counted as residual work.
        events.append((queued, 1, group, rid, "", run["sha"], False))
        for j in run["jobs"]:
            jid = j["id"]
            start, end = second(j["started"]), second(j["finished"])
            if jid in jobs or start < queued or end < start:
                raise ValueError("bad job history")
            jobs[jid] = j
            for when, kind in ((start, 2), (end, 3 if start == end else 0)):
                events.append((when, kind, group, rid, jid, run["sha"], j.get("terminal", False)))

    decisions, active, latest, launched = {}, defaultdict(dict), {}, set()
    superseded_at, busy, overlapped, residual = {}, set(), set(), []
    # No conclusion, future arrival or completion time is passed to the launch rule.
    for at, kind, group, rid, jid, target, terminal in sorted(events):
        if kind == 1:
            if group in latest and latest[group][1] != target:
                old = latest[group][0]
                superseded_at[old] = at
                if old in launched:
                    busy.add(rid)
                for work, (other, old_target, reporting) in active[group].items():
                    if old_target != target and not reporting:
                        overlapped.add(other)
            latest[group] = (rid, target)
            launched.add(rid)
        elif kind == 2:
            head = latest[group][1]
            if head != target and at in groups[group]:
                raise ValueError("ambiguous job start at arrival")
            purpose = "finish" if terminal else "start"
            decisions[jid] = (version_action(target, head, purpose),
                              version_action(target, head, "start"), terminal)
            active[group][jid] = (rid, target, terminal)
        else:
            active[group].pop(jid)
            if not terminal and rid in superseded_at:
                begin = max(superseded_at[rid], second(jobs[jid]["started"]))
                if at > begin:
                    residual.append((jid, at - begin))
        # End markers for this ex-post metric only. Do not infer a busy runner from a queue.
        if kind in (0, 3) and at == max(second(j["finished"]) for j in runs[rid]["jobs"]):
            launched.discard(rid)

    # Score only after all decision traces have been saved.
    seconds = sum(second(j["finished"]) - second(j["started"]) for j in jobs.values()
                  if not j.get("terminal"))
    adjacent = [runs[rid] for rid in busy]
    classifications = Counter()
    for rid, r in runs.items():
        end = max(second(j["finished"]) for j in r["jobs"])
        history = groups[(data["repo"], r["workflow"], r["group"])]
        current = history[max(k for k in history if k <= end)]
        outcome = disposition(r["sha"], current, simultaneous=end in history and current != r["sha"])
        classifications[outcome + "/" + r["result"]] += 1
    totals = dict(final=dict(classifications), runs=len(runs), prs=len({r["group"] for r in runs.values()}), jobs=len(jobs),
                  outcomes=dict(Counter(r["result"] for r in runs.values())),
                  work_jobs=sum(not j.get("terminal") for j in jobs.values()), work_seconds=seconds,
                  after_change_work=sum(a == "superseded" and not t for a, _, t in decisions.values()),
                  kept_terminal=sum(a == "record" and b == "superseded" for a, b, _ in decisions.values()),
                  affected_jobs=len(residual), affected_runs=len(overlapped),
                  residual_seconds=sum(t for _, t in residual),
                  queue_overlap=len(busy), queue_lost=dict(Counter(r["result"] for r in adjacent)))
    return totals


def decisions():
    rows = json.loads((HERE / "decisions.json").read_text())
    answers = json.loads((HERE / "blind.json").read_text())
    if len({r["id"] for r in rows}) != len(rows) or set(answers) != {r["id"] for r in rows}:
        raise ValueError("incomplete sample")
    return {repo: dict(Counter((row["expected"] if answers[row["id"]][0] == row["expected"]
                                else "disagreement") for row in rows if row["repo"] == repo))
            for repo in ("alpha", "beta")}


if __name__ == "__main__":
    for name in ("alpha", "beta"):
        print(name, replay(json.loads((HERE / (name + ".json")).read_text())))
    print("blind review", decisions())
