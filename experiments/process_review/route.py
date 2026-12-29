"""Review AI proposals against the frozen plan, receipts and research. Never executes."""
import argparse
import json
import sys
from pathlib import Path

from review import ROOT, compile_plan, read, require, review, revision, text
from process_plan import guidance, names, valid_measure

sys.path.insert(0, str(ROOT / "experiments"))
from research_quality.evidence import Observation, assess

METHODS = ("primary", "observation", "counter", "compare")
SAMPLE = ROOT / "docs/design/examples/questions.json"


def research(q, data):
    """Only normalized evidence from the caller. No inference from search rank or prose."""
    require(isinstance(data, dict) and data.keys() <= {"records", "remaining", "allowed", "tried"},
            "unknown inquiry fields")
    allowed = names(data.get("allowed", []), METHODS, "allowed")
    tried = names(data.get("tried", []), METHODS, "tried")
    left = data.get("remaining")
    require(left is None or type(left) is int and left >= 0, "invalid remaining allowance")
    records = data.get("records", [])
    require(isinstance(records, list), "invalid records")
    evidence, checks, originals, different_measure = [], set(), {}, set()
    target, needed, kind = tuple(q["target"]), set(q["sources"]), q["kind"]
    for r in records:
        require(isinstance(r, dict) and r.keys() - {"measure"} == {
            "source", "target", "kind", "current", "measured", "locator", "counter", "claim"}
            and ("measure" not in r or valid_measure(r["measure"]))
            and all(text(r[k]) for k in ("source", "kind", "locator"))
            and r["kind"] in ("primary", "observation", "secondary")
            and isinstance(r["target"], list) and len(r["target"]) == 3 and all(map(text, r["target"]))
            and text(r["claim"]) and type(r["current"]) is bool
            and (r["counter"] is None or text(r["counter"]))
            and (r["measured"] is None or type(r["measured"]) is bool), "invalid evidence")
        if r["claim"] != q["claim"]:
            continue
        if r.get("measure") != q.get("measure"):
            different_measure.add(r["source"])
            continue
        row = Observation(r["source"], r["measured"], tuple(r["target"]), r["kind"], r["current"])
        if row.current and row.kind == kind and row.target == target:
            require(originals.setdefault(r["locator"], row.source) == row.source,
                    "one original cannot fill two source roles")
        evidence.append(row)
        if (row.current and row.kind == kind and row.target == target
                and row.source in needed and row.measured is not None and r["counter"] == q["counter"]):
            checks.add(row.source)
    finding = assess(evidence, target, needed, kind=kind)
    used = {r.source for r in evidence if r.current and r.kind == kind and r.target == target
            and r.measured is not None}
    out = {"at": q["at"], "finding": finding, "affects": q["affects"],
           "measure_mismatch": sorted(different_measure),
           "missing": sorted(needed - used), "counter_sources": sorted(checks)}
    if q["affects"] is None:
        return dict(out, branch="note", reason="参考に限定。未確認を残して独立作業を継続")
    if finding == "refuted":
        return dict(out, branch="revise", reason="反証あり。採用案を見直し、前提を変えたら別版で再照合")
    if finding == "supported" and checks:
        return dict(out, branch="reuse", reason="同条件で必要な原本と反例を照合済み。再検索は不要")
    if finding == "conflict":
        choices, gap = ["compare"], "反対の記録を版・条件・観測先ごとに比較"
    elif finding == "supported":
        choices, gap = ["counter"], "反例・制限条件の原記録を確認"
    else:
        choices, gap = [kind, "compare"], "対象条件で不足する原本を確認"
    method = next((m for m in choices if m in allowed and m not in tried), None)
    if not left or not method:
        why = ("残枠不明" if left is None else "残枠なし") if not left else "未試行で利用可能な手段なし"
        return dict(out, branch="hold", reason=why, resume=gap)
    return dict(out, branch="lookup" if method == "primary" else "deepen", method=method, reason=gap)


def route(plan, snap, *, search=False, strict_reset=False):
    """The unit is one plan/run and target, not a project-wide lock."""
    result = review(plan, snap, strict_reset=strict_reset)
    states = result["states"]
    proposed = names(snap.get("proposed", []), read(ROOT / "docs/design/process.json")["components"], "proposed")
    queries, facts = plan.get("questions", {}), snap.get("inquiries", {})
    require(isinstance(facts, dict) and facts.keys() <= queries.keys(), "unknown question")
    decisions, blocked, work = {}, {}, {}
    suggestions = snap.get("suggestions", {})
    require(isinstance(suggestions, dict) and suggestions.keys() <= queries.keys()
            and all(text(v) for v in suggestions.values()), "unknown suggestion")
    for key, q in queries.items():
        if q["affects"] is not None and q["affects"] not in states:
            continue
        d = decisions[key] = research(q, facts.get(key, {}))
        if key in suggestions and suggestions[key] != d.get("method", d["branch"]):
            d["review_suggestion"] = suggestions[key]
        if search and d["branch"] in ("lookup", "deepen"):
            from research_quality.retrieval import lookup
            d["leads"] = lookup(q["at"], q["claim"] + " " + q["counter"])
        if d["branch"] in ("reuse", "note"):
            continue
        if d["branch"] == "revise":
            d["back"] = "spec"
        elif "research" not in plan["steps"]:
            d["back"] = "replan"
        else:
            d["back"] = "research"
        blocked.setdefault(q["affects"], []).append(key)
    # An omission, a risk flag or the absence of a question is not a recorded decision.
    if ("spec" in states and not any(q["affects"] for q in queries.values())
            and ("research" in plan["omitted"] or
                 set(plan["risks"]) & {"uncertain", "component", "irreversible"})):
        decisions["scope_check"] = dict(branch="define", affects="spec", reason=guidance(plan))
        blocked.setdefault("spec", []).append("scope_check")
    # Preserve receipt history. Only mark the affected branch and downstream here.
    for step, row in states.items():
        causes = set(blocked.get(step, []))
        for parent in plan["depends"][step]:
            causes.update(work[parent]["questions"])
        status = row["state"]
        if causes:
            action = "review_question"
        elif status in ("unstarted", "rework") and step in ("release", "monitor", "judge", "audit"):
            action = "separate_review"
        elif status in ("unstarted", "rework"):
            action = "candidate"
        elif status == "received":
            action = "recorded"
        elif status in ("dependency", "held", "awaiting_receipt", "running"):
            action = "wait"
        else:
            action = "reconcile"
        work[step] = {"state": status, "action": action, "questions": sorted(causes),
                      "owner": plan["steps"][step]["owner"]}
        for field in ("waiting_for", "hold_reason", "pending_recipients"):
            if field in row:
                work[step][field] = row[field]
    candidate = [k for k, v in work.items() if v["action"] == "candidate"]
    for k in candidate:
        work[k].update({field: plan["steps"][k][field] for field in ("input", "done", "back")})
    return {"mode": "review-only", "plan": snap["plan"], "run": snap["run"], "target": snap["target"],
            "guidance": guidance(plan), "questions": decisions, "steps": work,
            "candidates": candidate, "review_proposals": {
                k: work[k]["action"] if k in work else ("outside_target" if k in plan["steps"] else "outside_plan") for k in proposed if k not in candidate},
            **{field: result[field] for field in ("returns", "excluded_returns", "unresolved_returns")}}


def demo(plan):
    version = revision(plan)
    snap = dict(plan=version, run="demo", target="judge", as_of=60, covered=list(plan["depends"]),
                attempts=[], proposed=["test", "integrate", "judge"])
    for i, step in enumerate(("scope", "research", "spec", "design", "simulate", "incident",
                              "derive", "red", "build")):
        snap["attempts"].append(dict(plan=version, run="demo", step=step, id="1",
                                     start=3*i, delivered=3*i+1, received=3*i+2))
    q = plan["questions"]["cap"]
    snap["suggestions"] = {"cap": "reuse"}
    record = dict(claim=q["claim"], measure=q["measure"].copy(), source="runner", kind="observation", target=["fixture", "r2", "linux"],
                  measured=True, current=True, counter=None, locator="fixture/runner#1")
    snap["inquiries"] = {"cap": dict(remaining=1, allowed=["observation"], records=[
        record, dict(record, source="receiver", target=["fixture", "r1", "linux"],
                     locator="fixture/receiver#old", counter=q["counter"])])}
    return snap


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=SAMPLE)
    parser.add_argument("--search", action="store_true", help="include local, unverified leads for open inquiries")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--snapshot", type=Path)
    group.add_argument("--demo", action="store_true")
    args = parser.parse_args()
    try:
        plan = compile_plan(read(args.config))
        output = {"plan": revision(plan)}
        if args.demo:
            require(args.config == SAMPLE, "demo only supports questions.json")
            snap = demo(plan)
            output.update(synthetic=True, snapshot=snap, result=route(plan, snap, search=args.search))
        if args.snapshot:
            output = route(plan, read(args.snapshot), search=args.search)
        print(json.dumps(output, indent=2, ensure_ascii=False))
    except (KeyError, TypeError, ValueError, OSError) as error:
        parser.error(str(error))
