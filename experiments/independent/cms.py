"""Compare two recursive Git tree listings and the files that a reviewed test selector really starts.

Without arguments a synthetic tree and fixtures/select_tests.mjs are used. For another project pass two
tree listings ({"sha", "truncated", "tree": [{"path", "mode"}]}), the selector and its reviewed SHA-256.
Only sentinel test bodies run, in a temporary folder. The selector itself is executed, so review it first.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
SELECTOR = HERE / "fixtures/select_tests.mjs"
GROUPS = ("pipeline", "plugin", "installed")
REQUIRED = {"packages/example-addon/test/type_names.test.ts": "plugin"}
BODY = b"""import {appendFileSync} from 'node:fs';
import {relative} from 'node:path';
import {fileURLToPath} from 'node:url';
appendFileSync('seen', relative(process.cwd(), fileURLToPath(import.meta.url)).replaceAll('\\\\', '/') + '\\n');
"""


def sample():
    names = [f"pipeline/test/{n}.test.ts" for n in ("read", "score", "write")]
    names += [f"packages/example/test/{n}.test.ts" for n in ("client", "format")]
    names += [f"packages/example-addon/test/{n}.test.ts" for n in ("probe_panel", "type_names")]
    rows = [dict(path=n, mode="100644") for n in names]
    # The second version changes a file which is not a test.
    return [dict(sha=c * 40, truncated=False, tree=rows + [dict(path="src/" + c + ".ts", mode="100644")])
            for c in "ab"]


def inventory(data):
    if data["truncated"] is not False or not data["sha"]:
        raise ValueError("wrong or incomplete tree")
    tests = set()
    for row in data["tree"]:
        name = row["path"]
        if not name.endswith(".test.ts"):
            continue
        p = PurePosixPath(name)
        if (p.is_absolute() or ".." in p.parts or str(p) != name or any(c in name for c in "\\\n\r:")
                or row["mode"] not in ("100644", "100755") or name in tests):
            raise ValueError("unexpected test path")
        tests.add(name)
    if not tests:
        raise ValueError("no tests")
    return tests


def execute(script, selected, groups):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "scripts").mkdir()
        (root / "scripts/select.mjs").write_bytes(script)
        for name in selected:
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(BODY)
        env = {k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ}
        observed = {}
        log = root / "seen"
        for group in groups:
            log.unlink(missing_ok=True)
            result = subprocess.run(["node", "scripts/select.mjs", group], cwd=root, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL, timeout=60, env=dict(env, HOME=folder))
            observed[group] = (result.returncode, log.read_text().splitlines() if log.exists() else [])
        return observed


def compare(old, new, script, groups=GROUPS, required=REQUIRED):
    before, after = inventory(old), inventory(new)
    if before != after:
        raise ValueError("review selection or source again")
    runs = execute(script, after, groups)
    union = Counter(name for _, names in runs.values() for name in names)
    if any(code for code, _ in runs.values()) or union != Counter(after):
        raise ValueError("selection mismatch")
    # Swap one optional file for another name while preserving the count.
    first = groups[0]
    options = sorted(n for n in runs[first][1] if n not in required)
    if not options:
        raise ValueError("no optional test to replace")
    anchor = options[0]
    replacement = str(PurePosixPath(anchor).with_name("replacement.test.ts"))
    if replacement in after:
        raise ValueError("replacement already exists")
    code, seen = execute(script, (after - {anchor}) | {replacement}, (first,))[first]
    expected = Counter(runs[first][1])
    if code or len(seen) != expected.total() or Counter(seen) == expected:
        raise ValueError("substitution not reproduced")
    missing = {}
    for name, group in required.items():
        failed, started = execute(script, after - {name}, (group,))[group]
        if not failed or started:
            raise ValueError("missing required dependency accepted")
        missing[name] = failed
    others = [n for g in groups[1:] for n in runs[g][1]]
    payload = dict(wanted=sorted(after), actual=sorted(union.elements()), swapped=seen + others)
    verdicts = subprocess.check_output(["node", HERE / "cms_review.mjs"],
                                       input=json.dumps(payload), text=True, timeout=30)
    return dict(tree_before=old["sha"], tree_after=new["sha"], selected=len(after), review=json.loads(verdicts),
                ids_sha256=hashlib.sha256("\n".join(sorted(after)).encode()).hexdigest(),
                groups={k: len(v[1]) for k, v in runs.items()},
                lost=len(expected - Counter(seen)), added=len(Counter(seen) - expected), missing_required_exit=missing)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("trees", nargs="*", type=Path, metavar="TREE", help="old and new listing")
    p.add_argument("--selector", type=Path)
    p.add_argument("--sha256", help="digest of the reviewed selector")
    p.add_argument("--group", action="append", help="selector argument, repeat in order")
    p.add_argument("--required", action="append", default=[], metavar="GROUP=PATH")
    args = p.parse_args()
    if not args.trees and not args.selector:
        old, new = sample()
        result = dict(synthetic=True, **compare(old, new, SELECTOR.read_bytes()))
    elif len(args.trees) == 2 and args.selector and args.sha256 and args.group:
        script = args.selector.read_bytes()
        if hashlib.sha256(script).hexdigest() != args.sha256.lower():
            p.error("the selector differs from the reviewed version")
        rows = [r.partition("=") for r in args.required]
        if any(g not in args.group or not path for g, _, path in rows):
            p.error("invalid --required")
        old, new = [json.loads(f.read_text(encoding="utf-8")) for f in args.trees]
        result = compare(old, new, script, tuple(args.group), {path: g for g, _, path in rows})
    else:
        p.error("pass two trees, --selector, --sha256 and --group, or no arguments")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
