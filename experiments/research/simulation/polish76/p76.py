"""Run one deterministic P 3.1 schedule over every supplied finite case."""

import re
import subprocess
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from optional_inputs import source as model_source
from tempfile import TemporaryDirectory

def contract():
    # The negative control calls this adapter from an isolated, mutated copy.
    return model_source("polish76/Contract76.p")
FIELDS = ("delivered", "dropped", "pending", "sinkDropped")
RESULT = re.compile(
    r"<PrintLog> P76 ([0-9]+) (candidate|ambiguous|missing|unmodeled) "
    r"([0-9]|1[0-5]) (none|link|receiver)"
)


def _literal(vector, *, observed):
    if len(vector) != 4:
        raise ValueError("four counters required")
    fields = []
    for field, value in zip(FIELDS, vector):
        if observed and value is None:
            value = -1
        elif type(value) is not int or not 0 <= value <= 999:
            raise ValueError("invalid counter")
        fields.append(f"{field}={value}")
    return "(" + ",".join(fields) + ")"


def _driver(cases):
    lines = ["machine Batch { start state Init { entry {"]
    for idx, case in enumerate(cases):
        budget = case["budget"]
        if type(budget) is not int or budget not in (0, 1) or len(case["catalogue"]) != 4:
            raise ValueError("four hypotheses and a binary budget required")
        args = [_literal(v, observed=False) for v in case["catalogue"]]
        args.extend(_literal(case[k], observed=True) for k in ("row", "link", "receiver"))
        lines.append(f"classify({idx}, {', '.join(args)}, {budget});")
    lines.extend([f'print "P76END {len(cases)}";', "} } }", "test tcBatch [main=Batch]: { Batch };"])
    return "\n".join(lines) + "\n"


def _invoke(directory, *args):
    proc = subprocess.run(["p", *args], cwd=directory, capture_output=True, text=True, timeout=120)
    if proc.returncode:
        raise RuntimeError("P operation failed")
    return proc.stdout


def _parse(log, count):
    lines = log.splitlines()
    for marker in ("..... Found 0 bugs.", "..... Explored 1 schedule", ". Done"):
        if lines.count(marker) != 1:
            raise RuntimeError(f"incomplete P check, expected {marker}")
    printed = [line for line in lines if line.startswith("<PrintLog>")]
    if len(printed) != count + 1 or printed[-1] != f"<PrintLog> P76END {count}":
        raise RuntimeError("missing or unexpected P output")
    outcomes = []
    for index, line in enumerate(printed[:-1]):
        m = RESULT.fullmatch(line)
        if not m or m[1] != str(index):
            raise RuntimeError(f"invalid P output at row {index}")
        outcomes.append([m[2], int(m[3]), m[4]])
    return outcomes


def run(cases):
    driver = _driver(cases)
    with TemporaryDirectory(prefix="p76-") as tmp:
        directory = Path(tmp)
        (directory / "Contract76.p").write_bytes(contract().read_bytes())
        (directory / "Input.p").write_text(driver, encoding="ascii")
        build = _invoke(directory, "compile", "--pfiles", "Contract76.p", "Input.p",
                        "--projname", "Contract76")
        if "Compilation succeeded." not in build.splitlines():
            raise RuntimeError("P compilation incomplete")
        log = _invoke(directory, "check", "--testcase", "tcBatch", "--verbose",
                      "--schedules", "1", "--seed", "76", "--fail-on-maxsteps")
        outcomes = _parse(log, len(cases))
    return {"outcomes": outcomes, "checked": len(outcomes), "schedules": 1}
