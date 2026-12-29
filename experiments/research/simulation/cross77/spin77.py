"""Run with SPIN=/absolute/path/to/spin python3 spin77.py (also needs cc)."""
import itertools
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from optional_inputs import source as model_source
import re
import shutil
import subprocess
import tempfile

MODES = {"11": "live_slot", "01": "stale_slot", "10": "live_full", "00": "stale_full"}


def run():
    spin = shutil.which(os.environ.get("SPIN", "spin"))
    if not spin:
        raise FileNotFoundError("Set SPIN to the Spin executable")
    spin = str(Path(spin).resolve())

    with tempfile.TemporaryDirectory() as folder:
        shutil.copyfile(model_source("cross77/Orders.pml"), Path(folder, "Orders.pml"))

        def verify(*flags):
            for command in ([spin, *flags, "-a", "Orders.pml"],
                            ["cc", "-DSAFETY", "-DNOREDUCE", "-DPRINTF", "-o", "pan", "pan.c"]):
                subprocess.run(command, cwd=folder, check=True, timeout=30)
            return subprocess.check_output(["./pan", "-w16"], cwd=folder, text=True, timeout=30)

        report = verify()
        if "Search not completed" in report or not re.search(r"errors: 0$", report, re.M):
            raise RuntimeError("SPIN verification failed")
        challenge = verify("-DCHALLENGE")
        if not re.search(r"assertion violated\s+!\(unsafe\)", challenge):
            raise RuntimeError("SPIN verification failed")

    # Spin determines each outcome. Independently require every distinct prefix.
    prefixes = {"".join(p) for n in range(5) for p in itertools.permutations("FPCR", n)}
    result = {name: {"starts": [], "mutant": []} for name in MODES.values()}
    seen = set()
    for line in report.splitlines():
        if not line.startswith("ORDER "):
            continue
        _, mode, digits, flags = line.split()
        order = digits.translate(str.maketrans("12340", "FPCR-")).rstrip("-")
        if (mode, order) in seen or flags not in {"000", "110", "011"}:
            raise ValueError(line)
        seen.add((mode, order))
        if len(order) == 4:
            for key, bit in zip(("starts", "mutant"), flags[:2]):
                if bit == "1":
                    result[MODES[mode]][key].append(order)
    if seen != set(itertools.product(MODES, prefixes)):
        raise RuntimeError("Incomplete SPIN prefix coverage")
    for outcomes in result.values():
        for orders in outcomes.values():
            orders.sort()
    return result


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
