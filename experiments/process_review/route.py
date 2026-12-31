"""Review AI proposals against the frozen plan, receipts and research. Never executes.

Thin re-export shim; implementation lives in tools/process_route.py.
"""
import argparse
import json
import sys
from pathlib import Path

from review import ROOT, compile_plan, read, require, review, revision, text
from process_plan import guidance, names, valid_measure

sys.path.insert(0, str(ROOT / "experiments"))
from research_quality.evidence import Observation, assess

from process_route import METHODS, SAMPLE, demo, research, route as _route


def route(plan, snap, *, search=False, strict_reset=False, catalog=None, lookup=None):
    """Delegate to tools/process_route.py while keeping optional retrieval lazy."""
    if search and lookup is None:
        def _lazy_lookup(at, query):
            from research_quality.retrieval import lookup as _lookup
            return _lookup(at, query)

        lookup = _lazy_lookup
    return _route(plan, snap, search=search, strict_reset=strict_reset,
                  catalog=catalog, lookup=lookup)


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
