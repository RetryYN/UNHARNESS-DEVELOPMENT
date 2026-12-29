"""Replay the six mutations of PREFIX/results.json, written by compare.py. Windows and a private Nx prefix only."""
import json
from pathlib import Path, PurePosixPath
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import compare as trial


MODES = ("needed", "nx", "union", "fallback")


def choose(mode, needed, nx, known, complete):
    if mode == "needed":
        return needed, None
    if mode == "nx":
        return nx, None
    if mode == "fallback":
        if not complete:
            return known, "unconfirmed mapping"
        if not needed or not nx:
            return known, "empty selector"
    return needed | nx, None


def run(prefix):
    nx = prefix / "node_modules/nx/bin/nx.js"
    if json.loads((nx.parents[1] / "package.json").read_bytes())["version"] != "21.6.10":
        raise ValueError("wrong Nx")
    source = json.loads((prefix / "results.json").read_bytes())
    tests = source["control"]["tests"]
    suites = set(trial.SUITES)
    if not tests or len(set(tests)) != len(tests) or {key.split("::")[0] for key in tests} != suites:
        raise ValueError("wrong control")
    objects = trial.git(trial.REPO, "rev-parse", "--path-format=absolute", "--git-path", "objects").strip()
    result = {}
    with tempfile.TemporaryDirectory() as lib:
        trial.checkers(Path(lib))
        for case, ref in source.items():
            if case not in trial.MUTATIONS:
                continue
            base = ref["base"]
            rows = result[case] = {}
            for mode in MODES:
                with tempfile.TemporaryDirectory(dir=prefix) as d:
                    root = Path(d)
                    trial.git(root, "init", "-q", "--template=")
                    (root / ".git/objects/info/alternates").write_bytes(objects)
                    trial.git(root, "checkout", "-q", "--detach", base)
                    head = trial.mutate(root, case, base)
                    if head != ref["head"]:
                        raise ValueError("input changed: " + case)
                    refs = [lib, base, head]
                    (ids, unknown), _ = trial.measure(root, trial.PY + ["full", *refs])
                    folders = {str(PurePosixPath(s).parent) for s in ids} | {"docs"}
                    mapping = trial.configure(root, folders, trial.EDGES)
                    complete = (not suites.intersection(unknown) and
                                all(set(deps) <= folders for deps in trial.EDGES.values()) and
                                set(tests) == {key for s in suites for key in ids[s]})
                    rows[mode] = []
                    for _ in range(2):
                        costs, needed, nx_tests = {}, set(), set()
                        start = time.perf_counter()
                        if mode != "nx":
                            paths, costs["needed"] = trial.measure(root, trial.PY + ["needed", *refs])
                            needed = suites.intersection(paths)
                        if mode != "needed":
                            projects, costs["nx"] = trial.measure(root, [
                                "node", nx, "show", "projects", "--affected", "--base=" + base,
                                "--head=" + head, "--json"])
                            owners = {mapping[p] for p in projects}
                            nx_tests = {s for s in suites if str(PurePosixPath(s).parent) in owners}
                        selected, reason = choose(mode, needed, nx_tests, suites, complete)
                        ordered = [s for s in trial.SUITES if s in selected]
                        observed = {}
                        if ordered:
                            observed, costs["tests"] = trial.measure(root, [
                                sys.executable, "-I", "-B", "-X", "utf8", Path(__file__).resolve(),
                                "tests", *ordered])
                        elapsed = round((time.perf_counter() - start) * 1000, 2)
                        # Use the old observations only after selection and execution.
                        expected = {k: ref["changed"].get(k, "ok") for k in tests if k.split("::")[0] in selected}
                        if observed != expected or (mode != "nx" and paths != ref["needed"]) or (
                                mode != "needed" and set(projects) != set(ref["projects"]["nx"])):
                            raise ValueError((case, mode, "replay diverged"))
                        missing = sorted(ref["changed"].keys() - observed.keys())
                        rows[mode].append(dict(suites=ordered, reason=reason, count=len(observed),
                                               missed=missing, extra=len(observed.keys() - ref["changed"].keys()),
                                               elapsed_ms=elapsed, costs=costs))
                    print(case, mode, len(observed), len(missing), reason, flush=True)
                    (prefix / "union.json").write_text(json.dumps(result, indent=2) + "\n", "utf8", newline="\n")


if __name__ == "__main__":
    if sys.argv[1] == "tests":
        trial.SUITES = sys.argv[2:]
        print(json.dumps(trial.oracle()))
    else:
        run(Path(sys.argv[1]).resolve())
