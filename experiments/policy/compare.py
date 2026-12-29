"""Give the same cases to pr_check.py and to OPA, and count where their decisions differ.
Runs the tests of a chosen version from an extracted copy. Changes no branch, setting or pull request.
"""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import platform
import re
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from time import perf_counter
import unittest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
from facts import facts  # noqa: E402

QUERY = ('[{"allow": a, "deny": d} | some one in input.cases; '
         'a := data.merge.allow with input as one; d := data.merge.deny with input as one]')


def extract(ref, folder):
    data = subprocess.check_output(["git", "archive", ref, "experiments/independent", "unharness", "tools"], cwd=ROOT)
    with tarfile.open(fileobj=io.BytesIO(data)) as files:
        files.extractall(folder, filter="data")
    return Path(folder) / "experiments/independent"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# The questions of pr_check.py that have one answer for good, with nothing but full object IDs in them.
LASTING = re.compile("|".join(words.replace(" ", "\0").replace("ID", "[0-9a-f]{40}") for words in (
    r"rev-parse( --verify --end-of-options)? ID\^(\{commit\}|\{tree\}|@)", "merge-base ID ID",
    "diff --no-renames --name-only -z ID ID", "merge-tree --write-tree --name-only -z ID ID",
    "cat-file blob ID(:.+)?", "commit-tree ID( -p ID)* -m trial", "ls-tree -rz ID", "rev-list --first-parent ID")), re.S)


def remember(repo):
    """Ask Git each of those questions once. Any other is asked every time, as a name can move.
    So is one about a missing object, which a trial merge can add a moment later."""
    if "git" in vars(repo):
        return repo
    git, contains, known = repo.git, repo.contains, {}

    def once(ask, question, sure):
        if question in known:
            return known[question]
        answer = ask()
        if sure():
            known[question] = answer
        return answer

    def ask_git(*args, codes=(0,)):
        return once(lambda: git(*args, codes=codes), (args, codes),
                    lambda: LASTING.fullmatch("\0".join(args)))

    def ask_contains(commit, ancestor):
        return once(lambda: contains(commit, ancestor), (commit, ancestor),
                    lambda: all(re.fullmatch("[0-9a-f]{40}", c) and repo.known(c) for c in (commit, ancestor)))

    repo.git, repo.contains = ask_git, ask_contains
    return repo


def measured(command, data=None):
    """Output with wall time, CPU and peak memory of one child process."""
    start = perf_counter()
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, err = child.communicate(data)
    usage = {"seconds": perf_counter() - start, "cpu": None, "peak_mb": None}
    if platform.system() == "Windows":
        class Memory(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("faults", wintypes.DWORD),
                        *((n, ctypes.c_size_t) for n in ("peak", "now", "a", "b", "c", "d", "e", "f"))]
        memory, times, handle = Memory(), [wintypes.FILETIME() for _ in range(4)], wintypes.HANDLE(int(child._handle))
        memory.cb = ctypes.sizeof(memory)
        if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(memory), memory.cb):
            usage["peak_mb"] = memory.peak / 2 ** 20
        if ctypes.windll.kernel32.GetProcessTimes(handle, *map(ctypes.byref, times)):
            usage["cpu"] = sum((t.dwHighDateTime << 32 | t.dwLowDateTime) / 1e7 for t in times[2:])
    if child.returncode:
        raise ValueError(f"{Path(command[0]).name}: exit {child.returncode}: {(err or out).decode('utf8', 'replace')[:500]}")
    return out, usage


def evaluate(opa, inputs):
    out, usage = measured([str(opa), "eval", "--format=json", "--fail", "--stdin-input",
                           "-d", str(HERE / "merge.rego"), QUERY], json.dumps({"cases": inputs}).encode())
    rows = json.loads(out)["result"][0]["expressions"][0]["value"]
    if len(rows) != len(inputs):
        raise ValueError("a case has no decision")
    return rows, usage


def reordered(snapshot):
    """The same records delivered the other way round. Their own times and numbers stay as they are."""
    def back(row, key):
        return {key: row[key][::-1]} if isinstance(row.get(key), list) else {}

    pulls = [row | back(row, "checks") | ({"reviews": row["reviews"] | back(row["reviews"], "reviews")}
                                          if isinstance(row.get("reviews"), dict) else {}) for row in snapshot["pulls"]]
    other = snapshot | back(snapshot, "runs") | back(snapshot, "verdicts") | {"pulls": pulls}
    # A reversal can exchange 1 and True even when Python considers the lists equal.
    return other if json.dumps(other, sort_keys=True) != json.dumps(snapshot, sort_keys=True) else None


def replay_recorded(data, source, judge):
    """Bind synthetic examples to the temporary repository that contains their Git objects."""
    kind = data.get("fixture")
    if kind is None:
        with source.check.Repo(ROOT) as repo:
            for one in data["cases"]:
                judge("recorded: " + one["name"], repo, one["snapshot"], one["expected"])
        return
    if kind != "independent.synthetic.v1" or not data.get("cases"):
        raise ValueError("unknown or empty fixture")
    model = source.Synthetic()
    try:
        model.setUp()
        for one in data["cases"]:
            if any(type(one[k]) is not bool for k in ("draft", "run", "independent", "expected")):
                raise ValueError("fixture flags must be boolean")
            snapshot = model.snapshot(pulls=[model.pull(draft=one["draft"])],
                                      runs=[model.run_row()] if one["run"] else [])
            if not one["independent"]:
                snapshot["writers"]["1"]["families"] = [snapshot["verdicts"][0]["family"]]
            judge("synthetic: " + one["name"], model.repo, snapshot, one["expected"])
    finally:
        model.doCleanups()


def compare(opa, reference, candidate, recorded=(), live=None):
    cases, seconds = [], {"facts": 0.0, "reference": 0.0}
    with TemporaryDirectory() as folder, TemporaryDirectory() as other:
        sys.path.insert(0, str(extract(reference, folder)))
        import check_registry
        check_registry.ROOT = ROOT  # The copy has no Git data of its own.
        import pr_check
        old = load("pr_check_candidate", extract(candidate, other) / "pr_check.py")
        inspect = pr_check.inspect

        def judge(name, repo, snapshot, expected=None):
            """The baseline is the reference version, whose own tests state the expected values."""
            remember(repo)
            started = perf_counter()
            report = inspect(repo, snapshot)
            seconds["reference"] += perf_counter() - started
            try:
                second = {row["pr"]: row["ready"] for row in old.inspect(repo, snapshot)["pulls"]}
            except (KeyError, TypeError, ValueError, AttributeError):
                second = {}  # The other version cannot read this case, so it judges none of its pull requests.
            started = perf_counter()
            inputs = facts(pr_check, repo, snapshot, report)
            seconds["facts"] += perf_counter() - started
            for row in report["pulls"]:
                cases.append({"case": name, "pr": row["pr"], "input": inputs[row["pr"]], "expected": expected,
                              "reference": row["ready"], "candidate": second.get(row["pr"]),
                              "next": [step["do"] for step in row["next"]]})
            return report

        current = ["?"]

        def spy(repo, snapshot):
            report = judge(current[0], repo, snapshot)
            if swapped := reordered(snapshot):
                again = judge(current[0] + " / other order", repo, swapped)
                if [row["ready"] for row in again["pulls"]] != [row["ready"] for row in report["pulls"]]:
                    raise ValueError(f"the reference depends on the order of delivery: {current[0]}")
            return report

        class Result(unittest.TestResult):
            def startTest(self, test):
                super().startTest(test)
                current[0] = test.id().split(".", 1)[1]

        pr_check.inspect = spy
        import test_pr_check
        done = unittest.defaultTestLoader.loadTestsFromModule(test_pr_check).run(Result())
        if not done.testsRun or not done.wasSuccessful() or done.skipped:
            raise ValueError(f"reference tests did not all pass: {done} {(done.failures + done.errors)[:1]}")
        pr_check.inspect = inspect
        for path in recorded:
            replay_recorded(json.loads(path.read_text("utf8")), test_pr_check, judge)
        if live:
            with pr_check.Repo(ROOT) as repo:
                judge("live", repo, json.loads(live.read_text("utf8")))
    inputs = [case.pop("input") for case in cases]
    rows, first = evaluate(opa, inputs)
    again = [evaluate(opa, inputs) for _ in range(3)]
    if any(repeat[0] != rows for repeat in again):
        raise ValueError("OPA gave another answer for the same input")
    for case, row in zip(cases, rows):
        case |= {"opa": row["allow"], "deny": row["deny"]}

    def count(**want):
        return sum(all(case[key] == value for key, value in want.items()) for case in cases)

    return {"reference": reference, "candidate": candidate, "tests": done.testsRun, "cases": len(cases),
            "allowed_by_reference": count(reference=True),
            "opa_allows_what_reference_stops": count(reference=False, opa=True),
            "opa_stops_what_reference_allows": count(reference=True, opa=False),
            "candidate_allows_what_reference_stops": count(reference=False, candidate=True),
            "candidate_stops_what_reference_allows": count(reference=True, candidate=False),
            "candidate_gives_no_answer": count(candidate=None),
            "stated_expectation_missed": [c["case"] for c in cases if c["expected"] is not None
                                          and not c["expected"] == c["reference"] == c["opa"]],
            "seconds": seconds, "opa_first": first, "opa_repeats": [r[1] for r in again],
            "opa_one_case": evaluate(opa, inputs[:1])[1],
            "differences": [c for c in cases if len({c["reference"], c["candidate"], c["opa"]}) > 1]}, cases, inputs


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--opa", type=Path, required=True, help="OPA binary kept outside the repository")
    parser.add_argument("--reference", required=True, help="Version whose tests and answers are the baseline")
    parser.add_argument("--candidate", required=True, help="Another version of pr_check.py, on the same cases")
    parser.add_argument("--recorded", type=Path, action="append", default=[], help="Synthetic fixture or approved snapshots with evidence")
    parser.add_argument("--live", type=Path, help="Snapshot saved by pr_check.py --save")
    parser.add_argument("--save", type=Path, help="Keep every case and input in this new file")
    args = parser.parse_args()
    summary, every, given = compare(args.opa.resolve(), args.reference, args.candidate, args.recorded, args.live)
    summary["opa_sha256"] = hashlib.sha256(args.opa.read_bytes()).hexdigest()
    if args.save:
        with args.save.open("x", encoding="utf8") as file:
            json.dump(summary | {"every": every, "inputs": given}, file, ensure_ascii=False, indent=1)
    sys.stdout.reconfigure(encoding="utf8")
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    # A difference between OPA and the reference in either direction needs an explanation.
    sys.exit(bool(summary["opa_allows_what_reference_stops"] or summary["opa_stops_what_reference_allows"]
                  or summary["stated_expectation_missed"]))
