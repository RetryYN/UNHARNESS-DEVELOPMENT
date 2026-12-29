"""Run trusted same-repository PRs only. GitHub is read-only."""
import argparse
import ast
from contextlib import closing, contextmanager
from hashlib import sha256
from importlib import metadata
import math
from types import SimpleNamespace
import sqlite3
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "experiments/independent"))
import pr_check as pc
import pr_record

OWNER, NAME = "example", "project"
REF = "main"
URL = f"https://github.com/{OWNER}/{NAME}.git"


def live(base, requested):
    current, rows, _ = pc._pulls(OWNER, NAME, REF, ())
    if current != base:
        raise ValueError("base moved")
    selected = []
    for number, sha in requested:
        row = rows.get(number)
        if (not row or row["state"] != "OPEN" or row["isCrossRepository"] is not False
                or row["headRefOid"] != sha):
            raise ValueError(f"#{number} unavailable, foreign or moved")
        parent = row["parent"]
        if not pc.valid_parent(number, parent):
            raise ValueError(f"#{number} invalid parent")
        if parent in rows and parent not in [p["number"] for p in selected]:
            raise ValueError(f"#{number} needs #{parent} first")
        selected.append(dict(number=number, head=sha, parent=parent, target=row["baseRefName"],
                             branch=row["headRefName"]))
    return selected


def environment():
    packages = sorted((d.name.lower(), d.version) for d in metadata.distributions())
    return dict(os=platform.system(), autocrlf=False, python=platform.python_version(),
                node=subprocess.check_output(["node", "--version"], text=True).strip(),
                packages=sha256(json.dumps(packages).encode()).hexdigest())


def clone(folder):
    # Persist the checkout policy only in this disposable repository.
    subprocess.run(["git", "clone", "-q", "--no-checkout", "-c", "core.autocrlf=false",
                    URL, folder], check=True)


def checks(head):
    return pc._checks(f"{OWNER}/{NAME}", head)


def verify_ci(rows):
    for row in rows:
        if pc.ci_record_key(checks(row["head"])) != pc.ci_record_key(row["checks"]):
            raise ValueError("CI changed")


class Repository(pc.Repo):
    def graph(self, ref):
        # Avoid starting a Git process for each source file on Windows.
        ids = {oid for path, oid in self.files(ref).items()
               if path.endswith(pc.CODE) and oid not in self._text}
        if ids:
            raw = subprocess.check_output(["git", "cat-file", "--batch"], cwd=self.root,
                                          env=self.env, input=("\n".join(ids)+"\n").encode())
            offset = 0
            for _ in ids:
                end = raw.index(b"\n", offset)
                oid, kind, size = raw[offset:end].decode().split()
                if kind != "blob":
                    raise ValueError("unexpected source object")
                offset = end + 1 + int(size)
                self._text[oid] = raw[end+1:offset].decode("utf-8-sig", "replace")
                offset += 1
        return super().graph(ref)


class Trial(pc.Pull):
    def _reached(self, paths):
        if self.conflicts:
            return {}
        refs = (self.base, self.head, self.tree)
        try:
            for path in paths:
                if path.endswith(".py"):
                    for ref in (self.head, self.tree):
                        if path in self.repo.files(ref):
                            ast.parse(self.repo.read(ref, path))
            return super()._reached(paths)
        except (SyntaxError, UnicodeError, ValueError, KeyError, RecursionError):
            return {p: "full" for ref in refs for p in self.repo.files(ref)
                    if pc.is_test(p) or p == pc.DOCS}


def validate(row):
    if ("unreadable" in pc._run(row) or not pc._text(row["env"].get("runtime"))
            or not pc._when(row) or type(row.get("clean")) is not bool
            or any(state not in ("pass", "fail", "skip") for _, state in row["events"])):
        raise ValueError("invalid trial record")
    seconds = row.get("seconds", 0)
    if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
        raise ValueError("invalid elapsed time")
    return row


def read_runs(path):
    data = json.loads(path.read_text("utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
        raise ValueError("expected a runs list")
    return [validate(row) for row in data["runs"]]


@contextmanager
def slot(directory, tree, suite, env, runs):
    """One SQLite writer per key, shared only by lanes using this directory."""
    if directory is None:
        yield False
        return
    directory.mkdir(parents=True, exist_ok=True)
    key = json.dumps([tree, suite, env], sort_keys=True).encode()
    path = directory / (sha256(key).hexdigest() + ".sqlite")
    with closing(sqlite3.connect(path, timeout=900)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS result (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT)")
        saved = db.execute("SELECT body FROM result WHERE id=1").fetchone()
        if saved:
            row = validate(json.loads(saved[0]))
            if (row["tree"], row["suite"], row["env"]) != (tree, suite, env) or not row["clean"]:
                raise ValueError("shared result does not match request")
            if row not in runs:
                runs.append(row)
        before = len(runs)
        yield bool(saved)
        if len(runs) > before:
            row = validate(runs[-1])
            if (row["tree"], row["suite"], row["env"]) != (tree, suite, env) or not row["clean"]:
                raise ValueError("unexpected trial result")
            db.execute("INSERT OR REPLACE INTO result VALUES(1,?)", (json.dumps(row),))


def clean(repo, commit):
    return (repo.commit("HEAD") == commit
            and not repo.git("status", "--porcelain", "--untracked-files=all", "--ignored"))


def check_suite(pull, suite, env, runs, report, commit, check_only, save):
    repo, result = pull.repo, report[-1]
    relevant = [r for r in runs if r["suite"] == suite]
    matching = [r for r in relevant if r["tree"] == pull.tree and r["env"] == env]
    check = pc._check(pull, suite, matching, (), [])
    passed_here = check["state"] == "passed" and check["local"]["state"] == "passed"
    # A pass on another tree or OS cannot supply this result, but the independent check
    # still reports failures on the PR head and other systems.
    if len(relevant) != len(matching):
        combined = pc._check(pull, suite, relevant, (), [])
        if combined["state"] == "failed" or (combined["state"] == "missing" and check["state"] == "passed"):
            check = combined
    retry = (not matching and check["state"] == "failed") or (passed_here and check["state"] != "passed")
    if retry and not check_only and suite in repo.files(commit):
        # As in the independent check, a new trial can supersede earlier merges and a head
        # affected by base changes. The final verdict still uses every row.
        current = {pull.tree}
        if suite not in pull.moved(pull.fork)[0]:
            current.add(repo.tree(pull.head))
        blockers = [r for r in relevant if r["tree"] in current or r["env"]["os"] != env["os"]
                    or (passed_here and not pc._ended(r))]
        remaining = pc._check(pull, suite, blockers, (), [])["state"]
        if passed_here and remaining != "passed":
            check_only = True
        elif remaining != "failed":
            check = dict(check, state="missing")
    ci, local = check["ci"]["state"], check["local"]
    item = dict(suite=suite, reason=pull.needed[suite], ci=ci, outside=ci in pc.OUTSIDE, local=local["state"],
                state=check["state"], seconds=0, saved=0)
    result["suites"].append(item)
    if not clean(repo, commit):
        result["state"] = "dirty"
        item.update(action="not-run", state="missing")
        save(runs, report)
        raise ValueError("changed worktree")
    latest = pc._last([r for r in matching if r.get("clean")]) if matching else []
    if check["state"] == "failed" or any(
            r["exit"] or any(e[1] == "fail" for e in r["events"]) for r in latest):
        item["state"] = "failed"
        item["action"] = "known-failure"
    elif check["state"] == "passed" and ci == "passed":
        item["action"] = "CI"
    elif local["state"] == "passed" and local.get("attempt"):
        prior = next(r for r in matching if r["attempt"] == local["attempt"])
        item.update(action="same-tree-suite-env", saved=prior.get("seconds"),
                    attempt=prior["attempt"])
    elif check_only or suite not in repo.files(commit) or check["state"] != "missing":
        item["action"] = "not-run"
    else:
        start = monotonic()
        attempt = uuid4().hex
        row_out = dict(commit=commit, tree=pull.tree, suite=suite, env=env,
                       at=datetime.now(timezone.utc).isoformat(), attempt=attempt,
                       source="local-trial", selected=[], events=[], clean=True, exit=130)
        runs.append(row_out)
        item.update(action="running", state="pending", attempt=attempt)
        save(runs, report)
        try:
            row_out.update(pr_record.record(repo.root, suite, "local-trial"))
            if any(env.get(k) != value for k, value in row_out["env"].items()):
                raise ValueError("runtime changed")
            row_out["env"] = env
        except (KeyboardInterrupt, OSError, subprocess.SubprocessError, ValueError):
            row_out["clean"] = clean(repo, commit)
            item.update(action="interrupted", state="failed")
            result["state"] = "interrupted"
            raise
        finally:
            item["seconds"] = row_out["seconds"] = round(monotonic() - start, 4)
            save(runs, report)
        if not row_out["clean"] or not clean(repo, commit):
            row_out["clean"] = False
            result["state"] = "dirty"
            item.update(action="dirty", state="failed" if row_out["exit"] else "missing")
            save(runs, report)
            raise ValueError("changed worktree")
        checked = pc._check(pull, suite, [*relevant, validate(row_out)], (), [])
        state = checked["state"]
        if row_out["exit"] or any(event == "fail" for _, event in row_out["events"]):
            state = "failed"
        elif suite != pc.DOCS and not row_out["events"]:
            state = "missing"
        item.update(action="ran", attempt=row_out["attempt"], state=state,
                    local=checked["local"]["state"], count=len(row_out["events"]))
        save(runs, report)


def collect(repo, base, pulls, previous, verify, save, *, check_only=False, shared=None):
    # The object store is the disposable clone. Child tests must see the trial commits.
    for key in ("GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        repo.env.pop(key, None)
    top, blocked = base, set()
    runs, report = [validate(r) for r in previous], []
    system = environment()
    stack = pc.dependencies([SimpleNamespace(repo=repo, row=r, number=r["number"],
                                             head=r["head"], base=base) for r in pulls])
    for row in pulls:
        verify()
        n = row["number"]
        result = dict(pr=n, head=row["head"], base=top, suites=[], state="pending")
        report.append(result)
        parent_number = row.get("parent")
        if not pc.valid_parent(n, parent_number):
            result.update(state="parent-held", why="invalid parent")
            blocked.add(n)
            continue
        if parent_number in blocked or any(
                parent["state"] == "stale" or parent["pr"] in blocked for parent in stack[n]):
            result["state"] = "parent-held"
            blocked.add(n)
            continue
        pull = Trial(repo, row, top)
        pull.heads = [p["head"] for p in pulls]
        if pull.conflicts:
            result.update(state="conflict", paths=[c["path"] for c in pull.conflicts])
            blocked.add(n)
            continue
        commit = repo.join(pull.tree, top, pull.head)
        repo.git("checkout", "-q", "--detach", commit)
        result.update(tree=pull.tree, state="running")
        for suite in sorted(pull.needed):
            runtime = "Python " + system["python"] if suite.endswith(".py") else "Node " + system["node"]
            env = dict(system, runtime=runtime)
            with slot(shared, pull.tree, suite, env, runs) as recorded:
                if shared is not None:
                    verify()
                check_suite(pull, suite, env, runs, report, commit, check_only or recorded, save)
                if shared is not None and result["suites"][-1]["action"] == "ran":
                    verify()
        states = {i["state"] for i in result["suites"]}
        if states & {"failed", "missing"}:
            result["state"] = "failed" if "failed" in states else "missing"
            blocked.add(n)
        else:
            result["state"] = "complete"
            top = commit
        save(runs, report)
    verify()
    save(runs, report)
    return runs, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base")
    parser.add_argument("prs", nargs="+", help="NUMBER:FULL_SHA in integration order")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--reuse", type=Path, action="append", default=[])
    parser.add_argument("--check-only", action="store_true", help="List gaps without starting tests")
    parser.add_argument("--shared", type=Path, help="Trusted local directory common to concurrent lanes")
    args = parser.parse_args()
    if not re.fullmatch("[0-9a-f]{40}", args.base) or not all(
            re.fullmatch("[1-9][0-9]*:[0-9a-f]{40}", v) for v in args.prs):
        parser.error("full SHAs required")
    requested = [(int(p.split(":")[0]), p.split(":")[1]) for p in args.prs]
    if len(dict(requested)) != len(requested):
        parser.error("duplicate PR")
    if args.out.resolve().is_relative_to(ROOT):
        parser.error("use a new output folder outside the worktree")
    if args.shared and args.shared.resolve().is_relative_to(ROOT):
        parser.error("use a shared folder outside the worktree")
    start = monotonic()
    pulls = live(args.base, requested)

    def verify():
        if live(args.base, requested) != pulls:
            raise ValueError("PR target changed")

    args.out.mkdir(parents=True)

    def write(name, data):
        path = args.out / name
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf8")
        tmp.replace(path)

    def save(runs, report):
        write("partial.json", dict(runs=runs))
        items = [s for p in report for s in p["suites"]]
        totals = dict(ci=sum(s["ci"] == "passed" for s in items),
                      outside=sum(s["outside"] for s in items),
                      missing=sum(s["state"] == "missing" for s in items),
                      failed=sum(s["state"] == "failed" for s in items),
                      reused=sum(s["action"] == "same-tree-suite-env" for s in items))
        write("summary.json", dict(base=args.base, pulls=report, totals=totals, elapsed=round(monotonic()-start, 3),
                                   seconds=sum(s["seconds"] for s in items),
                                   saved=sum(s["saved"] or 0 for s in items),
                                   untimed=sum(s["saved"] is None for s in items)))

    previous = [r for path in args.reuse for r in read_runs(path)]
    rows = [p | {"checks": checks(p["head"])} for p in pulls]
    with TemporaryDirectory() as folder:
        clone(folder)
        with Repository(folder) as repo:
            for branch, sha in [(REF, args.base), *((p["branch"], p["head"]) for p in rows)]:
                if repo.commit("refs/remotes/origin/" + branch) != sha:
                    raise ValueError("clone tip mismatch")
            _, report = collect(repo, args.base, rows, previous, verify, save, check_only=args.check_only,
                                shared=args.shared)
    verify_ci(rows)
    verify()
    (args.out / "partial.json").rename(args.out / "evidence.json")
    return int(any(p["state"] != "complete" for p in report))


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, sqlite3.Error, subprocess.SubprocessError, ValueError, KeyError) as error:
        print(f"collection stopped: {error}", file=sys.stderr)
        sys.exit(2)
