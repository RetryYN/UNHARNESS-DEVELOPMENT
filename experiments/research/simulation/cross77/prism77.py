"""PRISM 4.12. Measure first-retry probabilities in an absorbing chain."""
from fractions import Fraction
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from optional_inputs import source as model_source
import re
import subprocess
import tempfile


def run():
    labels, questions = [], []
    for child in ("live", "stale"):
        for slot in ("slot", "full"):
            for rule in ("starts", "mutant"):
                guards = ["done", "f=0", "p=0", "true" if slot == "slot" else "false"]
                if rule == "starts":
                    guards.append("c=0" if child == "live" else "false")
                labels.append((f"{child}_{slot}", rule))
                questions.append("P=? [ F (" + " & ".join(guards) + ") ]")
    model = model_source("cross77/Orders.pm")
    result = {}
    with tempfile.TemporaryDirectory() as tmp:
        query = Path(tmp, "start.props")
        query.write_text("\n".join(questions) + "\n")
        for name, w in (("uniform", 1), ("early_retry", 3)):
            report = subprocess.check_output([os.environ.get("PRISM", "prism"), model,
                        query, "-const", f"w={w}", "-exact"], text=True, cwd=tmp, timeout=60)
            values = re.findall(r"^Result[^:\n]*: ([^\s]+)", report, re.M)
            if "Error:" in report or len(values) != len(labels):
                raise RuntimeError(report)
            result[name] = {}
            for (mode, key), value in zip(labels, values, strict=True):
                result[name].setdefault(mode, {})[key] = float(Fraction(value))
    return result


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True))
