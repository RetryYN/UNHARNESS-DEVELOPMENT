"""Transport finite inputs to TLC and verify completion of its state graph."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from optional_inputs import source as model_source
import re
import shutil
import subprocess
import tempfile

_CONFIG = """CONSTANT Cases <- Data
INIT Init
NEXT Next
INVARIANT Exact Policy OutputSafe
"""


def _tuple(items):
    return "<<" + ",".join(items) + ">>"


def _vector(values, known=False):
    if len(values) != 4:
        raise ValueError("expected four counters")
    encoded = []
    for value in values:
        if value is None and not known:
            encoded.append("1000")
        elif type(value) is int and 0 <= value <= 999:
            encoded.append(str(value))
        else:
            raise ValueError("invalid counter")
    return _tuple(encoded)


def _sample(case):
    catalogue, budget = case["catalogue"], case["budget"]
    if len(catalogue) != 4 or type(budget) is not int or budget not in (0, 1):
        raise ValueError("expected four hypotheses and a binary budget")
    predictions = _tuple(_vector(v, known=True) for v in catalogue)
    observations = ",".join(f"{k} |-> {_vector(case[k])}" for k in ("row", "link", "receiver"))
    return f"[catalogue |-> {predictions},{observations},budget |-> {budget}]"


def _read(log, lines, count):
    stats = re.search(r"([\d,]+) states generated, ([\d,]+) distinct states found, 0 states left on queue\.", log)
    diameter = re.search(r"The depth of the complete state graph search is (\d+)\.", log)
    if not stats or not diameter or "Model checking completed. No error has been found." not in log:
        raise RuntimeError("invalid or incomplete TLC result")
    states, distinct = (int(s.replace(",", "")) for s in stats.groups())
    depth = int(diameter[1])
    outcomes = [None] * count
    for line in lines:
        match = re.fullmatch(
            r'<<"RESULT76",\s*(\d+),\s*"(candidate|ambiguous|unmodeled|missing)",'
            r'\s*(\d+),\s*"(none|link|receiver)">>', line.strip())
        if not match:
            raise RuntimeError("invalid or incomplete TLC result")
        number, status, mask, probe = match.groups()
        index = int(number) - 1
        if not 0 <= index < count or outcomes[index] is not None:
            raise RuntimeError(f"unexpected or non-unique terminal state {number}")
        outcomes[index] = [status, int(mask), probe]
    if None in outcomes:
        raise RuntimeError("incomplete TLC result set")

    # Each phase has 16 subsets, 32 observation edges, and a reset or halt.
    # TLC counts each initial state and each generated edge, including stutters.
    phases = count + sum(row[2] != "none" for row in outcomes)
    expected = (count + 33 * phases, 16 * phases, 10 if phases > count else 5)
    if (states, distinct, depth) != expected:
        raise RuntimeError(f"incomplete or divergent TLC graph {(states, distinct, depth)} vs {expected}")
    return dict(outcomes=outcomes, states=states, distinct=distinct, depth=depth)


def contract():
    return model_source("polish76/Contract76.tla")


def run(cases, jar):
    """Model-check a nonempty batch with the supplied local tla2tools.jar."""
    if not cases:
        raise ValueError("TLC requires at least one case")
    data = _tuple(_sample(case) for case in cases)
    with tempfile.TemporaryDirectory(prefix="tlc76-") as tmp:
        work = Path(tmp).resolve()
        shutil.copyfile(contract(), work / "Contract76.tla")
        (work / "Batch.tla").write_text(
            f"---- MODULE Batch ----\nEXTENDS Contract76\nData == {data}\n====\n",
            encoding="ascii")
        (work / "Batch.cfg").write_text(_CONFIG, encoding="ascii")
        command = [
            "java", "-XX:-UsePerfData", "-XX:+UseParallelGC", "-XX:ActiveProcessorCount=2",
            "-Xmx512m", f"-Djava.io.tmpdir={work}", f"-Duser.home={work}", "-Duser.language=en",
            "-Duser.country=US", "-cp", str(Path(jar).resolve(strict=True)), "tlc2.TLC",
            "-workers", "1", "-fp", "0", "-seed", "76", "-userFile", "answers", "Batch",
        ]
        process = subprocess.run(command, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 text=True, timeout=120)
        if process.returncode:
            raise RuntimeError("invalid or incomplete TLC result")
        return _read(process.stdout, (work / "answers").read_text().splitlines(), len(cases))
