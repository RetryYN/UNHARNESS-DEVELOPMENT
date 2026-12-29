"""Run named test files of the current checkout and keep their IDs and results for pr_check.py.
This executes repository code. Use it only in a trusted, clean worktree of the version under review.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from uuid import uuid4

DOCS = "tools/check_vmodel_docs.py"


def _python(path, out):
    """Child process: the test file's folder comes first on the path, as when it is run directly."""
    import unittest

    class Result(unittest.TextTestResult):
        states = {}

        def note(self, test, state):
            key = ".".join(test.id().split(".")[-2:])
            # A failed subtest or cleanup is not overwritten by a later success.
            if self.states.get(key) != "fail":
                self.states[key] = state

        def addSuccess(self, test):
            super().addSuccess(test)
            self.note(test, "pass")

        def addFailure(self, test, err):
            super().addFailure(test, err)
            self.note(test, "fail")

        def addError(self, test, err):
            super().addError(test, err)
            self.note(test, "fail")

        def addSkip(self, test, reason):
            super().addSkip(test, reason)
            self.note(getattr(test, "test_case", test), "skip")

        def addSubTest(self, test, subtest, err):
            super().addSubTest(test, subtest, err)
            if err:
                self.note(test, "fail")

        def addExpectedFailure(self, test, err):
            super().addExpectedFailure(test, err)
            self.note(test, "skip")

        def addUnexpectedSuccess(self, test):
            super().addUnexpectedSuccess(test)
            self.note(test, "fail")

    def cases(suite):
        for item in suite:
            yield from cases(item) if isinstance(item, unittest.TestSuite) else [item]

    sys.path.insert(0, str(Path(path).resolve().parent))
    tests = unittest.defaultTestLoader.loadTestsFromName(Path(path).stem)
    selected = [".".join(case.id().split(".")[-2:]) for case in cases(tests)]
    done = unittest.TextTestRunner(resultclass=Result).run(tests)
    Path(out).write_text(json.dumps({"selected": selected, "events": list(Result.states.items())}), "utf8")
    sys.exit(not done.wasSuccessful())


def _node(text):
    """Top-level TAP results. A failed nested test already fails its parent."""
    events = []
    for bad, name, mark in re.findall(r"^(not )?ok \d+ - (.*?)(?: # (SKIP|TODO).*)?$", text, re.M):
        name = re.sub(r"\\(.)", r"\1", name)
        events.append([name, "skip" if mark else "fail" if bad else "pass"])
    return {"selected": [name for name, _ in events], "events": events}


def record(root, suite, source):
    git = lambda *args: subprocess.check_output(["git", *args], cwd=root, text=True).strip()
    state = lambda: (git("rev-parse", "HEAD"), git("status", "--porcelain", "--untracked-files=all"))
    now = lambda: datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    before = state()
    row = {"suite": suite, "commit": before[0], "tree": git("rev-parse", "HEAD^{tree}"),
           "parents": git("rev-parse", "HEAD^@").split(), "attempt": uuid4().hex,
           "source": source, "at": now()}
    if suite.endswith(".py"):
        runtime = "Python " + platform.python_version()
        with TemporaryDirectory() as folder:
            out = Path(folder) / "events.json"
            command = [sys.executable, "-B", "-X", "utf8", *([suite] if suite == DOCS else
                                                              [Path(__file__).resolve(), "--child", suite, out])]
            done = subprocess.run(command, cwd=root, capture_output=True)
            data = json.loads(out.read_text("utf8")) if out.exists() else {"selected": [], "events": []}
    else:
        runtime = "Node " + subprocess.check_output(["node", "--version"], text=True).strip()
        done = subprocess.run(["node", "--test", "--test-reporter=tap", suite], cwd=root, capture_output=True)
        data = _node(done.stdout.decode("utf8").replace("\r\n", "\n"))
    row |= data | {"env": {"os": platform.system(), "runtime": runtime}, "exit": done.returncode,
                   "clean": before == state() and not before[1], "ended": now()}
    return row


if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        _python(*sys.argv[2:])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suites", nargs="+", help="Test files relative to the repository root")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--source", default="手元", help="Who ran it, without personal or session details")
    parser.add_argument("--out", type=Path, required=True, help="New file outside the worktree")
    args = parser.parse_args()
    if args.out.resolve().is_relative_to(args.root.resolve()):
        parser.error("--out must be a new file outside the worktree")
    try:
        # Taken before the tests start, so a run at the same time cannot replace this result or lose its own.
        # Ending early leaves an empty file, which pr_check.py refuses to read.
        out = args.out.open("x", encoding="utf8")
    except FileExistsError:
        parser.error("--out must be a new file outside the worktree")
    with out:
        rows = [record(args.root, suite, args.source) for suite in args.suites]
        json.dump({"runs": rows}, out, ensure_ascii=False, indent=1)
    for row in rows:
        counts = {s: sum(e[1] == s for e in row["events"]) for s in ("pass", "fail", "skip")}
        print(row["suite"], counts, "exit", row["exit"], "clean" if row["clean"] else "NOT CLEAN")
    sys.exit(any(row["exit"] or not row["clean"] for row in rows))
