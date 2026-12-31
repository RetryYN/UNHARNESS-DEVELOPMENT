"""Run offline Linux regressions outside design.yml. No approval or merge operations."""
from concurrent.futures import ThreadPoolExecutor
from glob import escape
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
# Synchronized writers to one UNHARNESS ledger (9, 5, 9 and 9 processes respectively).
SERIAL = {f"experiments/independent/test_{name}.py" for name in
          ("contention", "pr_process", "soak", "machine_soak")}
# Long files start first, or the other workers wait for them at the end. A missing one is ignored.
LONGEST = (
    "experiments/reserve/test_controllers.py",
    "experiments/reserve/test_connect.py",
    "experiments/independent/test_pr_check.py",
)
TOOLS_LONGEST = (
    "tools/test_development_gui.py",
    "tools/test_worker_dispatch.py",
    "tools/test_mandate_dispatch.py",
    "tools/test_development_supervisor.py",
)
# Test-free helper modules named test_*.py that are imported by a contract suite.
TOOLS_SUPPORT = {"tools/test_workers.py": "tools/test_workers_contract.py"}
# These probes need separately prepared binaries, sources or SDKs. Never install them from a PR.
EXTERNAL = {"experiments/provenance/test_compare.py"} | {
    f"experiments/reuse/test_{name}.py" for name in
    ("format", "information", "inspector", "ledger", "mcp", "queue", "stripe_mock", "transfer")
}
# Existing environment-dependent tests. A skip is visible and is never a case pass.
OPTIONAL = {
    "experiments/independent/test_reconnect.py": ("Linux, CPython 3.12+ and the optional MCP SDK", 5),
    "experiments/independent/test_silent_link.py": ("Linux, CPython 3.12+, unprivileged namespaces, iproute2 and netem", 8),
    "experiments/resume/test_resume.py": ("meter.py uses Windows x64 Job Objects", 1),
    "experiments/independent/test_machine_soak.py": ("Windows counters", 1),
    "experiments/independent/test_supervised.py": ("optional MCP", 2),
    "modules/design_cycle/test_probes.py": ("FFmpeg tools required", 1),
    "unharness/test_runtime.py": ("optional MCP test SDK", 1),
}


def suites(paths):
    python, node = [], []
    for path in sorted(paths):
        p = Path(path)
        if p.match("test_*.py") and path not in EXTERNAL:
            python.append(path)
        elif path.endswith((".test.ts", ".test.mjs")):
            if p.parent != Path("unharness") or not path.endswith(".test.ts"):
                node.append(path)
    for group, prefix in ((python, "unharness/"), (python, "experiments/"), (python, "modules/"),
                          (node, "uncode/"), (node, "experiments/"), (node, "modules/")):
        if not any(path.startswith(prefix) for path in group):
            raise ValueError(f"No tests collected for {prefix}")
    return python, node


def python_suite(path, done):
    # One interpreter per file: several experiments import modules with the same name.
    p = Path(path)
    tests = unittest.defaultTestLoader.discover(str(p.parent), pattern=escape(p.name))
    expected = tests.countTestCases()
    result = unittest.TextTestRunner(verbosity=2).run(tests)
    reason, limit = OPTIONAL.get(path, (None, 0))
    if len(result.skipped) > limit or any(why != reason for _, why in result.skipped):
        print(f"Unexpected skip: {path} {result.skipped}")
        return 1
    if not expected or result.testsRun != expected or result.expectedFailures or not result.wasSuccessful():
        return 1
    Path(done).write_text(json.dumps([expected, len(result.skipped)]), encoding="utf8")
    return 0


def node_suite(paths):
    with tempfile.TemporaryDirectory() as tmp:
        events = Path(tmp) / "events.jsonl"
        summaries = Path(tmp) / "summaries.jsonl"
        subprocess.run(["node", "--test", "--test-concurrency=2",
                        "--test-reporter=spec", "--test-reporter-destination=stdout",
                        "--test-reporter=./tools/pr_completion.mjs",
                        f"--test-reporter-destination={summaries}",
                        "--test-reporter=./experiments/independent/case_reporter.mjs",
                        f"--test-reporter-destination={events}", *paths], cwd=ROOT, check=True)
        # A child exiting with status zero may still have passed some cases.
        completed = [json.loads(line) for line in summaries.read_text(encoding="utf8").splitlines()]
        if sorted(completed) != sorted(Path(path).as_posix() for path in paths):
            raise ValueError(f"Incomplete Node suites: expected {paths}, completed {completed}")
        check_events(paths, events.read_text(encoding="utf8").splitlines())


def check_events(paths, lines):
    seen = set()
    for line in lines:
        path, name, state = json.loads(line)
        if state != "pass":
            raise ValueError(f"{path}: {name}: {state}")
        if name != path:  # An empty Node file may emit only a file wrapper.
            seen.add(Path(path).as_posix())
    paths = {Path(path).as_posix() for path in paths}
    if seen != paths:
        raise ValueError(f"Unexpected or missing Node suites: {seen ^ set(paths)}")


def run(path, skips=None, logs=None):
    # An imported module or a test can exit(0) before unittest finishes.
    with tempfile.TemporaryDirectory() as tmp:
        done = Path(tmp) / "done"
        started = time.monotonic()
        result = subprocess.run([sys.executable, "-B", __file__, path, done], cwd=ROOT,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        log = (f"--- {path} (exit {result.returncode}, {time.monotonic() - started:.1f}s)\n"
               f"{result.stdout.decode('utf8', 'replace')}\n")
        incomplete = result.returncode == 0 and not done.is_file()
        if incomplete:
            log += f"Incomplete test run: {path}\n"
        if logs is None:
            print(log, end="", flush=True)
        else:  # The caller prints it in a fixed order.
            logs[path] = log
        if incomplete:
            return 1
        if result.returncode == 0 and skips is not None:
            expected, skipped = json.loads(done.read_text(encoding="utf8"))
            if skipped:
                skips[path] = (expected, skipped)
        return result.returncode


def main():
    tag = os.environ.pop("UNHARNESS_CI_SUITE_TAG", "")  # Do not pass it to test processes.
    paths = subprocess.check_output(
        ["git", "ls-files", "-z", "--", "experiments", "unharness", "modules", "uncode"],
        cwd=ROOT).decode().split("\0")[:-1]
    python, node = suites(paths)
    if absent := sorted(SERIAL.difference(python)):  # Renamed, it would run beside the others.
        raise ValueError(f"Not collected, update SERIAL: {absent}")
    print("Separate environment:", *sorted(EXTERNAL.intersection(paths)), sep="\n", flush=True)
    skips, logs = {}, {}
    failed = [path for path in python if path in SERIAL and run(path, skips)]
    order = lambda path: LONGEST.index(path) if path in LONGEST else len(LONGEST)
    # Node holds one worker until it ends, so two would leave a single one for Python.
    with ThreadPoolExecutor(max_workers=max(2, min(4, os.cpu_count() or 1))) as pool:
        js = pool.submit(node_suite, node)
        jobs = {path: pool.submit(run, path, skips, logs)
                for path in sorted(python, key=order) if path not in SERIAL}
        # Print in collection order, not completion order. The public log keeps only the "Ran"
        # lines, so their position is what ties each duration to its file.
        for path in python:
            if path in jobs:
                if jobs[path].result():
                    failed.append(path)
                print(logs.pop(path, ""), end="", flush=True)
    # Both workers have stopped writing. Use collection order even if Node also failed.
    if tag and failed:
        for index, path in enumerate(python, 1):
            if path in failed:
                print(f"{tag}{index}", flush=True)
    js.result()
    skipped = sum(n for _, n in skips.values())
    all_skipped = sorted(p for p, (total, n) in skips.items() if total == n)
    print(f"Python skipped: {skipped}, all skipped: {all_skipped}")
    print(f"Python files: {len(python)}, Node files: {len(node)}, failed: {failed}")
    return int(bool(failed))


def tools_suites():
    python = sorted(p.relative_to(ROOT).as_posix()
                    for p in (ROOT / "tools").glob("test_*.py") if p.is_file())
    found = set(python)
    for helper, contract in TOOLS_SUPPORT.items():
        if helper in found:
            if contract not in found:
                raise ValueError(f"Missing contract suite for {helper}: {contract}")
            tests = unittest.defaultTestLoader.discover(
                str(ROOT / "tools"), pattern=escape(Path(helper).name))
            if tests.countTestCases() == 0:
                python.remove(helper)
    if not python:
        raise ValueError("No tests collected for tools/")
    return python


def tools_main():
    tag = os.environ.pop("UNHARNESS_CI_SUITE_TAG", "")  # Do not pass it to test processes.
    python = tools_suites()
    order = lambda path: (
        TOOLS_LONGEST.index(path) if path in TOOLS_LONGEST else len(TOOLS_LONGEST),
        path,
    )
    skips = {}
    max_workers = min(4, os.cpu_count() or 1)
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        jobs = {path: pool.submit(run, path, skips) for path in sorted(python, key=order)}
        failed = [path for path, job in jobs.items() if job.result()]
    # All workers have stopped writing. Use collection order.
    if tag and failed:
        for index, path in enumerate(python, 1):
            if path in failed:
                print(f"{tag}{index}", flush=True)
    skipped = sum(n for _, n in skips.values())
    all_skipped = sorted(p for p, (total, n) in skips.items() if total == n)
    print(f"Python skipped: {skipped}, all skipped: {all_skipped}")
    print(f"Python files: {len(python)}, failed: {failed}")
    return int(bool(failed))


if __name__ == "__main__":
    if len(sys.argv) == 1:
        sys.exit(main())
    elif sys.argv[1:] == ["--tools"]:
        sys.exit(tools_main())
    elif len(sys.argv) == 3:
        sys.exit(python_suite(*sys.argv[1:]))
    else:
        sys.exit(f"Usage: {sys.argv[0]} [--tools | PATH DONE]")
