"""Compare test selectors on fixed mutations. Windows, local Git objects, isolated npm prefix.

results.json beside this file is a synthetic example for the offline tests, not a measurement.
"""
import argparse
import ctypes as ct
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tempfile
import time
import unittest


REPO = Path(__file__).resolve().parents[2]
SCRIPT = Path(__file__).resolve()
PY = [sys.executable, "-I", "-B", "-X", "utf8", SCRIPT]
SUITES = ("tools/test_next_work.py", "tools/test_check_vmodel_docs.py",
          "experiments/process_review/test_review.py")
DOC_CASES = ("docs/design/features/F-001.json", "docs/vmodel/traceability.yaml")
DOC_CHECK = "tools/check_vmodel_docs.py"
MUTATIONS = ("tools/process_plan.py", "docs/design/examples/next-work.json",
             "docs/design/examples/local.json", "REQUIREMENTS.md", *DOC_CASES)
EDGES = {"tools": ["docs"], "experiments/process_review": ["tools"],
         "experiments/pack": ["tools"]}
ENV = {k: v for k, v in os.environ.items() if k.upper() in
       ("PATH", "SYSTEMROOT", "TEMP", "TMP", "PATHEXT", "COMSPEC", "WINDIR")}
ENV.update(NX_DAEMON="false", NX_ISOLATE_PLUGINS="false", NX_NO_CLOUD="true",
           NX_INTERACTIVE="false", NX_TUI="false", GIT_CONFIG_GLOBAL=os.devnull,
           GIT_CONFIG_NOSYSTEM="1", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
           GIT_AUTHOR_NAME="trial", GIT_COMMITTER_NAME="trial",
           GIT_AUTHOR_EMAIL="", GIT_COMMITTER_EMAIL="",
           GIT_AUTHOR_DATE="2000-01-01T00:00:00Z", GIT_COMMITTER_DATE="2000-01-01T00:00:00Z")


def git(root, *args, data=None):
    return subprocess.check_output(["git", *args], cwd=root, input=data, env=ENV, timeout=60)


def measure(root, cmd):
    # Windows cumulative CPU and high-water working set of the direct process.
    start = time.perf_counter()
    with subprocess.Popen(cmd, cwd=root, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
        try:
            out, err = p.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            p.kill()
            raise
        elapsed = time.perf_counter() - start
        if p.returncode:
            raise RuntimeError((out + err).decode("utf8", "replace")[-1500:])
        handle = ct.c_void_p(int(p._handle))
        times = [ct.c_uint64() for _ in range(4)]
        # PROCESS_MEMORY_COUNTERS starts with two DWORDs and eight SIZE_T fields.
        memory = (ct.c_size_t * 9)()
        memory[0] = ct.sizeof(memory)
        if not ct.windll.kernel32.GetProcessTimes(handle, *map(ct.byref, times)):
            raise ct.WinError()
        if not ct.windll.psapi.GetProcessMemoryInfo(handle, memory, ct.sizeof(memory)):
            raise ct.WinError()
        return json.loads(out), [round(elapsed * 1000, 2),
                                 (times[2].value + times[3].value) / 10000, memory[1]]


def oracle():
    # No code from a compared merge runs here. Only the fixed control and its mutations.
    statuses = {}
    for suite in SUITES:
        path = Path(suite)
        sys.path.insert(0, str(path.resolve().parent))
        tests = unittest.defaultTestLoader.loadTestsFromName(path.stem)
        for group in tests:
            for case in list(group):
                key = suite + "::" + case.id().split(".", 1)[1]
                result = unittest.TestResult()
                case.run(result)
                if result.testsRun != 1 or result.skipped or key in statuses:
                    raise ValueError(key)
                statuses[key] = "error" if result.errors else "fail" if result.failures else "ok"
    return statuses


def select(mode, library, base, head):
    sys.path.insert(0, library)
    import pr_check as pc

    with pc.Repo(Path.cwd()) as repo:
        refs = (base, head)
        # Use Git's batch interface to populate the existing reader cache.
        blobs = {oid for ref in refs for path, oid in repo.files(ref).items()
                 if path.endswith(pc.CODE) and (mode == "needed" or pc.is_test(path))}
        stream = git(".", "cat-file", "--batch", data="".join(k + "\n" for k in blobs).encode())
        pos = 0
        for _ in blobs:
            end = stream.index(b"\n", pos)
            oid, kind, length = stream[pos:end].decode().split()
            pos = end + 1
            repo._text[oid] = stream[pos:pos + int(length)].decode("utf8", "replace").lstrip("\ufeff")
            pos += int(length) + 1
        if mode == "needed":
            return sorted(pc.needed(repo, repo.changed(repo.merge_base(*refs), head), *refs))
        ids, unknown = {pc.DOCS: [pc.DOCS]}, []
        for suite in sorted(set(repo.files(base)) | set(repo.files(head))):
            if pc.is_test(suite):
                names, complete = repo.ids(suite, *refs)
                if not complete:
                    unknown.append(suite)
                ids[suite] = [suite + "::" + n for n in names] or [suite]
        return ids, unknown


def configure(root, folders, edges):
    def project(folder):
        return folder.replace("/", "-")
    (root / "nx.json").write_text("{}", "utf8")
    projects = {}
    for folder in sorted(folders):
        path = root / folder / "project.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        links = [project(dep) for dep in edges.get(folder, []) if dep in folders]
        path.write_text(json.dumps(dict(name=project(folder), implicitDependencies=links)), "utf8")
        projects[project(folder)] = folder
    return projects


def mutate(root, name, base):
    path = root / name
    if name.endswith(".py"):
        marker = b"def compile_plan(config, catalog=None, *, design_dir=None):"
        data = path.read_bytes()
        if data.count(marker) != 1:
            raise ValueError(name)
        path.write_bytes(data.replace(marker, marker + b'\n    raise ValueError("injected")'))
    elif name in DOC_CASES:
        path.write_bytes(b"{")
    elif name.endswith("local.json"):
        path.unlink()
    elif name.endswith(".json"):
        obj = json.loads(path.read_bytes())
        obj["workers"] = []
        path.write_bytes(json.dumps(obj, ensure_ascii=False, indent=2).encode())
    else:
        marker = b"| UH-02 | "
        data = path.read_bytes()
        if data.count(marker) != 1:
            raise ValueError(name)
        path.write_bytes(data.replace(marker, marker + b"invalid "))
    git(root, "add", "--", name)
    tree = git(root, "write-tree").decode().strip()
    return git(root, "commit-tree", tree, "-p", base, "-m", name).decode().strip()


def compare(root, library, nx, base, head, control):
    timings = {}

    def twice(label, command):
        first, cold = measure(root, command)
        second, warm = measure(root, command)
        if first != second:
            raise ValueError("unstable " + label)
        timings[label] = [cold, warm]
        return first

    ids, unknown = twice("full", PY + ["full", library, base, head])
    needed = twice("needed", PY + ["needed", library, base, head])
    folders = {str(PurePosixPath(s).parent) for s in ids} | {"docs"}
    command = ["node", nx, "show", "projects", "--affected", "--base=" + base, "--head=" + head, "--json"]
    universe = {key for group in ids.values() for key in group}
    impacts = {}
    if control is not None:
        observed, cost = measure(root, PY + ["oracle"])
        if observed.keys() != control.keys() or not observed.keys() <= universe:
            raise ValueError("test set changed")
        universe = set(control)
        impacts = {k: v for k, v in observed.items() if v != control[k]}
        if not impacts:
            raise ValueError("ineffective mutation")
    else:
        cost = None
    selected = {"full": universe, "needed": {k for s in needed for k in ids[s]} & universe}
    projects = {}
    for label, edges in ([("nx", EDGES), ("missing", {})] if control is not None else [("nx", EDGES)]):
        mapping = configure(root, folders, edges)
        touched = projects[label] = twice(label, command)
        owners = {mapping[p] for p in touched}
        selected[label] = {k for s, keys in ids.items() if str(PurePosixPath(s).parent) in owners
                           for k in keys} & universe
    return dict(base=base, head=head, timings=timings, oracle=cost, changed=impacts,
                projects=projects, unknown=unknown, needed=needed,
                counts={k: len(v) for k, v in selected.items()},
                missing={k: sorted(impacts.keys() - v) for k, v in selected.items()} if control else None,
                extra={k: len(v - impacts.keys()) for k, v in selected.items()} if control else None,
                nx_only=len(selected["nx"] - selected["needed"]),
                needed_only=len(selected["needed"] - selected["nx"]),
                fallback=len(universe))


def check_docs(root):
    return subprocess.run([sys.executable, "-B", "-X", "utf8", DOC_CHECK], cwd=root,
                          env=ENV, capture_output=True, timeout=120).returncode


def checkers(library):
    # The trusted checkout supplies the checker, never a compared revision.
    for module in ("pr_check", "ci_coverage", "check_registry"):
        (library / (module + ".py")).write_bytes((REPO / "experiments/independent" / (module + ".py")).read_bytes())


def run(prefix, library, only, ref="HEAD", merges=()):
    nx = prefix / "node_modules/nx/bin/nx.js"
    if json.loads((nx.parents[1] / "package.json").read_bytes())["version"] != "21.6.10":
        raise ValueError("wrong Nx")
    objects = git(REPO, "rev-parse", "--path-format=absolute", "--git-path", "objects").strip()
    fixed = git(REPO, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    checkers(library)
    rows = {}
    for case in (*merges, *MUTATIONS):
        if only and case != only:
            continue
        with tempfile.TemporaryDirectory(dir=prefix) as d:
            root = Path(d)
            git(root, "init", "-q", "--template=")
            (root / ".git/objects/info/alternates").write_bytes(objects)
            if case in MUTATIONS:
                base = head = fixed
            else:  # A merge commit chosen by the operator. Compare its first parent with its second.
                _, base, head = git(root, "rev-list", "--parents", "-1", case).decode().split()
            git(root, "checkout", "-q", "--detach", head)
            control = None
            if case in MUTATIONS:
                if "control" not in rows:
                    control, cost = measure(root, PY + ["oracle"])
                    if not control or set(control.values()) != {"ok"}:
                        raise ValueError(control)
                    rows["control"] = dict(tests=sorted(control), cost=cost)
                control = dict.fromkeys(rows["control"]["tests"], "ok")
                if case in DOC_CASES:
                    clean = check_docs(root)
                head = mutate(root, case, base)
            row = rows[case] = compare(root, library, nx, base, head, control)
            if case in DOC_CASES:
                row["docs_check"] = dict(command=DOC_CHECK, selected=DOC_CHECK in row["needed"],
                                         clean_exit=clean, mutated_exit=check_docs(root))
            print(case, row["counts"], len(row["changed"]), flush=True)
            output = prefix / ("single.json" if only else "results.json")
            output.write_text(json.dumps(rows, ensure_ascii=False, indent=2), "utf8")
    if not rows:
        raise ValueError("unknown case")


if __name__ == "__main__":
    if sys.argv[1:2] == ["oracle"]:
        print(json.dumps(oracle()))
    elif sys.argv[1:2] in (["full"], ["needed"]):
        print(json.dumps(select(*sys.argv[1:])))
    else:
        parser = argparse.ArgumentParser()
        parser.add_argument("prefix", type=Path)
        parser.add_argument("--case")
        parser.add_argument("--base", default="HEAD", help="commit that receives the mutations")
        parser.add_argument("--merge", action="append", default=[], help="merge commit to compare, without an oracle")
        args = parser.parse_args()
        with tempfile.TemporaryDirectory() as directory:
            run(args.prefix.resolve(), Path(directory), args.case, args.base, args.merge)
