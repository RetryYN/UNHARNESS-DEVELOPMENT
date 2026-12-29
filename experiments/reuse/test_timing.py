"""AT-45. Compare the same two local suites, then vary waits on a separate synthetic clock."""
import json
import math
import re
import resource
import shutil
import statistics
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[2] / "tools"
sys.path.insert(0, str(TOOLS))
import run_regression

FILES = ("template_check", "destinations")
SUITES = {name: f"tools/test_{name}.py" for name in FILES} | {"batch": "tools/test_*.py"}
MODES = ("serial", "parallel", "batch")


def cpu():
    return sum(r.ru_utime + r.ru_stime for r in map(resource.getrusage,
               (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)))


def measure(mode):
    names = {"batch": ("batch",), "omit": FILES[:1]}.get(mode, FILES)
    before = cpu()
    start = perf_counter()
    with ThreadPoolExecutor(max_workers=2 if mode == "parallel" else 1) as pool:
        results = list(pool.map(run_regression.run, names))
    elapsed = (perf_counter() - start) * 1000
    consumed = (cpu() - before) * 1000
    errors, tests = [], 0
    for name, status, _, log in results:
        if status not in (0, 1) or b"ERROR:" in log or b"skipped=" in log:
            raise AssertionError((name, log))
        tests += int(re.search(rb"Ran (\d+) tests?", log)[1])
        errors.extend(re.findall(rb"^FAIL: (\w+)", log, re.MULTILINE))
        if bool(status) != (b"FAIL:" in log):
            raise AssertionError(log)
    return tests, sorted(errors), elapsed, consumed


def summarize(ms):
    return {"median_ms": round(statistics.median(ms), 2),
            "p90_ms": round(sorted(ms)[math.ceil(.9 * len(ms)) - 1], 2)}


def net_hours(other, *, queue=0, retry=0, conflict=0, merged=True):
    # The shortened branch and the other branch rejoin before the extra work.
    if not merged or None in (other, queue, retry, conflict):
        return None
    reference = max(20, other)
    candidate = max(12 + queue + retry, other) + 2 + 2 + 1 + conflict
    return reference - candidate


def eligible(hours, *, audits=True, missed=0, extra_flags=0, extra_rework=0):
    return hours is not None and hours > 0 and audits and not (missed or extra_flags or extra_rework)


class Timing(unittest.TestCase):
    def test_regression_subset(self):
        with TemporaryDirectory() as tmp, patch.object(run_regression, "ROOT", Path(tmp)), \
                patch.object(run_regression, "SUITES", SUITES):
            tools = Path(tmp) / "tools"
            tools.mkdir()
            for name in FILES:
                for prefix in ("", "test_"):
                    shutil.copyfile(TOOLS / f"{prefix}{name}.py", tools / f"{prefix}{name}.py")
            samples = {mode: [] for mode in MODES}
            for order in list(permutations(MODES)) * 2:
                for mode in order:
                    count, failures, wall, cost = measure(mode)
                    self.assertEqual((count, failures), (14, []))
                    samples[mode].append((wall, cost))
            for mode, pairs in samples.items():
                wall, cost = zip(*pairs)
                print(json.dumps(dict(mode=mode, n=len(wall), **summarize(wall),
                                      cpu_median_ms=round(statistics.median(cost), 2))), flush=True)

            # Change one temporary implementation at a time. Require named assertion failures.
            faults = [
                ("template_check", 'left[k]["origin"] != right[k]["origin"]', "False", b"test_origin_only"),
                ("destinations", "(?P<temporary>demoapp-migration)", "(?P<temporary>none)",
                 b"test_generated_only_temporary_origin"),
            ]
            for name, before, after, witness in faults:
                file = tools / f"{name}.py"
                original = file.read_text()
                self.assertEqual(original.count(before), 1)
                file.write_text(original.replace(before, after))
                for mode in (*MODES, "omit"):
                    count, failures, *_ = measure(mode)
                    self.assertEqual(count, 8 if mode == "omit" else 14)
                    if mode == "omit" and name == "destinations":
                        self.assertEqual(failures, [])
                    else:
                        self.assertIn(witness, failures)
                file.write_text(original)

    def test_joint_milestone(self):
        self.assertEqual([net_hours(x) for x in (12, 15, 16)], [3, 0, -1])
        self.assertEqual(net_hours(16, queue=1, retry=2), -1)  # Waits hidden by the parallel branch.
        self.assertEqual(net_hours(12, queue=1, retry=2, conflict=1), -1)
        for value in (net_hours(12, merged=False), net_hours(12, retry=None), net_hours(None)):
            self.assertIsNone(value)
            self.assertFalse(eligible(value))
        self.assertTrue(eligible(net_hours(12)))
        self.assertFalse(eligible(net_hours(15)))
        self.assertFalse(eligible(net_hours(16)))
        for change in ({"audits": False}, {"missed": 1}, {"extra_flags": 1}, {"extra_rework": 1}):
            self.assertFalse(eligible(net_hours(12), **change))


if __name__ == "__main__":
    unittest.main(verbosity=2)
