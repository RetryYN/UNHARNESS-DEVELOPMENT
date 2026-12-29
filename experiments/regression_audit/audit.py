"""Read pinned Git objects only. Never import or execute code from a PR head."""
import argparse
import ast
from collections import Counter
from functools import cache
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
from tempfile import TemporaryDirectory
from types import ModuleType

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ENV = None  # main() sends the trial merges to a temporary object store.
ROOTS = ("experiments", "unharness", "modules", "uncode")
# Standalone experiments with assertions or an independent oracle, reviewed separately.
PROBES = {
    "experiments/compare/remeasure.py": "extract(",
    "experiments/affected/compare.py": "node\", nx",
    "experiments/affected/union.py": "node\", nx",
    "experiments/resume/compare.py": "meter import",
    "experiments/uncode-live/run.mjs": "playwright",
    "experiments/exec_guard/mutations.py": "published != detected",
    "experiments/policy/sweep.py": "opa",
    "experiments/policy/compare.py": "opa",
}
SIGNALS = re.compile(
    r"skipUnless|skipIf|skipTest\(|SkipTest|\.skip\(|sys\.platform|os\.name|shutil\.which|"
    r"\b(?:winreg|windll|playwright|msedge|SystemRoot|gh auth|GITHUB_TOKEN)\b|"
    r"\btimeout=\d+|[0-9a-f]{40}|['\x22][0-9a-f]{7}['\x22]")


def candidate(path, source):
    # Independent inventory for the denominator only. CI collection belongs to suites().
    return (path in PROBES or bool(re.search(
        r"(?:^|/)(?:test_.*\.py|.*_test\.(?:py|rego|go)|.*\.(?:spec|test)\.[cm]?[jt]s)$", path))
        or bool(re.search(r"(?m)^\s*(?:async )?def test_\w+\(|^test_\w+\s+if\b|"
                          r"^import .*?['\x22]node:test['\x22]", source)))


def counts(paths):
    python, node = ci.suites([p for p in paths if p.partition("/")[0] in ROOTS])
    selected = Counter(python + node)
    for path in paths:
        p = PurePosixPath(path)
        if (p.parent == PurePosixPath("tools") and p.match("test_*.py") or
                p.parent == PurePosixPath("unharness") and p.match("*.test.ts")):
            selected[path] += 1
    return selected, (len(python), len(node))


def skips(path, source):
    if not path.endswith(".py"):
        return []
    reason, limit = ci.OPTIONAL.get(path, (None, 0))
    found = []
    for call in ast.walk(ast.parse(source)):
        if not isinstance(call, ast.Call):
            continue
        name = ast.unparse(call.func).split(".")[-1]
        if name == "skip" and isinstance(call.func, ast.Name):
            continue  # A local skip(ids) fixture builds example data.
        if name in {"skip", "skipUnless", "skipIf", "skipTest", "SkipTest"}:
            last = call.args[-1] if call.args else None
            why = last.value if isinstance(last, ast.Constant) else None
            found.append((call.lineno, why, bool(reason and why == reason and len(found) < limit)))
    return found


def git(*args, env=None):
    return subprocess.check_output(["git", *args], cwd=ROOT, env=env).decode("utf8").strip()


def collector(text):
    module = ModuleType("pr_regression")
    module.__file__ = str(ROOT / "tools/pr_regression.py")
    exec(compile(text, module.__file__, "exec"), vars(module))
    return module


# The collector of this trusted checkout. main() replaces it with the one pinned by --base,
# so that a later fix under review is never executed.
ci = collector((ROOT / "tools/pr_regression.py").read_text("utf8"))


@cache
def source(blob):
    return git("cat-file", "blob", blob, env=ENV)


@cache
def ancestor(ref, base):
    return subprocess.run(["git", "merge-base", "--is-ancestor", ref, base],
                          cwd=ROOT, env=ENV, capture_output=True).returncode == 0


def audit(number, head, parent, base):
    merge = subprocess.run(["git", "merge-tree", "--write-tree", base, head],
                           cwd=ROOT, env=ENV, capture_output=True)
    if merge.returncode == 1:
        return dict(pr=number, conflict=merge.stdout.decode("utf8"))
    merge.check_returncode()
    tree = merge.stdout.decode().strip()
    files = {}
    for line in git("ls-tree", "-rz", tree, env=ENV).rstrip("\0").split("\0"):
        meta, path = line.split("\t", 1)
        files[path] = meta.split()[-1]
    for path in ("tools/pr_regression.py", ".github/workflows/design.yml", ".github/workflows/pr-regression.yml"):
        if files[path] != git("rev-parse", base + ":" + path):
            raise ValueError("CI changed: " + path)
    selected, sizes = counts(files)
    own = set(git("diff", "--name-only", "-z", "--diff-filter=ACMR", parent + "..." + head).split("\0"))
    changed = git("diff", "--name-only", "-z", "--diff-filter=ACMR", base, tree, env=ENV).split("\0")
    tests, signals, optional, history = {}, {}, {}, {}
    for path in filter(None, changed):
        body = source(files[path]) if path.endswith((".py", ".ts", ".js", ".mjs", ".rego", ".go")) else ""
        if not candidate(path, body):
            continue
        tests[path] = dict(own=path in own, collected=selected[path])
        hits = [f"{i} {line.strip()[:140]}" for i, line in enumerate(body.splitlines(), 1)
                if SIGNALS.search(line) or (path in PROBES and PROBES[path] in line)]
        if path.endswith(("test_pr_check.py", "test_revisit.py")):
            for ref in re.findall(r'"([0-9a-f]{40}|[0-9a-f]{7})"', body):
                history[ref] = ancestor(ref, base)
        if hits:
            signals[path] = hits
        if selected[path] and (markers := skips(path, body)):
            optional[path] = markers
    return dict(pr=number, tree=tree, sizes=sizes, tests=tests, signals=signals, skips=optional, ancestors=history)


def main():
    global ENV, ci
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("heads", type=Path, help="JSON list of [number, head, parent number], 0 for the target")
    parser.add_argument("--base", required=True, help="trusted full commit ID that supplies the collector")
    parser.add_argument("--target", help="commit that the unstacked PRs started from, the base by default")
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{40}", args.base):
        parser.error("pin the base by its full commit ID")
    ci = collector(git("show", args.base + ":tools/pr_regression.py"))
    rows = json.loads(args.heads.read_text("utf8"))
    heads = {n: head for n, head, _ in rows} | {0: args.target or args.base}
    with TemporaryDirectory() as tmp:
        ENV = dict(os.environ, GIT_OBJECT_DIRECTORY=tmp, GIT_NO_LAZY_FETCH="1",
                   GIT_ALTERNATE_OBJECT_DIRECTORIES=git("rev-parse", "--path-format=absolute", "--git-path", "objects"))
        for n, head, parent in rows:
            out = audit(n, head, heads[parent], args.base)
            print(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
