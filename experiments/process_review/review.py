"""Read-only replay of normalized attempt snapshots against process_plan.py.

Thin re-export shim; implementation lives in tools/process_review.py.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
from process_review import (  # noqa: E402,F401
    compile_plan,
    delta,
    read,
    receipt_matches,
    reconcile,
    replay_returns,
    require,
    return_status,
    review,
    revision,
    sample,
    scope,
    text,
)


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
