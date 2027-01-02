"""Prints only names of tests, types of exceptions and line numbers of two files."""
import os, subprocess, sys, time, traceback, unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MUTANTS = [
    ("if self.asked >= start_by:", "if False:"),
    ('"TRIAL_RUN_JOB": self.mark', '"OTHER": self.mark'),
    ("start_new_session=True", "start_new_session=False"),
    ("int(session) == self.process.pid or", ""),
    (' or mark in Path(task, "environ").read_bytes()', ""),
    ('state not in (b"Z", b"X") and', ""),
    ("/task/[0-9]*\"", "/task/{pid}\""),
    ("signal.pidfd_send_signal(fd, signal.SIGKILL)", "pass"),
    ("return self.asked, self.returned", "return self.returned, self.returned"),
    ("return self.asked, self.returned", "return self.asked, self.asked"),
    ("return bool(self._live() or self._live())", "return False"),
]


class Result(unittest.TestResult):
    def startTest(self, test):
        super().startTest(test)
        self.began, self.bad = time.monotonic(), False

    def note(self, test, error):
        self.bad = True
        lines = [f"{Path(f.filename).name}:{f.lineno}" for f in traceback.extract_tb(error[2])
                 if Path(f.filename).name in ("trial_run.py", "test_trial_run.py")]
        part = [str(v)[:30] for v in getattr(test, "params", {}).values()] or [getattr(test, "_message", "")]
        name = getattr(test, "test_case", test)._testMethodName
        print("BAD", name, part if all(str(p).isascii() and len(str(p)) < 31 for p in part) else "", error[0].__name__, *lines)

    def addFailure(self, test, error):
        super().addFailure(test, error); self.note(test, error)

    def addError(self, test, error):
        super().addError(test, error); self.note(test, error)

    def addSubTest(self, test, sub, error):
        super().addSubTest(test, sub, error)
        if error: self.note(sub, error)

    def stopTest(self, test):
        print("bad" if self.bad else "ok ", test._testMethodName, round(time.monotonic() - self.began, 1), flush=True)


def tests(folder):
    sys.path.insert(0, folder)
    result, began = Result(), time.monotonic()
    unittest.defaultTestLoader.discover(folder, "test_trial_run.py").run(result)
    print("ran", result.testsRun, "seconds", round(time.monotonic() - began, 1), "python", sys.version_info[:3], "cpus", os.cpu_count())
    return not result.wasSuccessful()


def mutant(n):
    old, new = MUTANTS[n]
    source = Path("tools/trial_run.py").read_text()
    # Only the Linux class.
    a, b = source.index("class LinuxTree"), source.index("def checked_rule")
    assert old in source[a:b]
    at = Path(f"/tmp/m{n}"); (at / "tools").mkdir(parents=True); (at / "docs/governance").mkdir(parents=True)
    (at / "tools/trial_run.py").write_text(source[:a] + source[a:b].replace(old, new, 1) + source[b:])
    for name in "tools/test_trial_run.py", "docs/governance/supervisor-trial.md", "probe.py":
        (at / name).write_bytes(Path(name).read_bytes())
    try:
        found = subprocess.run([sys.executable, "-B", "probe.py", "one"], cwd=at, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=240)
        bad = sorted({line.split()[1] for line in found.stdout.decode().splitlines() if line.startswith("bad")})
    except subprocess.TimeoutExpired:
        bad = ["timeout"]
    return f"mutant {n} {'caught' if bad else 'SURVIVED'} {bad}"


mode = sys.argv[1]
if mode == "one":
    sys.exit(tests(os.path.abspath("tools")))
if mode == "mutants":
    with ThreadPoolExecutor(4) as lanes:
        for line in lanes.map(mutant, range(len(MUTANTS))): print(line, flush=True)
    sys.exit()
burn = [subprocess.Popen([sys.executable, "-c", "while 1: pass"]) for _ in range(4 * (mode == "loaded"))]
bad = sum(subprocess.run([sys.executable, "-B", __file__, "one"]).returncode for _ in range(3))
for p in burn: p.kill()
sys.exit(bool(bad))
