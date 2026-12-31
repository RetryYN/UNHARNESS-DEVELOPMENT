"""Read-only replay of normalized attempt snapshots against process_plan.py."""
import argparse
from dataclasses import dataclass
import hashlib
import json
from itertools import groupby
from pathlib import Path

from process_plan import compile_plan, read, require, text

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Observation:
    source: str
    measured: bool | None
    target: tuple[str, str, str] = ("app", "v2", "linux")
    kind: str = "observation"
    current: bool = True


def assess(rows, target, planned, kind="observation"):
    """Check a single binary claim against an independently supplied observation set."""
    if not planned or not all(planned):
        raise ValueError("missing observation set")
    observed = set()
    values = set()
    incomplete = False
    for r in rows:
        if r.target != target or r.kind != kind or r.current is not True:
            continue
        if not r.source or type(r.measured) is not bool:
            incomplete = True
            continue
        observed.add(r.source)
        values.add(r.measured)
    if len(values) > 1:
        return "conflict"
    if incomplete or not planned <= observed:
        return "unknown"
    return "supported" if True in values else "refuted"


def revision(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


def scope(plan, target):
    deps = plan["depends"]
    require(target in deps, "target outside plan")
    needed = {target}
    for wave in reversed(plan["waves"]):
        for key in wave:
            if key in needed:
                needed.update(deps[key])
    return {k: deps[k] for wave in plan["waves"] for k in wave if k in needed}


def delta(before, after, target):
    """Only compare dependencies. Equal dependencies do not validate old evidence."""
    a, b = scope(before, target), scope(after, target)
    return {"added": sorted(b.keys() - a.keys()), "removed": sorted(a.keys() - b.keys()),
            "changed_inputs": sorted(k for k in a.keys() & b.keys() if set(a[k]) != set(b[k]))}


def receipt_matches(row):
    if "delivered_version" not in row and "received_version" not in row:
        return True  # input already reconciled by the source
    return text(row.get("delivered_version")) and row["delivered_version"] == row.get("received_version")


def reconcile(row, now):
    """Use the original handoff roster on each poll. A receipt never changes the roster."""
    if "recipients" not in row and "receipts" not in row:
        return row
    targets, version = row.get("recipients"), row.get("delivered_version")
    require(isinstance(targets, list) and targets and all(map(text, targets))
            and len(set(targets)) == len(targets) and text(version), "invalid recipients or version")
    first = {}
    for event in row.get("receipts", []):
        who, at = event["recipient"], event["received"]
        if who not in targets or event.get("received_version") != version:
            continue
        if any(event.get(k, row[k]) != row[k] for k in ("plan", "run", "step", "id")):
            continue
        require(type(at) is int and type(row.get("delivered")) is int
                and row["delivered"] <= at <= now, "invalid receipt chronology")
        first[who] = min(at, first.get(who, at))
    pending = [who for who in targets if who not in first]
    return dict(row, pending_recipients=pending, received=None if pending else max(first.values()),
                received_version=None if pending else version)


def return_status(plan, row, attempts, covered, reset, unresolved):
    """Check the source's input history before allowing it to invalidate earlier work."""
    source, start = row["step"], row["start"]
    prior = scope(plan, source)
    if any(reset.get(k, 0) > start for k in prior):
        return "excluded", "superseded"
    if not prior.keys() <= covered:
        return "unresolved", "coverage"
    if prior.keys() & unresolved:
        return "unresolved", "pending_return"
    received = {}
    for k, parents in prior.items():
        if k == source:
            break
        ready = max([reset.get(k, 0)] + [received[p] for p in parents])
        inputs = [r for r in attempts[k].values() if ready <= r["start"] <= start
                  and ("cause" not in r or not receipt_matches(r))]
        if len(inputs) > 1:
            return "unresolved", "ambiguous_input"
        if not inputs or inputs[0].get("received") is None or inputs[0]["received"] > start \
                or not receipt_matches(inputs[0]):
            return "excluded", "before_receipt"
        item = inputs[0]
        if row.get("input_attempts", {}).get(k, item["id"]) != item["id"]:
            return "excluded", "input_mismatch"
        received[k] = item["received"]
    return "accepted", None


def replay_returns(plan, deps, attempts, covered, *, strict_reset=False):
    reset, unresolved = {}, set()
    accepted, excluded, pending = [], [], []
    events = [r for group in attempts.values() for r in group.values()
              if "cause" in r and receipt_matches(r)]
    events.sort(key=lambda r: (r["received"], r["step"], r["id"]))
    # Simultaneous receipts see the same history, independent of arrival order.
    for at, batch in groupby(events, key=lambda r: r["received"]):
        confirmed, unknown = set(), set()
        for row in batch:
            k = row["step"]
            back = plan["steps"][k]["back"][row["cause"]]
            entry = {"from": k, "to": back, "cause": row["cause"], "at_s": at}
            status, reason = return_status(plan, row, attempts, covered, reset, unresolved)
            if status == "accepted":
                confirmed.add(back)
                if back in deps:
                    accepted.append(entry)
            else:
                if status == "unresolved":
                    unknown.add(back)
                if back in deps:
                    target = pending if status == "unresolved" else excluded
                    target.append(dict(entry, id=row["id"], reason=reason))
        # Dispatch can prove a fresh start only after the return, even at second zero.
        reset.update(dict.fromkeys(confirmed, at + int(strict_reset)))
        unresolved.update(unknown - confirmed)
    return reset, unresolved, accepted, excluded, pending


def review(plan, snap, *, strict_reset=False):
    version, run, now = revision(plan), snap["run"], snap["as_of"]
    require(snap["plan"] == version and text(run), "wrong plan or empty run")
    require(type(now) is int and now >= 0, "invalid elapsed seconds")
    deps = scope(plan, snap["target"])
    holds, covered = snap.get("holds", {}), set(snap["covered"])
    require((covered | holds.keys()) <= plan["depends"].keys(), "invalid coverage or hold")
    require(all(text(reason) for reason in holds.values()), "missing hold reason")
    # A narrower view still needs the source's prerequisites and their own returns.
    watched = set(deps)
    sources = {(r["step"], plan["steps"][r["step"]]["back"].get(r["cause"]))
               for r in snap["attempts"] if "cause" in r and r["step"] in plan["depends"]
               and (r["plan"], r["run"]) == (version, run)}
    while True:
        needed = {k for k, back in sources if k not in watched and back in watched}
        if not needed:
            break
        for k in needed:
            watched.update(scope(plan, k))
    attempts = {k: {} for k in plan["depends"]}
    repeat, outside, old = 0, 0, 0
    for row in snap["attempts"]:
        if (row["plan"], row["run"]) != (version, run):
            old += 1
            continue
        k, key = row["step"], row["id"]
        require(k in plan["depends"] and text(key), "unknown step or empty attempt id")
        if k not in deps:
            outside += 1
            if k not in watched:
                continue
        row = reconcile(row, now)
        if key in attempts[k]:
            require(attempts[k][key] == row, "conflicting snapshots for one attempt")
            repeat += int(k in deps)
            continue
        start, done, end = row["start"], row.get("delivered"), row.get("received")
        require(all(t is None or type(t) is int for t in (done, end)), "invalid timestamp")
        require(type(start) is int and 0 <= start <= now and
                (done is None or start <= done <= now) and
                (end is None or (done is not None and done <= end <= now)), "invalid chronology")
        attempts[k][key] = row
        if "cause" in row:
            back = plan["steps"][k]["back"].get(row["cause"])
            require(back in watched and (end is not None or row.get("pending_recipients")),
                    "unmapped return or missing receipt")
            inputs = row.get("input_attempts", {})
            require(isinstance(inputs, dict) and inputs.keys() <= set(plan["depends"][k])
                    and all(map(text, inputs.values())), "invalid return input references")

    reset, unresolved, returns, excluded, pending = replay_returns(
        plan, deps, attempts, covered, strict_reset=strict_reset)
    states, received, candidates = {}, {}, []
    for k, prior in deps.items():
        rows = sorted(attempts[k].values(), key=lambda a: a["start"])
        s = states[k] = {"attempts": len(rows)}
        blockers = [p for p in prior if p not in received]
        ready = max([reset.get(k, 0)] + [received[p] for p in prior if p in received])
        valid = [r for r in rows if not blockers and r["start"] >= ready
                 and ("cause" not in r or not receipt_matches(r))]
        if len(rows) != len(valid):
            s["unusable"] = len(rows) - len(valid)
        if k in holds:
            s["hold_reason"] = holds[k]
        if k in unresolved:
            s["state"] = "unknown"
            candidates.append([k, "差戻し元の観測範囲と先行受領を照合"])
        elif k not in covered:
            s["state"] = "unknown"
        elif any(a.get("delivered") is None or a["delivered"] > b["start"]
                 for a, b in zip(rows, rows[1:])):
            s["state"] = "overlap"
            candidates.append([k, "同一作業の起動と分担を照合"])
        elif blockers:
            s.update(state="dependency", waiting_for=blockers)
        elif k in holds:
            s["state"] = "held"
        elif len(valid) > 1:
            s["state"] = "multiple_attempts"
            candidates.append([k, "再試行の理由と有効な受領を確認"])
        elif not valid and rows and k not in reset:
            s["state"] = "stale_or_early"
            candidates.append([k, "着手時点の先行受領と差戻しの履歴を確認"])
        elif not valid:
            s.update(state="rework" if k in reset else "unstarted", ready_wait_s=max(0, now-ready))
            if now > ready:
                candidates.append([k, "着手待ちの理由を確認"])
        else:
            r = valid[0]
            if "recipients" in r:
                s["pending_recipients"] = r["pending_recipients"]
            done, end = r.get("delivered"), r.get("received")
            if end is not None and not receipt_matches(r):
                s["version_mismatch"] = True
                end = None
            s.update(ready_wait_s=r["start"]-ready, work_s=(now if done is None else done)-r["start"])
            if done is None:
                s["state"] = "running"
            else:
                s["handoff_s"] = (now if end is None else end) - done
                if end is None:
                    s["state"] = "awaiting_receipt"
                    candidates.append([k, "納品から受領までの待ちを確認"])
                else:
                    s["state"] = "received"
                    received[k] = end
    if returns:
        candidates.append([returns[-1]["to"], "差戻し原因を前工程で検出できるか再現"])
    return {"states": states, "returns": returns, "excluded_returns": excluded,
            "unresolved_returns": pending, "repeated_rows": repeat, "other_run_or_plan": old,
            "outside_target": outside, "target_received_s": received.get(snap["target"]),
            "review_only": candidates}


def sample(plan, run="a"):
    """Synthetic elapsed seconds for the local.json plan only."""
    version = revision(plan)
    rows = [{"step": k, "id": "1", "plan": version, "run": run,
             "start": t, "delivered": t+1, "received": t+2}
            for t, k in zip(range(0, 8, 2), ("scope", "spec", "red", "build"))]
    rows.append(dict(rows[-1], step="test", start=8, delivered=10, received=None))
    return dict(plan=version, run=run, target="feedback", as_of=16, covered=list(plan["depends"]),
                attempts=rows + [rows[-1].copy()])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "docs/design/examples/local.json")
    parser.add_argument("--snapshot", type=Path)
    parser.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    config = read(args.config)
    plan = compile_plan(config)
    result = {"plan": revision(plan)}
    if args.demo:
        require(args.snapshot is None and args.config == ROOT / "docs/design/examples/local.json",
                "demo uses local.json and synthetic data only")
        proposed = compile_plan(dict(config, risks=["permissions"]))
        snap = sample(plan)
        for row in snap["attempts"][-2:]:
            row.update(delivered_version="v2", recipients=["A", "B"], receipts=[
                dict(recipient="A", received_version="v2", received=11)])
        changed = dict(snap, plan=revision(proposed), run="b", covered=list(proposed["depends"]))
        result.update(synthetic=True, snapshot=snap, current=review(plan, snap),
                      revised=review(proposed, changed),
                      change=delta(plan, proposed, snap["target"]),
                      restored=review(plan, dict(snap, run="c")))
    elif args.snapshot:
        result.update(source="supplied", observation=review(plan, read(args.snapshot)))
    print(json.dumps(result, ensure_ascii=False, indent=2))
