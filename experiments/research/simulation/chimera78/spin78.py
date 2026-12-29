"""Reachable first retry groups in the isolated AT-33 model. Requires SPIN and cc."""

import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from optional_inputs import source as model_source
import re
import subprocess
import tempfile


def _branch(index, row):
    if row.keys() != {"groups", "spare", "until", "weight"}:
        raise ValueError(f"invalid fields in row {index}")
    groups, spare, until = row["groups"], row["spare"], row["until"]
    if (not isinstance(groups, list) or type(spare) is not bool or type(until) is not int
            or any(not isinstance(g, str) or not re.fullmatch("[FPCXYRDV]{1,4}", g)
                   for g in groups) or sum(map(len, groups)) > 11):
        raise ValueError(f"invalid input in row {index}")
    # Only times within the observed trace are compared to the deadline.
    fields = [f"trial={index}", f"slot={int(spare)}", f"count={len(groups)}",
              f"deadline={min(len(groups), max(0, until))}"]
    fields.extend(f"cells[{4*i+j}]={ev}"
                  for i, group in enumerate(groups) for j, ev in enumerate(group))
    return ":: d_step { " + "; ".join(fields) + " }"


def run(rows):
    """Return the sorted sets of all reachable first starts. Zero means no start."""
    if not rows:
        return []
    branches = [_branch(i, row) for i, row in enumerate(rows)]
    with tempfile.TemporaryDirectory(prefix="spin78-") as directory:
        root = Path(directory)
        (root / "model.pml").write_bytes(model_source("chimera78/spin78.pml").read_bytes())
        (root / "inputs.inc").write_text("\n".join(branches) + "\n", encoding="ascii")
        subprocess.run([os.getenv("SPIN", "spin"), "-a", "model.pml"], cwd=root,
                       check=True, timeout=60)
        subprocess.run(["cc", "-DSAFETY", "-DPRINTF", "-DNOREDUCE", "-o", "pan", "pan.c"],
                       cwd=root, check=True, timeout=60)
        pan = subprocess.run(["./pan", "-n", "-b", "-m1024", "-w19"], cwd=root,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, check=True, timeout=60).stdout

    if ("Full statespace search" not in pan or not re.search(r"errors:\s*0\b", pan)
            or "Search not completed" in pan or "max search depth too small" in pan):
        raise RuntimeError("invalid or missing SPIN result")
    starts = [set() for _ in rows]
    for trial, first in re.findall(r"^AT33 (\d+) (\d+)$", pan, re.MULTILINE):
        i, t = int(trial), int(first)
        if not 0 <= i < len(rows) or t > len(rows[i]["groups"]):
            raise RuntimeError(f"invalid SPIN observation {i}, {t}")
        starts[i].add(t)
    if not all(starts):
        raise RuntimeError("invalid or missing SPIN result")
    return [sorted(times) for times in starts]
