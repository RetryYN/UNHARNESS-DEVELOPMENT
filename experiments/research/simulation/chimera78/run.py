"""Replay recorded external answers or actually execute SPIN and Storm."""
import argparse
import json

import bridge
import grade
import model
from ledger77 import observe


def legacy():
    rows, starts = 0, 0
    for extended in (False, True):
        for _, _, trace, spare in model.forecast77.cases(extended):
            inp = dict(groups=list(trace),spare=spare,until=len(trace),weight=1)
            predicted = model.forecast77.forecast(trace,spare)["start"] or 0
            actual = observe(trace,spare)[0] or 0
            if not (predicted == actual == model.linear(inp)
                    and model.chimera(inp)["possible"] == model.chimera(inp,fast=False)["possible"] == [actual]):
                raise ValueError(("77 regression",trace,spare))
            rows += 1
            starts += actual > 0
    if rows != 3756 or starts != 966:
        raise ValueError("77 coverage changed")
    return dict(rows=rows,starts=starts,changed=0)


def evaluate(live):
    report = {}
    for name in ("dev","holdout"):
        inputs = grade.rows(name)
        if len(inputs) != (40 if name=="dev" else 96):
            raise ValueError("case count changed")
        refs = grade.external(inputs) if live else grade.rows("results")[name]["refs"]
        report[name] = dict(refs=refs, **grade.grade(inputs,refs))
    report["previous"] = dict(at33=legacy(), integrated=bridge.check())
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    args = parser.parse_args()
    result = evaluate(args.live)
    if not args.live and result != grade.rows("results"):
        raise ValueError("replay changed")
    print(json.dumps(result, sort_keys=True, separators=(",",":")))
