"""Compare tracked test declarations, the regression selector and fresh runner events.
Only run on a trusted checkout. Never run discovered code from consumer repositories.
"""
import argparse
import ast
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import platform
import re
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from uuid import uuid4

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
# The four agreed areas, independent of the selector and GitHub's smaller workflow.
AREAS = {"tools": ("tools", ".py"), "design_cycle": ("modules/design_cycle", ".py"),
         "unharness": ("unharness", ".test.ts"), "insight": ("modules/insight", ".test.mjs")}


@dataclass(frozen=True)
class Batch:
    tree: str
    attempt: str
    suite: str
    runtime: str
    shard: str


def compare(batch, source, selection, events, code=0):
    if not source or len(set(source)) != len(source):
        return "no_source"
    if Counter(selection) != Counter(source):
        return "selection_gap"
    if any(run != batch for run, _, _ in events):
        return "wrong_run"
    if Counter(key for _, key, _ in events) != Counter(source):
        return "event_gap"
    results = {state for _, _, state in events}
    if not results <= {"pass", "fail"}:
        return "incomplete"
    if "fail" in results:
        return "defect"
    return "interrupted" if code else "observed"


def selected(paths, pattern):
    spec = Path(pattern)
    return [p for p in paths if Path(p).parent == spec.parent and Path(p).match(spec.name)]


def declarations(path, text):
    if path.suffix == ".py":
        names = [f"{cls.name}.{fn.name}" for cls in ast.parse(text).body if isinstance(cls, ast.ClassDef)
                 for fn in cls.body if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and fn.name.startswith("test")]
    else:
        # This repository uses named, top-level node:test registrations.
        names = re.findall(r"""^test\((?:'([^'\\]+)'|"([^"\\]+)"),""", text, re.M)
        if len(names) != len(re.findall(r"^\s*test\s*[(.]", text, re.M)):
            raise ValueError(f"unsupported registration in {path}")
        names = [a or b for a, b in names]
    if not names or len(set(names)) != len(names):
        raise ValueError(f"missing or duplicate declaration in {path}")
    return names


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def verify(root, blobs):
    found = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("unexpected link")
        if path.is_file():
            content = path.read_bytes()
            found[path.relative_to(root).as_posix()] = hashlib.sha1(
                f"blob {len(content)}\0".encode() + content).hexdigest()
    if found != blobs:
        raise ValueError("export differs from Git tree")


def freeze(root, ref):
    tree = git("rev-parse", "--verify", "--end-of-options", ref+"^{tree}").decode().strip()
    blobs = {}
    for row in git("ls-tree", "-rz", tree).decode().split("\0")[:-1]:
        info, name = row.split("\t", 1)
        mode, kind, oid = info.split()
        if (mode, kind) != ("100644", "blob"):
            raise ValueError("fixture expects regular non-executable files")
        blobs[name] = oid
    with subprocess.Popen(["git", "archive", tree], cwd=ROOT, stdout=subprocess.PIPE) as proc:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tar:
            tar.extractall(root, filter="data")
        if proc.wait():
            raise ValueError("cannot export")
    verify(root, blobs)
    return tree, blobs


def registrations(root, files):
    """Account for the discovery helper without treating an arbitrary empty module as a suite."""
    result = {}
    for filename in files:
        path = Path(filename)
        body = (root / filename).read_text(encoding="utf8")
        # Discovery imports this runner because its name matches the glob. Its
        # contract cases are declared in a separate module. Keep both selected.
        if filename == "tools/test_workers.py" and "tools/test_workers_contract.py" in files:
            module = ast.parse(body)
            names = {node.name for node in module.body if isinstance(node, (ast.ClassDef, ast.FunctionDef))}
            if {"WorkerSuite", "in_workers"} <= names and not any(
                    isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test")
                    for node in ast.walk(module)):
                result[filename] = []
                continue
        result[filename] = declarations(path, body)
    return result


def python_events(folder, pattern, output):
    """Capture actual case IDs. A docstring can split a verbose status across lines."""
    import unittest

    records = []

    class Events(unittest.TestResult):
        def startTest(self, case):
            super().startTest(case)
            module, _, name = case.id().partition(".")
            records.append([f"{folder}/{module}.py", name, "incomplete"])

        def addSuccess(self, case):
            super().addSuccess(case)
            records[-1][-1] = "pass"

        def addFailure(self, case, error):
            super().addFailure(case, error)
            records[-1][-1] = "fail"

        def addSkip(self, case, reason):
            super().addSkip(case, reason)
            if records and records[-1][-1] == "incomplete":
                records[-1][-1] = "skip"

    # Another discovery (including the surrounding regression runner) may have
    # set the default loader's top-level directory to a different source tree.
    suite = unittest.TestLoader().discover(folder, pattern)
    result = suite.run(Events())
    with Path(output).open("x", encoding="utf8") as stream:
        json.dump(records, stream)
    return int(not result.wasSuccessful())


def run_batch(root, paths, batch, pattern):
    folder, suffix = AREAS[batch.suite]
    files = [p for p in paths if Path(p).parent == Path(folder) and p.endswith(suffix)
             and (suffix != ".py" or Path(p).name.startswith("test_"))]
    source = registrations(root, files)
    chosen = selected(paths, pattern)
    if not source or set(chosen) != set(source):
        raise ValueError(f"file selection mismatch for {batch.suite}")
    expected = [(p, name) for p in files for name in source[p]]
    index = [(p, name) for p in chosen for name in source[p]]
    if suffix == ".py":
        with TemporaryDirectory() as temp:
            output = Path(temp) / "events.json"
            cmd = [sys.executable, "-B", "-X", "utf8", str(Path(__file__).resolve()), "events",
                   folder, Path(pattern).name, str(output)]
            child = subprocess.run(cmd, cwd=root, capture_output=True, timeout=300)
            records = json.loads(output.read_bytes()) if output.is_file() else []
    else:
        cmd = ["node", "--test", "--test-reporter="+str(HERE / "case_reporter.mjs"), *chosen]
        child = subprocess.run(cmd, cwd=root, text=True, encoding="utf8", capture_output=True, timeout=120)
        records = [json.loads(line) for line in child.stdout.splitlines()]
    events = [(batch, (p, name), result) for p, name, result in records]
    verdict = compare(batch, expected, index, events, child.returncode)
    # Remove a real case in both downstream lists. The tracked declaration is still present.
    omitted = [x for x in events if x[1] != index[-1]]
    if compare(batch, expected, index[:-1], omitted) != "selection_gap":
        raise AssertionError("shared omission undetected")
    digest = lambda items: hashlib.sha256(json.dumps(sorted(items), ensure_ascii=False,
                                                    separators=(",", ":")).encode()).hexdigest()
    printout = dict(files=len(source), support=[p for p in files if not source[p]],
                    registered=len(expected), events=len(events),
                    registered_sha256=digest(expected), observed_sha256=digest([e[1] for e in events]),
                    outcomes=dict(Counter(e[-1] for e in events)), verdict=verdict)
    if verdict != "observed":
        printout["missing"] = sorted(set(expected) - {e[1] for e in events})[:4]
    if batch.suite == "unharness":
        printout["names_sha256"] = digest([name for _, name in expected])
    return printout


def registry(root):
    source = ast.parse((root/"tools/run_regression.py").read_text())
    assignments = [ast.literal_eval(n.value) for n in source.body if isinstance(n, ast.Assign)
                   and any(isinstance(k, ast.Name) and k.id == "SUITES" for k in n.targets)]
    if len(assignments) != 1 or assignments[0].keys() != {"design", *AREAS}:
        raise ValueError("review changed scope")
    return assignments[0]


def design_handoff(root, tree, blobs, target):
    """Compare the registered design job to the workflow, then collect its two receipts."""
    workflow = (root/".github/workflows/design.yml").read_text()
    candidates = re.findall(r"^\s+run: python3 -B ([\w./-]+\.py)$", workflow, re.M)
    if candidates != [target] or target not in blobs:
        raise ValueError("workflow and local registry do not agree")
    with TemporaryDirectory() as tmp:
        return json.loads(subprocess.check_output(
            [sys.executable, "-I", "-B", Path(__file__).resolve(), "receive", tmp, tree, target, candidates[0]],
            text=True, cwd=root))


def receive():
    # Import the trial helper and receiver from the exported tree.
    from dataclasses import replace
    sys.path.insert(0, str(Path('experiments/independent').resolve()))
    from handoff_trial import PROFILE, issue, h, dispatch, journal, deliver, recover, rt
    folder, tree, selected, observed = sys.argv[2:]
    directory = Path(folder)
    db = directory / 'host.db'
    expected = replace(PROFILE, dependency=tree, command=(selected,))
    ticket = issue(db, 'registry', profile=expected, publish=False)
    scope = replace(PROFILE, root=rt.ROOT.relative_to(Path.cwd()).as_posix(),
                    dependency=tree, command=(observed,))
    h.observe(db, ticket, scope, 1)
    result = dispatch(db, ticket)
    n, checks = journal(db, ticket)
    if result['state'] != 'finished' or n != 1 or result['code'] != 0:
        raise RuntimeError('expected exactly one successful job')
    view = h.collect(db, ticket, checks, [])
    for who in scope.recipients:
        deliver(directory, view, who)
    view = h.collect(db, ticket, checks, recover(directory))
    if view['state'] != 'received':
        raise RuntimeError('missing receipts')
    print(json.dumps(dict(command=observed, starts=n, destinations=len(h.observations(view)), state=view['state'])))


def exercise(root, ref):
    tree, blobs = freeze(root, ref)
    suites = registry(root)
    node = subprocess.check_output(["node", "--version"], text=True).strip()
    def check(name):
        runtime = platform.python_version() if AREAS[name][1] == ".py" else node
        return run_batch(root, list(blobs), Batch(tree, uuid4().hex, name, runtime, "full"), suites[name])
    with ThreadPoolExecutor(max_workers=4) as pool:
        groups = dict(zip(AREAS, pool.map(check, AREAS)))
    verify(root, blobs)
    design = design_handoff(root, tree, blobs, suites["design"])
    verify(root, blobs)
    return dict(tree=tree, design=design, python=platform.python_version(), node=node, groups=groups)


if __name__ == "__main__":
    if sys.argv[1:2] == ["events"]:
        sys.exit(python_events(*sys.argv[2:]))
    if sys.argv[1:2] == ["receive"]:
        receive()
        sys.exit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", default="HEAD")
    args = parser.parse_args()
    with TemporaryDirectory() as folder:
        report = exercise(Path(folder), args.ref)
        print(json.dumps(report, indent=2))
        sys.exit(int(any(g["verdict"] != "observed" for g in report["groups"].values())))
