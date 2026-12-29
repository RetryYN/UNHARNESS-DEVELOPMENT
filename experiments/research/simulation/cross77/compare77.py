"""Replay predictions against SQLite and, optionally, run all ten external tools."""
from collections import Counter
from fractions import Fraction
import json
from pathlib import Path
import subprocess
import sys

from forecast77 import cases, forecast, MODES, ORDERS, snapshot
from ledger77 import observe

HERE = Path(__file__).resolve().parent
ORDER_TOOLS = ("spin", "alloy", "jpf", "coyote", "simgrid", "z3", "cvc5", "ortools")
PROB_TOOLS = ("prism", "storm")


def replay(extended):
    counts = {}
    signatures = {mode:dict(starts=[], mutant=[]) for mode in MODES}
    examples = {}
    for mode, label, trace, spare in cases(extended):
        previous = snapshot(trace, spare)
        proposal = forecast(trace, spare)
        current = proposal["start"]
        actual, settled = observe(trace, spare)
        bucket = counts.setdefault(mode, Counter())
        bucket.update(rows=1, settled=settled, starts=int(actual is not None),
                      snapshot_fp=int(previous and actual is None),
                      snapshot_fn=int(not previous and actual is not None),
                      at_request_fp=int(current is not None and actual is None),
                      at_request_fn=int(current is None and actual is not None),
                      wrong_step=int(current != actual))
        if current != actual:
            raise ValueError((mode, trace, proposal, actual))
        if (mode, label) in {("live_slot","FPRC"), ("live_slot","FPCR"),
                             ("stale_slot","FCPR"), ("FPCRRD","FPCRDR"), ("PCRRD","PCDRR")}:
            examples[trace] = dict(snapshot=previous, forecast=proposal, observed_step=actual)
        if not extended:
            if actual is not None:
                signatures[mode]["starts"].append(label)
            if forecast(trace, spare, skip_child=True)["start"] is not None:
                signatures[mode]["mutant"].append(label)
    total = Counter()
    for row in counts.values():
        total.update(row)
    if total["rows"] != (3660 if extended else 96) or not 0 < total["starts"] < total["rows"]:
        raise ValueError(total)
    return dict(groups=counts, total=total, examples=examples), signatures


def mass(order, w):
    weights = dict(F=1, P=1, C=1, R=w)
    p = Fraction(1)
    for event in order:
        p *= Fraction(weights[event], sum(weights.values()))
        del weights[event]
    return p


def probabilities(signatures):
    result = {}
    for scenario, w in (("uniform",1), ("early_retry",3)):
        dist = {order:mass(order, w) for order in ORDERS}
        if sum(dist.values()) != 1:
            raise ValueError(dist)
        result[scenario] = {
            mode:{key:str(sum((dist[o] for o in orders), Fraction(0))) for key,orders in rules.items()}
            for mode,rules in signatures.items()}
    return result


def external(tool):
    args = (["constraints77.py",tool] if tool in ("z3","cvc5","ortools") else [tool+"77.py"])
    return json.loads(subprocess.check_output([sys.executable,"-B",*args], cwd=HERE,
                                              timeout=240, text=True))


def close(expected, actual):
    if isinstance(expected, dict):
        return (isinstance(actual, dict) and expected.keys() == actual.keys()
                and all(close(v, actual[k]) for k,v in expected.items()))
    return type(actual) is float and abs(float(Fraction(expected)) - actual) <= 1e-8


def compare(live=False):
    base, signature = replay(False)
    extra, _ = replay(True)
    result = dict(base=base, extra=extra, orders=signature, probabilities=probabilities(signature))
    if live:
        matched = {}
        for tool in (*ORDER_TOOLS, *PROB_TOOLS):
            actual = external(tool)
            if tool in ORDER_TOOLS:
                if actual != signature:
                    raise ValueError((tool, actual, signature))
                matched[tool] = "same start sets for 96 orders per rule"
            else:
                if not close(result["probabilities"], actual):
                    raise ValueError((tool, actual, result["probabilities"]))
                matched[tool] = "16 probabilities within 1e-8"
            print(tool, matched[tool], file=sys.stderr, flush=True)
        result["checked"] = matched
    return result


if __name__ == "__main__":
    print(json.dumps(compare("--live" in sys.argv), ensure_ascii=False, sort_keys=True, indent=2))
