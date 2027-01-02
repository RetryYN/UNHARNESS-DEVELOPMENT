"""Compare real pull requests with the evidence recorded for them.
Reads GitHub and Git objects only. Never runs, merges or comments on the inspected PRs.
"""
import argparse
import ast
from collections import Counter, deque
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

if __package__:
    from . import ci_coverage as ci
    from .check_registry import ROOT, declarations
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import ci_coverage as ci
    from check_registry import ROOT, declarations
    sys.path.pop(0)

CODE = (".py", ".ts", ".mjs", ".js")
DOCS = "tools/check_vmodel_docs.py"
WORKFLOW = ".github/workflows/design.yml"
FULL = "full"  # The impact is unknown, so the check goes back to every test.
OUTSIDE = ("not_in_workflow", "not_triggered", "wrong_environment")
GITHUB_REVIEWS_UNAVAILABLE = "GitHubのレビューを取得できない"
STEPS = {"python3 -B tools/check_vmodel_docs.py": "design",
         "python3 -B -m unittest discover -s tools -p 'test_*.py'": "tools",
         "node --test unharness/*.test.ts": "unharness"}


def is_test(path):
    name = PurePosixPath(path).name
    return (name.startswith("test_") and name.endswith(".py")) or name.endswith((".test.ts", ".test.mjs"))


def ci_group(suite):
    """The hosted job's three groups. Everything else is outside that workflow."""
    path = PurePosixPath(suite)
    if suite == DOCS:
        return "design"
    if path.parent == PurePosixPath("tools") and suite.endswith(".py"):
        return "tools"
    return "unharness" if path.parent == PurePosixPath("unharness") and suite.endswith(".test.ts") else None


class Repo:
    """Trial merges write their objects to a temporary store, not to the inspected repository."""

    def __init__(self, root=ROOT):
        self.root, self._store = Path(root), TemporaryDirectory()
        shared = subprocess.check_output(["git", "rev-parse", "--path-format=absolute", "--git-path", "objects"],
                                         cwd=root, text=True).strip()
        self.env = os.environ | {"GIT_OBJECT_DIRECTORY": self._store.name,
                                 "GIT_ALTERNATE_OBJECT_DIRECTORIES": shared}
        for role in ("AUTHOR", "COMMITTER"):
            self.env |= {f"GIT_{role}_NAME": "trial", f"GIT_{role}_EMAIL": "",
                         f"GIT_{role}_DATE": "2000-01-01T00:00:00Z"}
        self._files, self._graph, self._text = {}, {}, {}
        # Only immutable objects verified in this Repo. Never reuse a branch, failed lookup or remote result.
        self._commits, self._trees, self._ancestry = set(), {}, {}
        # A shallow boundary may move during a fetch, changing ancestry even for known commits.
        self._shallow = self.git("rev-parse", "--is-shallow-repository").strip() != "false"

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self._store.cleanup()

    def git(self, *args, codes=(0,)):
        done = subprocess.run(["git", *args], cwd=self.root, env=self.env, capture_output=True)
        if done.returncode not in codes:
            raise ValueError(f"git {args[0]}: {done.stderr.decode('utf-8', 'replace').strip()}")
        return done.stdout.decode("utf-8", "replace")

    def commit(self, ref):
        if ref in self._commits:
            return ref
        oid = self.git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip()
        self._commits.add(oid)
        return oid

    def known(self, ref):
        """A record can name a commit that was never fetched here. That must not stop the other records."""
        try:
            return self.commit(ref) if isinstance(ref, str) else None
        except ValueError:
            return None

    def tree(self, commit):
        if commit not in self._trees:
            tree = self.git("rev-parse", commit + "^{tree}").strip()
            if commit not in self._commits:
                return tree
            self._trees[commit] = tree
        return self._trees[commit]

    def holds(self, tree):
        return not subprocess.run(["git", "cat-file", "-e", tree + "^{tree}"], cwd=self.root, env=self.env,
                                  capture_output=True).returncode

    def contains(self, commit, ancestor):
        key = commit, ancestor
        if key not in self._ancestry:
            code = subprocess.run(["git", "merge-base", "--is-ancestor", ancestor, commit],
                                  cwd=self.root, env=self.env, capture_output=True).returncode
            if self._shallow or code not in (0, 1) or not self._commits.issuperset(key):
                return code == 0
            self._ancestry[key] = code == 0
        return self._ancestry[key]

    def merge_base(self, a, b):
        oid = self.git("merge-base", a, b).strip()
        self._commits.add(oid)
        return oid

    def changed(self, a, b):
        return self.git("diff", "--no-renames", "--name-only", "-z", a, b).split("\0")[:-1]

    def merge(self, ours, theirs):
        """Return the planned tree and the conflicts, without a checkout or a ref update."""
        out = self.git("merge-tree", "--write-tree", "--name-only", "-z", ours, theirs, codes=(0, 1))
        tree, *rest = out.split("\0")
        paths = rest[:rest.index("")] if "" in rest else []
        return tree, [{"path": path, "places": self._places(tree, path)} for path in dict.fromkeys(paths)]

    def _places(self, tree, path):
        try:
            lines = self.git("cat-file", "blob", f"{tree}:{path}").splitlines()
        except ValueError:
            return []  # For example, one side deleted the file.
        places, heading, side = [], None, None
        for number, line in enumerate(lines, 1):
            if line.startswith("<<<<<<< "):
                places.append({"line": number, "after": heading, "ours": None, "theirs": None})
                side = "ours"
            elif side and line.startswith("======="):
                side = "theirs"
            elif side and line.startswith(">>>>>>> "):
                side = None
            elif side:
                if places[-1][side] is None and line.strip():
                    places[-1][side] = line.strip()[:80]
            elif re.match(r"#{1,6} |\s*(def|class|export|function) ", line):
                heading = line.strip()[:80]
        return places

    def join(self, tree, *parents):
        return self.git("commit-tree", tree, *(arg for p in parents for arg in ("-p", p)), "-m", "trial").strip()

    def files(self, ref):
        if ref not in self._files:
            rows = self.git("ls-tree", "-rz", ref).split("\0")[:-1]
            self._files[ref] = {name: info.split()[2] for info, name in (row.split("\t", 1) for row in rows)}
        return self._files[ref]

    def read(self, ref, path):
        oid = self.files(ref)[path]
        if oid not in self._text:
            self._text[oid] = self.git("cat-file", "blob", oid).removeprefix("﻿")
        return self._text[oid]

    def graph(self, ref):
        """Which files each code file imports or names. Used to choose tests, not to approve."""
        if ref not in self._graph:
            files = self.files(ref)
            by_name = {}
            for path in files:
                by_name.setdefault(posixpath.basename(path), []).append(path)
            self._graph[ref] = {p: _references(p, self.read(ref, p), files, by_name)
                                for p in files if p.endswith(CODE)}
        return self._graph[ref]

    def ids(self, suite, *refs):
        """IDs declared on either side, so that removing a test stays visible, and if all could be read."""
        found, whole = {}, False
        for ref in refs:
            if suite in self.files(ref):
                whole = whole is not None
                text = self.read(ref, suite)
                try:
                    names = declarations(PurePosixPath(suite), text)
                    # A test registered in a loop on the same line has a name that only the runner knows.
                    if not suite.endswith(".py") and len(re.findall(r"(?<![\w.$])test\s*[(.]", text)) > len(names):
                        whole = None
                except (ValueError, SyntaxError):
                    # One unreadable registration does not hide the names that can be read.
                    names, whole = _readable(suite, text), None
                found |= dict.fromkeys(names)
        return list(found), bool(whole)


def _readable(suite, text):
    if not suite.endswith(".py"):
        return [a or b for a, b in re.findall(r"""^test\((?:'([^'\\]+)'|"([^"\\]+)"),""", text, re.M)]
    try:
        body = ast.parse(text).body
    except SyntaxError:
        return []
    return [f"{cls.name}.{fn.name}" for cls in body if isinstance(cls, ast.ClassDef) for fn in cls.body
            if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name.startswith("test")]


def _references(path, text, files, by_name):
    here = posixpath.dirname(path)
    found = set()

    def locate(name):
        """The closest match first. A bare name elsewhere counts only when nothing is closer."""
        name = name.replace("\\", "/")
        for option in (posixpath.normpath(posixpath.join(here, name)), posixpath.normpath(name)):
            if option in files:
                return [option]
        base = posixpath.basename(name)
        tail = "/" + posixpath.normpath(name).lstrip("./")
        return [p for p in by_name.get(base, ()) if ("/" + p).endswith(tail)
                and ("/" in name.lstrip("./") or p.endswith(CODE))]

    if path.endswith(".py"):
        try:
            nodes = list(ast.walk(ast.parse(text)))
        except SyntaxError:
            return found
        for node in nodes:
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                stem = node.module or ""
                names = [n for n in [stem, *(f"{stem}.{a.name}".strip(".") for a in node.names)] if n]
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value.endswith((*CODE, ".json", ".md")) and "\n" not in node.value:
                    found.update(locate(node.value))
            for name in names:
                if name.partition(".")[0] not in sys.stdlib_module_names:
                    found.update(locate(name.replace(".", "/") + ".py"))
    else:
        for name in re.findall(r"""["'`]([^"'`\n]+\.(?:py|ts|mjs|js|json|md))["'`]""", text):
            found.update(locate(name))
    return found - {path}


def needed(repo, paths, *refs):
    """Tests that can observe the change, each with one reason. Not a list of mandatory CI."""
    reasons, tests = {}, set()
    reach = {}
    for ref in refs:
        graph = repo.graph(ref)
        reverse = {}
        for source, targets in graph.items():
            for target in targets:
                reverse.setdefault(target, set()).add(source)
        for path in paths:
            queue, seen = deque([(path, 0)]), {path}
            while queue:
                target, depth = queue.popleft()
                # Prose reaches its reader and that reader's own tests, not every later import.
                if path.endswith(".md") and depth == 2:
                    continue
                for user in reverse.get(target, ()):
                    if user not in seen:
                        seen.add(user)
                        queue.append((user, depth + 1))
            reach.setdefault(path, set()).update(seen)
        tests |= {p for p in graph if is_test(p)}
    for path in paths:
        users = reach[path]
        hits = sorted(users & tests)
        if path.endswith(".md") or path.startswith("docs/") or DOCS in users:
            reasons.setdefault(DOCS, path)
        elif not hits:
            folder = posixpath.dirname(path)
            near = sorted(t for t in tests if folder and posixpath.dirname(t) == folder)
            for test in near:
                reasons.setdefault(test, f"影響不明 {path}")
            if not near:
                reasons[FULL] = f"影響不明 {path}"
        for test in hits:
            reasons.setdefault(test, path)
    if FULL in reasons:
        why = reasons.pop(FULL)
        for test in (DOCS, *sorted(tests)):
            reasons.setdefault(test, why)
    return reasons


class Pull:
    """Everything Git can say about one pull request."""

    def __init__(self, repo, row, base):
        self.repo, self.row, self.number = repo, row, row["number"]
        self.head = repo.commit(row["head"])
        self.base = repo.commit(row.get("base") or base)
        self.fork = repo.merge_base(self.base, self.head)
        self.paths = repo.changed(self.fork, self.head)
        self.tree, self.conflicts = repo.merge(self.base, self.head)
        self.needed = self._reached(self.paths)
        self.lead, self.own = None, self.paths
        self.heads, self.listed = [self.head], set()  # Versions and tested contents of every pull request given.
        self._delta = {}

    def _reached(self, paths):
        """A test that only the base gained can use a file that only the head has. The planned merge shows both."""
        return needed(self.repo, paths, self.base, self.head, *(() if self.conflicts else (self.tree,)))

    def ids(self, suite, run):
        """The IDs that this run has to show, and if that is all of them. A merge also holds the tests of its base."""
        tree = run["tree"]
        if tree == self.tree and not self.conflicts:
            return self.repo.ids(suite, self.base, self.tree)
        bases = [p for p in map(self.repo.known, _parents(self.repo, run)) if p and p != self.head]
        if bases and _trial(self, run):
            if not self.repo.holds(tree):
                self.repo.merge(bases[0], self.head)  # Rebuilds the content of a trial made in another clone.
            if self.repo.holds(tree):
                return self.repo.ids(suite, *bases, tree)
        found, whole = self.repo.ids(suite, self.fork, self.head)
        return found, whole and tree == self.repo.tree(self.head)

    def moved(self, seen):
        """Tests and files affected by what the base gained after the evidence was taken."""
        if seen not in self._delta:
            seen_base = self.repo.commit(seen)
            # A child already holding its merged parent plans the same tree, so nothing new was added.
            same = not self.conflicts and self.repo.merge(seen_base, self.head) == (self.tree, [])
            paths = [] if same else self.repo.changed(seen_base, self.base)
            self._delta[seen] = (set(self._reached(paths)), set(paths)) if paths else (set(), set())
        return self._delta[seen]


def _when(row, key="at"):
    """When the issuer made this record. Not when it was delivered."""
    try:
        at = datetime.fromisoformat(row[key])
    except (KeyError, TypeError, ValueError):
        return None
    return at if at.tzinfo else None


def _ended(row):
    """When the outcome was settled. A decision or a review has one moment, but a run takes time."""
    start, end = _when(row), _when(row, "ended") if "suite" in row else _when(row)
    return end if start and end and start <= end else None


def _began(row):
    """When the row began, if its place in the order can be shown. A run without a valid end replaces nothing."""
    return _when(row) if _ended(row) else None


def _last(rows):
    """Every row that may be the newest one. The order in which rows arrived proves nothing."""
    newest = max(filter(None, map(_began, rows)), default=None)
    # Only a row that began after another one had ended replaces it. Runs that overlap are both kept.
    return [row for row in rows if not (end := _ended(row)) or end >= newest]


def _leads(other, pull, common, parents):
    """Which of two diverged pull requests is the lead. Only the other one has to follow it."""
    def above(number):
        seen = []
        while (number := parents.get(number)) and number not in seen:
            seen.append(number)
        return seen

    if pull.number in above(other.number):
        return False
    if other.number in above(pull.number) or common == other.head:
        return True
    # A commit taken in by a merge is not on the first-parent line of the one that took it.
    line = lambda p: common in pull.repo.git("rev-list", "--first-parent", p.head).split()
    mine, theirs = line(pull), line(other)
    return theirs if mine != theirs else other.number < pull.number


def valid_parent(number, parent):
    """Only a distinct positive PR number can be followed through the dependency graph."""
    return parent is None or (type(parent) is int and parent > 0 and parent != number)


def dependencies(pulls):
    """Shared commits show a stack. The base branch only adds the lead it names."""
    result = {}
    # The collector supplies only the row and Git references, before a trial Pull exists.
    parents = {p.number: p.row.get("parent") for p in pulls if valid_parent(p.number, p.row.get("parent"))}
    for pull in pulls:
        rows = []
        for other in pulls:
            if other is pull or other.base != pull.base:
                continue
            common = pull.repo.merge_base(pull.head, other.head)
            unrelated = pull.repo.contains(pull.base, common) and other.number != parents.get(pull.number)
            if unrelated or common == pull.head or not _leads(other, pull, common, parents):
                continue  # Only base history is shared, or the other PR is stacked on this one.
            rows.append({"pr": other.number, "included": common,
                         "state": "current" if common == other.head else "stale"})
        result[pull.number] = rows
    for pull in pulls:
        # Two children of one lead share its commits. That does not make one of them the lead of the other.
        def from_lead(row):
            return any(pull.repo.contains(mine["included"], row["included"])
                       and pull.repo.contains(theirs["included"], row["included"])
                       for mine in result[pull.number] for theirs in result[row["pr"]] if mine["pr"] == theirs["pr"])

        rows = [row for row in result[pull.number] if row["state"] == "current" or not from_lead(row)]
        result[pull.number] = rows
        if rows:
            # The nearest lead leaves the smallest remaining diff.
            pull.lead = min((r["included"] for r in rows),
                            key=lambda c: len(pull.repo.changed(c, pull.head)))
            pull.own = pull.repo.changed(pull.lead, pull.head)
    return result


def _count(value):
    return type(value) is int and value >= 0


def ci_record_key(value):
    """Preserve JSON types throughout a CI response while ignoring object key order."""
    return json.dumps(value, sort_keys=True)


def _ci(pull, suite, environments):
    group = ci_group(suite)
    row = pull.row.get("checks")
    if not isinstance(row, list):
        error = row.get("error") if isinstance(row, dict) else None
        return {"state": "unavailable", "why": error or "CIの記録を取得していない"}
    if any(ref.files(r).get(WORKFLOW) != ci.DESIGN_BLOB for ref, r in
           ((pull.repo, pull.base), (pull.repo, pull.head))):
        return {"state": "unavailable", "why": "CI設定が照合用の版と違う"}
    if group is None:
        return {"state": "not_in_workflow"}
    if group not in ci.triggered(pull.paths):
        return {"state": "not_triggered"}
    if any(not isinstance(r, dict) or not _sha(r.get("head")) for r in row):
        return {"state": "unavailable", "why": "CIの対象版を読めない"}
    runs = [r for r in row if r["head"] == pull.head]
    if not runs:
        return {"state": "old_version" if row else "no_record"}
    if not all(type(r.get(k)) is int for r in runs for k in ("run", "attempt")):
        return {"state": "unavailable", "why": "実行の順番を読めない"}
    order = lambda r: (r["run"], r["attempt"])
    run = max(runs, key=order)
    # Python dictionary equality treats 1, 1.0 and True as equal, even inside a different step.
    latest = {ci_record_key(r) for r in runs if order(r) == order(run)}
    if len(latest) != 1:
        return {"state": "unavailable", "why": "同じ試行の記録が食い違う"}
    if not isinstance(run.get("steps"), dict) or not isinstance(run.get("env"), dict):
        return {"state": "unavailable", "why": run.get("error") or "CIの段または環境を読めない"}
    step = run["steps"].get(group)
    out = {"run": run.get("run"), "attempt": run.get("attempt"), "env": run.get("env"),
           "ids": "発行元に試験IDの記録なし"}
    if run.get("error") or not isinstance(step, dict) or not step:
        return out | {"state": "unavailable", "why": run.get("error", "段の記録なし")}
    if step.get("conclusion") != "success":
        return out | {"state": "failed" if step.get("conclusion") == "failure" else "not_run"}
    if run["env"].get("os") != "Linux":
        return out | {"state": "unavailable", "why": "CIのOSがLinuxと確認できない"}
    if not _text(run.get("merged_into")):
        return out | {"state": "unavailable", "why": "試験した基準の版が不明"}
    try:
        seen = pull.repo.commit(run["merged_into"])
    except ValueError:
        return out | {"state": "unavailable", "why": "試験した基準の版を取得できない"}
    if suite in pull.moved(seen)[0]:
        return out | {"state": "stale", "why": "試験後に基準が変わり、この試験へ影響する"}
    skipped = step.get("skipped", 0) if group != "design" else 0
    if group != "design" and (not _count(step.get("tests")) or not _count(skipped)
                              or not (step["tests"] or skipped)):
        return out | {"state": "unavailable", "why": "試験件数を読めない"}
    if environments and "Linux" not in environments:
        # Current and not failed. The required system still needs its own result.
        return out | {"state": "wrong_environment", "whole": not skipped}
    if skipped:
        return out | {"state": "skipped", "why": f"{group}全体でskip {skipped}件"}
    return out | {"state": "passed"}


def _parents(repo, row):
    seen = repo.known(row.get("commit"))
    return repo.git("rev-parse", seen + "^@").split() if seen else row.get("parents") or ()


def _trial(pull, row):
    """Whether this run tested a merge of the current version into some base, whichever base that was."""
    seen = pull.repo.known(row.get("commit"))
    if seen and any(pull.repo.contains(head, seen) for head in pull.heads):
        return False  # A version of a pull request, such as a child that took in this one.
    parents = _parents(pull.repo, row)
    return len(parents) > 1 and pull.head in parents


def _concerns(pull, row, trees):
    """Whether an unreadable run may belong to this pull request."""
    if row["tree"] in trees or _trial(pull, row):
        return True
    if seen := pull.repo.known(row["commit"]):
        return pull.repo.tree(seen) in trees
    if row["tree"] in pull.listed:
        return pull.head in row["parents"]  # The tested content belongs to another pull request.
    if row["tree"] and row["commit"] and not row["torn"]:
        # A lone parent equal to this head means a version stacked on it, not a merge.
        # A merge with this head among multiple parents was handled by _trial above.
        return False
    # What is left of the parents can still name this pull request, or another one.
    return pull.head in row["parents"] or not set(pull.heads) & set(row["parents"])


def _settle(group, look):
    """The last attempts and what they show. A skip settles nothing, so the failure before it still counts."""
    last = _last(group)
    result = look(last)
    if result["state"] == "skipped":
        ran = _last([r for r in group if look([r])["state"] != "skipped"])
        if ran and (before := look(ran))["state"] in ("failed", "incomplete"):
            return last + ran, before
    return last, result


def _repaired(last, again, look, passed):
    """Whether clean runs of the present plan all pass, and began after what did not pass had ended."""
    again = _last([r for r in again if r["clean"]])
    started = max(filter(None, map(_began, again)), default=None)
    return (started and passed(again)["state"] == "passed"
            and all((end := _ended(row)) and end < started for row in last if look([row])["state"] != "passed"))


def _local(pull, suite, runs, environments, approved, hosted=None, whole=False):
    if suite not in pull.repo.files(pull.head if pull.conflicts else pull.tree) and not _removed(pull, suite, approved):
        return {"state": "passed", "why": "合流後の版にない試験。このPRでの削除は独立判定が承認"}
    rows = [r for r in runs if r["suite"] == suite]
    # A tree is the exact tested content. It also covers a planned merge tested in isolation.
    trees = {pull.repo.tree(pull.head): pull.fork}
    if not pull.conflicts:
        trees[pull.tree] = pull.base
    if any("unreadable" in r and r["suite"] in (suite, None) and _concerns(pull, r, trees) for r in runs):
        return {"state": "incomplete", "why": "試験の記録を読めない"}
    # The pull request alone, its planned merge and every system are separate subjects.
    # Inside one, a later clean attempt replaces the earlier ones. A pass on one never repairs another.
    subjects = {}
    for row in rows:
        if "unreadable" not in row:
            subjects.setdefault((row["tree"], row["env"]["os"]), []).append(row)
    look = lambda last: _worst([_attempt(pull, suite, r, approved) for r in last])

    results = []
    for (tree, system), group in subjects.items():
        # A dirty tree says nothing about this version, so it cannot replace a clean attempt.
        clean = [r for r in group if r["clean"]]
        now = tree in trees and suite not in pull.moved(trees[tree])[0]
        if tree not in trees:
            clean = group = [r for r in clean if _trial(pull, r)]
            if not clean:
                continue
        last, result = _settle(clean or group, look)
        if clean and not now:
            if result["state"] == "passed":
                if tree not in trees:
                    continue
                result |= {"state": "stale", "why": "基準の変更がこの試験へ影響する"}
            # A base that moved on does not show that the failure went away. Only the present planned merge can.
            elif not pull.conflicts and _repaired(last, subjects.get((pull.tree, system), ()), look, look):
                continue
            else:
                result |= {"why": "基準が進む前の結果。現在の合流予定で取り直す"}
        results.append((system, result))
    if not results:
        mine = [r for r in rows if (seen := pull.repo.known(r["commit"])) and pull.repo.contains(pull.head, seen)]
        return {"state": "old_version" if mine else "no_record"}
    # A failure shows even on a system that is not required, but nothing else there can stand in for the required one.
    # A skip also shows where the hosted check says that it ran everything.
    results = [result | {"state": "wrong_environment"} if environments and system not in environments
               and (result["state"] == "passed" or result["state"] == "skipped" and not (whole and system == hosted))
               else result for system, result in results]
    # Expired and dirty records settle nothing, so they count only when there is nothing better.
    order = ("failed", "incomplete", "skipped", "passed")
    # Between equals, the system that is required or was hosted is the one that counts.
    near = environments or [hosted]
    return min(results, key=lambda r: (order.index(r["state"]) if r["state"] in order else len(order),
                                       r["env"]["os"] not in near))


def _worst(results):
    """Any of these may be the last attempt, so the worst one counts."""
    order = ("failed", "incomplete", "skipped", "stale", "unavailable", "passed")
    worst = min(results, key=lambda r: (order.index(r["state"]), str(r["attempt"])))
    return worst if len({r["state"] for r in results}) == 1 else worst | {"order": "unknown"}


def _attempt(pull, suite, run, approved, ids=None):
    """What one run shows about the content it tested. A mix has no pull request, only the IDs it has to show."""
    out = {"attempt": run["attempt"], "env": run["env"], "source": run.get("source", "手元")}
    if not run["clean"]:
        return out | {"state": "unavailable", "why": "変更のない作業木での結果ではない"}
    if suite == DOCS:
        return out | {"state": "failed" if run["exit"] else "passed"}
    declared, whole = pull.ids(suite, run) if ids is None else (ids, False)
    # A decision accepts that a removed test did not run. It does not excuse the result of one that did.
    accepted = {i for i in _gone(pull, suite) if _name(suite, i) in approved} if approved else ()
    batch = ci.Batch(run["tree"], run["attempt"], suite, run["env"].get("runtime", ""), "full")
    expected = declared if whole else dict.fromkeys([*run["selected"], *declared])
    required = [i for i in expected if i not in accepted or i in run["selected"]]
    checked = ci.assess(batch, required, run["selected"], [(batch, key, state) for key, state in run["events"]],
                        run["exit"])
    states = {"observed": "passed", "defect": "failed", "incomplete": "skipped", "interrupted": "failed"}
    out |= {"state": states.get(checked["status"], "incomplete"), "tests": len(run["events"]),
            "ids": "宣言と一致" if whole else "実行側の一覧だけ"}
    detail = {k: checked[k] for k in ("missing_selection", "unexpected_selection", "missing_events",
                                      "unexpected_events", "failed", "unverified") if checked[k]}
    return out | ({"detail": detail} if detail else {})


def _name(suite, i):
    """How a decision names a removed test. Another file can have a test with the same ID."""
    return suite if i == suite else f"{suite}::{i}"


def _gone(pull, suite):
    """Test IDs this pull request drops."""
    old, new = (pull.repo.files(ref).get(suite) for ref in (pull.fork, pull.head))
    if suite == DOCS or old is None or old == new:
        return []
    before, _ = pull.repo.ids(suite, pull.fork)
    after, _ = pull.repo.ids(suite, pull.head)
    # A suite whose names cannot be read is still named itself when it disappears.
    return [i for i in before if i not in after] or ([suite] if new is None and not before else [])


def _removed(pull, suite, approved):
    """What this pull request drops without an independent decision. CI cannot show it."""
    return [name for i in _gone(pull, suite) if (name := _name(suite, i)) not in approved]


def _together(repo, base, stages, runs):
    """Failures on the content of several pull requests, under the one that has to wait for each of them.
    A pull request that passes alone can break a test that an earlier one adds.
    Also the runs that this settles. They do not count again as results of one pull request alone."""
    plans, mixes, held, settled = [tree for _, tree in stages], {}, {}, {}
    for at, tree in enumerate(plans):
        mixes.setdefault(tree, range(at + 1))
    # The content of one pull request, alone or in its planned merge, is judged with that pull request.
    rows = [r for r in runs if not any(r["tree"] in p.listed for p, _ in stages) and r.get("clean", True)]
    alone = lambda suite, row, ids=(): _attempt(None, suite, row, (), ids)
    subjects = {}
    for at, row in enumerate(rows):
        if "unreadable" in row:
            subjects[row["tree"], row["suite"], at] = [row]
        else:
            subjects.setdefault((row["tree"], row["suite"], row["env"]["os"]), []).append(row)
    bad = {key: group for key, group in subjects.items() if "unreadable" in group[0]
           or any(alone(key[1], r)["state"] != "passed" for r in group)}
    if any(tree not in mixes for tree, *_ in bad):
        # Two of them can also have been tested without the ones that the plan now puts in between.
        for i, (one, _) in enumerate(stages):
            top = repo.join(one.tree, base, one.head)
            for j, (two, _) in enumerate(stages[i + 1:], i + 1):
                tree, conflicts = repo.merge(top, two.head)
                if not conflicts:
                    mixes.setdefault(tree, (i, j))

    def named(pull, row):
        """Without the content, the parents still show a merge of this version into something other than the base."""
        return _trial(pull, row) and any(not (seen := repo.known(p)) or not repo.contains(base, seen)
                                         for p in _parents(repo, row) if p != pull.head)

    def adds(i, members):
        """What this one brings into the content. A child also shows the changes of the lead below it."""
        pull = stages[i][0]
        under = {pull.fork, *(repo.merge_base(stages[m][0].head, pull.head) for m in members if m < i)}
        nearest = [one for one in under if not any(one != two and repo.contains(two, one) for two in under)]
        return set.intersection(*(set(repo.changed(one, pull.head)) for one in nearest))

    for (tree, suite, system), group in bad.items():
        members = mixes.get(tree) or [i for i, (p, _) in enumerate(stages) if any(named(p, r) for r in group)]
        # The present plan that holds all of them and still has the test.
        plan = next((t for t in plans[members[-1]:] if suite is None or suite in repo.files(t)), None) if members else None
        if plan is None:
            continue

        def settle():
            for p in (stages[i][0] for i in members):
                settled.setdefault(p.number, set()).update(map(id, group))

        state = "incomplete"
        if "unreadable" not in group[0]:
            if not any(alone(suite, r)["state"] in ("failed", "incomplete") for r in group):
                settle()  # A skip or a missing record is no failure. Only what a run showed to be wrong counts here.
                continue
            # A pass of some tests does not show that the others pass, even if no run has selected them yet.
            now, ran = repo.ids(suite, plan)[0], {i for r in group for i in r["selected"]}
            then = repo.ids(suite, tree)[0] if tree in mixes else now
            look = lambda ids: lambda rows: _worst(
                [one if (one := alone(suite, r))["state"] == "skipped" else alone(suite, r, ids) for r in rows])
            judge = look([*then, *ran.difference(then)])
            last, result = _settle(group, judge)
            state = result["state"]
            again = [r for r in runs if "unreadable" not in r and (r["tree"], r["suite"], r["env"]["os"]) == (plan, suite, system)]
            harmless = state not in ("failed", "incomplete")
            # The plan can lack a declared test of the older content, but not one that only the runner knows.
            if harmless or _repaired(last, again, judge, look([*now, *ran.difference(then, now)])):
                # Parents alone do not show what else was in the content, so a failure there also ends for each on its own.
                if harmless or tree in mixes:
                    settle()
                continue
        # The last one that can affect the test waits. If none can, the failure is not theirs.
        late = next((p for i, p in ((i, stages[i][0]) for i in reversed(members))
                     if suite is None or suite in needed(repo, adds(i, members), plan, p.head)), None)
        if late:
            if tree in mixes:
                settle()
            mixed = [stages[i][0] for i in members]
            # Parents alone do not show which one is to blame, so then all of them wait.
            for pull in [late] if tree in mixes else mixed:
                found = {"suite": suite, "state": state, "with": [p.number for p in mixed if p is not pull]}
                if found not in held.setdefault(pull.number, []):
                    held[pull.number].append(found)
    return {n: sorted(found, key=lambda f: json.dumps(f, sort_keys=True)) for n, found in held.items()}, settled


def _family(name):
    return name.strip().casefold()


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _texts(value):
    return isinstance(value, (list, tuple)) and all(map(_text, value))


def _sha(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value))


def _run(row):
    """A run that can be judged, or only what shows which checks the broken one belongs to."""
    row = row if isinstance(row, dict) else {}
    events, parents = row.get("events"), row.get("parents", ())
    whole = isinstance(parents, (list, tuple)) and all(map(_sha, parents))
    if (_text(row.get("suite")) and _text(row.get("attempt")) and _sha(row.get("commit")) and _sha(row.get("tree"))
            and isinstance(row.get("env"), dict)
            and _text(row["env"].get("os")) and type(row.get("exit")) is int and type(row.get("clean")) is bool
            and whole and _texts(row.get("selected"))
            and isinstance(events, (list, tuple)) and all(_texts(e) and len(e) == 2 for e in events)):
        return row
    return ({k: row[k] if fits(row.get(k)) else None for k, fits in (("suite", _text), ("commit", _sha), ("tree", _sha))}
            | {"parents": [p for p in parents if _sha(p)] if isinstance(parents, (list, tuple)) else (),
               "torn": not whole, "unreadable": True})


def _number(row):
    """The pull request a decision names, even when the number was written as text."""
    try:
        return int(str(row["pr"]).strip().lstrip("#"))
    except (KeyError, TypeError, ValueError):
        return None


def _well_formed(row):
    findings = row.get("findings", ())
    if row.get("result") == "resolved":
        if not (_text(row.get("id")) and row.get("kind") in ("github", "external")
                and row.get("independent") is False and _sha(row.get("tree")) and _when(row)
                and _texts(row.get("resolves")) and row["resolves"] and not findings and not row.get("removals")):
            return False
    elif "resolves" in row:
        return False
    return (type(row["pr"]) is int and all(_text(row.get(k)) for k in ("family", "head", "base", "source"))
            and row.get("result") in ("pass", "reject", "withdrawn", "resolved") and _texts(row.get("removals", ()))
            and isinstance(findings, (list, tuple))
            and all(isinstance(f, dict) and _text(f.get("severity")) for f in findings))


def _github_reviews(record):
    # Deleted accounts have a null author. They cannot close an earlier objection.
    return (isinstance(record, dict) and "error" not in record and _count(record.get("open_threads"))
            and isinstance(record.get("reviews"), list)
            and all(isinstance(r, dict) and r.get("state") in
                    ("APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED", "PENDING")
                    and "author" in r and (r["author"] is None or _text(r["author"]))
                    and "commit" in r and (r["commit"] is None or _sha(r["commit"])) for r in record["reviews"]))


def _resolved_rejections(pull, note, mine, writers):
    """An explicit writer confirmation applies only to the named earlier objections."""
    if (note["family"] not in writers or pull.conflicts
            or (note["base"], note["head"], note["tree"]) != (pull.base, pull.head, pull.tree)
            or any(r != note for r in mine if r.get("id") == note["id"])):
        return set()
    matches = set()
    for ref in note["resolves"]:
        rows = [r for r in mine if r.get("id") == ref]
        if not rows or any(r != rows[0] for r in rows):
            return set()
        old = rows[0]
        if (old["result"] != "reject" or old.get("verified") is not True
                or old["family"] != note["family"] or old.get("kind") != note["kind"]
                or not _when(old) or _when(old) >= _when(note)):
            return set()
        matches.update(map(id, rows))
    return matches


def _review(pull, verdicts, writers):
    """Separate independent decisions from help by contributors, and keep old objections open."""
    names = writers.get("families") if isinstance(writers, dict) else None
    known = bool(names) and _texts(names) and writers.get("complete") is True
    families = {_family(name) for name in names if _text(name)} if isinstance(names, (list, tuple)) else set()
    # Nobody knows what a broken record said, so it holds this pull request and no other.
    # Without a readable number it may concern any of them.
    broken = [row if isinstance(row, dict) else {} for row in verdicts if _number(row) is None]
    mine = [row for row in verdicts if _number(row) == pull.number]
    broken += [row for row in mine if not _well_formed(row)]
    # A suite marks a run, whose order is read in another way.
    mine = [{k: v for k, v in row.items() if k != "suite"} | {"family": _family(row["family"])}
            for row in mine if _well_formed(row)]
    # An unverified report cannot replace a verified one. Its objections still count below.
    latest = {family: _last([r for r in mine if r["family"] == family and r.get("verified") is True
                              and r["result"] != "resolved"])
              for family in {r["family"] for r in mine}}
    said = lambda row: json.dumps({k: v for k, v in row.items() if k not in ("source", "at")}, sort_keys=True)
    rows = [{k: row.get(k) for k in ("family", "head", "result", "source")} | {"state": "unreadable"} for row in broken]
    valid, approved, cleared, resolved = [], set(), {}, set()
    for row in mine:
        out = {k: row.get(k) for k in ("family", "head", "result", "source")}
        if row.get("verified") is not True:
            state = "unverified_source"
        elif row["result"] == "resolved":
            matches = _resolved_rejections(pull, row, mine, families if known else set())
            resolved.update(matches)
            state = "resolved" if matches else "unverified_resolution"
        elif not any(row is r for r in latest[row["family"]]):
            state = "superseded"
        elif len({said(r) for r in latest[row["family"]]}) > 1:
            state = "order_unknown"  # Different decisions, and nothing shows which one was made last.
        elif row["result"] == "withdrawn":
            state = "withdrawn"
        elif not pull.repo.known(row["head"]) or not pull.repo.known(row["base"]):
            state = "version_unknown"
        elif pull.repo.commit(row["head"]) != pull.head:
            state = "old_version"
        elif "tree" in row and (pull.conflicts or row["base"] != pull.base or row["tree"] != pull.tree):
            state = "stale"
        else:
            tests, paths = pull.moved(row["base"])
            # The document check depends on every document. It is rerun mechanically, not by a reviewer.
            state = "stale" if tests & set(pull.needed) - {DOCS} or paths & set(pull.paths) else "valid"
        if state == "valid" and row["result"] == "pass":
            # This closes the family's own findings, even for a contributor. A pass without a time closes none.
            cleared[row["family"]] = max(filter(None, (cleared.get(row["family"]), _when(row))), default=None)
        if state == "valid":
            state = "assist" if row["family"] in families else state if known else "independence_unknown"
        if state == "valid" and row["result"] == "pass":
            valid.append(row)
            approved |= set(row.get("removals", ()))
        rows.append(out | {"state": state})
    # A new version alone never closes a finding.
    left = [row for row in mine if id(row) not in resolved and not (
        cleared.get(row["family"]) and _when(row) and _when(row) < cleared[row["family"]])]
    findings = [{"severity": "High", "text": "判定の記録を読めない"} for _ in broken]
    for r in left:
        rejected = r["result"] == "reject"
        # A rejection stands as a whole. Its own "resolved" marks are for the objecting side's next pass.
        serious = [{"family": r["family"], "head": r["head"], **f} for f in r.get("findings", ())
                   if f["severity"].strip().casefold() != "low" and (rejected or f.get("state") != "resolved")]
        if rejected and not serious:
            serious = [{"family": r["family"], "head": r["head"], "severity": "High",
                        "text": "否決が残っているが、理由となる指摘の記録がない"}]
        findings += serious
    github = pull.row.get("reviews")
    if not _github_reviews(github):
        findings.append({"severity": "High", "text": GITHUB_REVIEWS_UNAVAILABLE})
    else:
        # As above: only a later approval of the current version closes a request. GitHub marks a dismissed one itself.
        # The original commit can be unknown, but the author must be identifiable.
        closed = lambda request: request["author"] and _when(request) and any(
            r["author"] == request["author"] and r["state"] == "APPROVED" and r["commit"] == pull.head
            and _when(r) and _when(request) < _when(r) for r in github["reviews"])
        findings += [{"severity": "High", "text": "GitHubの変更要求が残る", "head": r["commit"]}
                     for r in github["reviews"] if r["state"] == "CHANGES_REQUESTED" and not closed(r)]
        if github["open_threads"]:
            findings.append({"severity": "Medium", "text": f"GitHubの未解決の会話 {github['open_threads']}件"})
    # Any unresolved finding outweighs a pass by somebody else.
    state = ("rejected" if findings else "pass" if valid else "writers_unknown" if not known else "missing")
    return {"state": state, "writers": sorted(families), "writers_complete": known,
            "records": rows, "unresolved": findings}, approved


def _claims(pull):
    """What the description says. Never counted as evidence."""
    body = pull.row.get("body") or ""
    versions = []
    for short in dict.fromkeys(re.findall(r"(?<![0-9a-f/])[0-9a-f]{7,40}(?![0-9a-f])", body)):
        try:
            sha = pull.repo.commit(short)
        except ValueError:
            continue
        if pull.repo.contains(pull.head, sha) and not pull.repo.contains(pull.base, sha):
            versions.append(sha)
    return {"versions": versions, "current": pull.head in versions,
            "results": re.findall(r"\d+件(?:が|とも)?成功", body)}


def _check(pull, suite, runs, environments, approved):
    """The CI and local results for one suite, and what they settle together."""
    hosted = _ci(pull, suite, environments)
    local = _local(pull, suite, runs, environments, approved, (hosted.get("env") or {}).get("os"), hosted.get("whole"))
    states = {hosted["state"], local["state"]}
    # A failure in either place is not hidden by a pass in the other.
    # A local run cannot stand in for a hosted check that covers this file.
    enough = states if hosted["state"] in OUTSIDE else {hosted["state"]}
    state = "failed" if "failed" in states else "passed" if "passed" in enough else "missing"
    # Known gaps are not hidden by a hosted pass either. A skip on another system is no gap there.
    same = (hosted.get("env") or {}).get("os") == (local.get("env") or {}).get("os")
    removed = _removed(pull, suite, approved)
    if local["state"] == "passed":
        removed = []  # Every ID on either side was seen to run, or its removal was accepted.
    if state == "passed" and (removed or local["state"] == "incomplete" or local["state"] == "skipped" and same):
        state = "missing"
    return {"state": state, "ci": hosted, "local": local, **({"removed": removed} if removed else {})}


def _skip_advice(pull, gaps, environments, runs, approved, writer):
    """Group only the remaining work. The verdict still uses all systems together."""
    groups = {}

    def add(who, action, resume, target):
        groups.setdefault((who, action, resume), []).append(target)

    for gap in gaps:
        hosted = gap["ci"]
        # A skipped Linux job is reported as wrong_environment for a different required OS.
        if not (hosted["state"] == "skipped" or
                (hosted["state"] == "wrong_environment" and not hosted["whole"])):
            continue
        suite = gap["suite"]
        required = environments.get(suite) or ()
        if not required:
            add("進行役", "CIでskipを解消するか、必要なOSを確認",
                "skipなしのCI成功、または必要なOSがLinux以外だけならenvironmentsで指定し、指定したOSで全IDが成功", suite)
            continue
        if "Linux" in required:
            add("進行役", "Linux CIでskipを解消", "skipなしのCI成功", suite)
        missing = []
        for system in sorted({s for s in required if _text(s) and s != "Linux"}):
            # A failure elsewhere may hide an existing pass in the combined result.
            own = [r for r in runs if r["suite"] == suite and r.get("env", {}).get("os") == system]
            if _local(pull, suite, own, [system], approved)["state"] != "passed":
                missing.append(system)
        if missing:
            add(writer, "不足するOSで実行", "指定したOSで全IDが成功", f"{suite}（{'・'.join(missing)}）")

    for (who, action, resume), targets in groups.items():
        names = "、".join(targets[:3])
        if len(targets) > 3:
            names += f" ほか（全{len(targets)}件）"
        yield who, f"{action}　{names}", resume


def inspect(repo, snapshot):
    """Judge fixed inputs. The same snapshot and Git objects return the same report."""
    base = repo.commit(snapshot["base"])
    pulls = [Pull(repo, row, base) for row in snapshot["pulls"]]
    if len({p.number for p in pulls}) != len(pulls):
        raise ValueError("duplicate pull request")
    by_number = {p.number: p for p in pulls}
    for pull in pulls:
        pull.heads = [p.head for p in pulls]
        pull.listed = {t for p in pulls for t in (repo.tree(p.head), *(() if p.conflicts else (p.tree,)))}
    stack = dependencies(pulls)
    runs, verdicts = [_run(row) for row in snapshot.get("runs", [])], snapshot.get("verdicts", [])
    if not isinstance(verdicts, (list, tuple)):
        verdicts = [None]  # No reliable PR number for a broken list.
    environments = snapshot.get("environments", {})
    clashes = {p.number: [] for p in pulls}
    shared = {p.number: [] for p in pulls}
    active = [p for p in pulls if p.row.get("state", "OPEN") == "OPEN"]
    for i, one in enumerate(active):
        for two in active[i + 1:]:
            linked = {one.number, two.number} & {d["pr"] for n in (one.number, two.number) for d in stack[n]}
            conflicts = repo.merge(one.head, two.head)[1]
            common = sorted(set(one.own) & set(two.own))
            for me, other in ((one, two), (two, one)):
                if conflicts:
                    clashes[me.number].append({"with": other.number, "files": conflicts})
                if common and not linked:
                    shared[me.number].append({"with": other.number, "paths": common})

    order = snapshot.get("order") or []
    if set(order) - by_number.keys() or len(set(order)) != len(order):
        raise ValueError("order names an unknown or repeated pull request")
    waiting = [p.number for p in active if p.number not in order]
    order = [n for n in order if by_number[n] in active]
    while waiting:  # Leads first, then by number.
        ready = [n for n in waiting if not {d["pr"] for d in stack[n]} & set(waiting)] or waiting
        order.append(min(ready))
        waiting.remove(min(ready))
    plan, stages, top, after = [], [], base, base
    for number in order:
        pull = by_number[number]
        if pull.base != base:
            raise ValueError("an open pull request must use the snapshot's base")
        tree, conflicts = repo.merge(top, pull.head)
        plan.append({"pr": number, "after": after,
                     **({"conflicts": [c["path"] for c in conflicts]} if conflicts else {"tree": tree})})
        if conflicts:
            continue  # Only this one waits. The rest are planned without it.
        top, after = repo.join(tree, top, pull.head), tree
        stages.append((pull, tree))
    planned = {step["pr"]: step for step in plan}
    together, settled = _together(repo, base, stages, runs)

    report = []
    for pull in pulls:
        number, merged = pull.number, pull.row.get("state") == "MERGED"
        writers = snapshot.get("writers")
        writers = writers.get(str(number)) if isinstance(writers, dict) else None
        review, approved = _review(pull, verdicts, writers)
        mine = [r for r in runs if id(r) not in settled.get(number, ())]
        checks, invalid = [], []
        for suite, why in sorted(pull.needed.items()):
            wanted = environments.get(suite, []) if isinstance(environments, dict) else None
            if not isinstance(wanted, list) or not _texts(wanted):
                invalid.append(suite)
                wanted = []
            # Every required system needs its own result. The worst one is shown.
            results = [_check(pull, suite, mine, one, approved) for one in ([[w] for w in wanted] or [()])]
            result = min(results, key=lambda r: ("failed", "missing", "passed").index(r["state"]))
            if suite in invalid and result["state"] == "passed":
                result["state"] = "missing"
            declared, whole = pull.ids(suite, {"tree": repo.tree(pull.head) if pull.conflicts else pull.tree})
            checks.append({"suite": suite, "because": why,
                           "declared": len(declared) if whole and suite != DOCS else None, **result})
        gaps = [c for c in checks if c["state"] != "passed"]
        stale = [d for d in stack[number] if d["state"] == "stale"]
        writer = "・".join(review["writers"]) or "実装担当（未確認）"
        free = sorted({_family(f) for f in snapshot.get("families", ())} - set(review["writers"])) if review["writers_complete"] else []
        next_steps = []

        def ask(who, action, resume, kind):
            next_steps.append({"who": who, "do": action, "resume": resume, "kind": kind})

        parent = pull.row.get("parent")
        if not valid_parent(number, parent):
            ask("統合担当", "親PR番号を確認", "別のPRを指す正の整数を指定。親がなければ parent を省略するか null にする", "branch")
        elif parent is not None and not merged:
            waits = parent in by_number and by_number[parent] in active
            ask("統合担当", f"#{parent} の合流後に合流先を切り替える" if waits else f"#{parent} は合流済み。合流先を切り替える",
                f"合流先が {snapshot.get('ref', '統合先')}", "branch")
        if stale:
            ask(writer, "先行PRの現行版を取り込む " + "、".join(f"#{d['pr']}" for d in stale), "先行PRの現在の先端を含む", "order")
        if pull.conflicts and not merged:
            ask("統合担当", "基準との競合を解消 " + "、".join(c["path"] for c in pull.conflicts), "競合なしの新しい版", "conflict")
        elif planned.get(number, {}).get("conflicts"):
            ask("統合担当", "先に入るPRとの競合を解消 " + "、".join(planned[number]["conflicts"]),
                "統合順で競合しない新しい版、または順番の変更", "conflict")
        if mixed := together.get(number, []):
            ask(writer, "ほかのPRと合わせると失敗か結果の欠落がある試験を解消 "
                + "、".join(dict.fromkeys(m["suite"] or "試験名を読めない記録" for m in mixed)),
                "同じ内容、または現在の統合順の内容で、同じOSの全IDが成功。読めない記録は、発行元で直すか除く", "together")
        unread = sum(r["state"] == "unreadable" for r in review["records"])
        if unread:
            ask("進行役", f"読めない判定の記録 {unread}件を発行元で確認", "対応するPRと必要な項目のそろった記録", "unreadable_record")
        github_missing = sum(
            isinstance(f, dict) and f.get("text") == GITHUB_REVIEWS_UNAVAILABLE for f in review["unresolved"]
        )
        if github_missing:
            ask("進行役", "GitHubのレビューを再取得", "取得できたGitHubのレビュー一覧と未解決会話数", "github_reviews")
        if open_findings := len(review["unresolved"]) - unread - github_missing:
            ask(writer, f"未解決の指摘 {open_findings}件を修正または反証", "指摘した側が現行版を再判定。修正に参加した側は指摘の解消だけを確認", "reject")
        if any(c["state"] == "failed" for c in gaps):
            ask(writer, "失敗した試験を修正", "現行版で全IDが成功", "checks")
        if any(c["state"] == "missing" for c in gaps):
            ask(writer, f"不足する試験 {sum(c['state'] == 'missing' for c in gaps)}ファイルを現行版で実行",
                "対象版・環境・試験IDのそろった記録", "checks")
        if (any(c["local"].get("order") == "unknown" for c in gaps)
                or any(r["state"] == "order_unknown" for r in review["records"])):
            ask("進行役", "食い違う記録の順番を発行元で確認", "試行・判定ごとの発行日時（時差付きの at）", "record")
        if removed := [i for c in gaps for i in c.get("removed", ())]:
            ask(writer, "消えた試験を戻すか、独立の担当が削除を確認 " + "、".join(removed),
                "試験の復帰、または現行版の判定の removals に記載", "checks")
        if invalid:
            ask("進行役", "environments を修正 " + "、".join(invalid), "試験ごとに必要なOS名を文字列のリストで指定", "record")
        for step in _skip_advice(pull, [c for c in gaps if c["suite"] not in invalid], environments,
                                 mine, approved, writer):
            ask(*step, "checks")
        if not review["writers_complete"]:
            ask("進行役", "関与した系列を確定", "作成・共同・子作業・統合の一覧", "review")
        elif review["state"] != "pass":
            ask("・".join(free) or "未関与の系列なし", "現行版を独立に判定", "対象SHA付きの合格と未解決0件", "review")
        if pull.row.get("draft") and not merged and not next_steps:
            ask(writer, "Draftを解除", "作成側が査読・合流へ進めると確認", "draft")
        ready = not next_steps
        report.append({
            "pr": number, "state": pull.row.get("state", "OPEN"), "draft": pull.row.get("draft"),
            "issues": pull.row.get("issues", []), "head": pull.head, "base": pull.base, "fork": pull.fork,
            "paths": pull.paths, "own": {"from": pull.lead or pull.fork, "paths": pull.own},
            "depends": stack[number], "tree": None if pull.conflicts else pull.tree,
            "conflicts": {"base": pull.conflicts, "open": clashes[number], "shared": shared[number]},
            "planned": planned.get(number),
            "checks": checks, "together": mixed, "claims": _claims(pull), "review": review, "ready": ready,
            "stop": [] if ready else ["合格扱い・後続の採用判断" if merged else f"#{number} の合流"],
            "continue": ["修正", "試験", "査読の準備", *(f"#{p.number}" for p in active if p is not pull)],
            "next": next_steps or [{"who": "統合担当", "do": "実行直前に版・判定・権限を再照会",
                                    "resume": "照会結果がこの報告と一致", "kind": "ready"}],
        })
    digest = hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {"snapshot_sha256": digest, "taken_at": snapshot.get("taken_at"), "base": base,
            "order": plan, "outside": snapshot.get("outside", []), "pulls": report}


QUERY = """query($owner:String!,$name:String!,$ref:String!){repository(owner:$owner,name:$name){
 ref(qualifiedName:$ref){target{oid}}
 open:pullRequests(states:OPEN,first:100){pageInfo{hasNextPage}nodes{...pull}}
 merged:pullRequests(states:MERGED,first:100,orderBy:{field:UPDATED_AT,direction:DESC}){
  nodes{number headRefName isCrossRepository baseRefName}}
 %s}}
fragment pull on PullRequest{number state isDraft headRefOid headRefName isCrossRepository baseRefName body mergeCommit{oid}
 reviews(first:100){pageInfo{hasNextPage}nodes{state submittedAt author{login}commit{oid}}}
 reviewThreads(first:100){pageInfo{hasNextPage}nodes{isResolved}}}"""


def gh(*args):
    done = subprocess.run(["gh", *args], cwd=ROOT, capture_output=True)
    if done.returncode:
        raise ValueError(done.stderr.decode("utf-8", "replace").strip()[:200])
    return done.stdout.decode("utf-8", "replace")


def _pulls(owner, name, ref, extra):
    more = " ".join(f"p{n}:pullRequest(number:{n}){{...pull}}" for n in extra)
    data = json.loads(gh("api", "graphql", "-f", "query=" + QUERY % more, "-f", "owner=" + owner,
                         "-f", "name=" + name, "-f", "ref=" + ref))["data"]["repository"]
    if data["open"]["pageInfo"]["hasNextPage"]:
        raise ValueError("more than 100 open pull requests")
    left = sorted(data["open"]["nodes"], key=lambda row: row["number"])
    if len({row["number"] for row in left}) != len(left):
        raise ValueError("the same pull request was listed twice")
    rows, branches = {}, {ref: None}
    in_use = {row["headRefName"] for row in left if not row["isCrossRepository"]}
    # A merged PR's branch still marks the children that were not given a new base.
    ended = [row for row in data["merged"]["nodes"] if row["headRefName"] not in in_use]
    # A PR into the branch of another PR belongs to the same integration, at any depth.
    while found := ([row for row in left if row["baseRefName"] in branches]
                    or [row for row in ended if row["baseRefName"] in branches]):
        for row in found:
            if row in left:
                rows[row["number"]] = row | {"parent": branches[row["baseRefName"]]}
                left.remove(row)
            else:
                ended.remove(row)
        for row in found:
            if not row["isCrossRepository"]:  # A fork's branch can have the same name.
                branches.setdefault(row["headRefName"], row["number"])
    for number in extra:
        if number not in rows:
            rows[number] = data[f"p{number}"] | {"parent": None}
            if rows[number]["baseRefName"] != ref:
                raise ValueError("a requested pull request has another base")
    outside = [{"pr": row["number"], "target": row["baseRefName"]} for row in left if row["number"] not in rows]
    return data["ref"]["target"]["oid"], rows, outside


def read_log(text):
    """Counts and the merged pair, taken from the job's own output."""
    steps, group = {}, None
    base = None
    for raw in text.splitlines():
        line = re.sub(r"\x1b\[[0-9;]*m", "", raw.partition(" ")[2])
        if found := re.search(r"HEAD is now at \w+ Merge ([0-9a-f]{40}) into ([0-9a-f]{40})", line):
            base = found[2]
        if line.startswith("##[group]Run "):
            group = STEPS.get(line.removeprefix("##[group]Run ").strip())
        elif group:
            row = steps.setdefault(group, {})
            if found := re.match(r"Ran (\d+) tests? in|. (tests|skipped|todo|cancelled) (\d+)$", line):
                if found[1]:
                    row["tests"] = int(found[1])
                elif found[2] == "tests":
                    row["tests"] = int(found[3])
                else:
                    row["skipped"] = row.get("skipped", 0) + int(found[3])
            elif re.match(r"(?:OK|FAILED) \(", line):
                # An expected failure did not confirm anything, as in the local records.
                row["skipped"] = sum(int(n) for n in re.findall(r"(?:skipped|expected failures)=(\d+)", line))
    return base, steps


def _checks(repository, head):
    rows = []
    try:
        listed = json.loads(gh("api", f"repos/{repository}/actions/runs?head_sha={head}&event=pull_request&per_page=100"))
        if listed["total_count"] != len(listed["workflow_runs"]):
            raise ValueError("the list of runs is not complete")
        for run in listed["workflow_runs"]:
            if run["path"] != WORKFLOW:
                continue
            row = {"run": run["id"], "attempt": run["run_attempt"], "head": run["head_sha"]}
            rows.append(row)
            try:
                place = f"repos/{repository}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs?per_page=100"
                job, = json.loads(gh("api", place))["jobs"]  # The workflow has one job. More needs a new comparison.
                if (job["run_id"], job["run_attempt"], job["head_sha"]) != (run["id"], run["run_attempt"], run["head_sha"]):
                    raise ValueError("the job belongs to another attempt")
                row["env"] = {"os": "Linux", "runner": ",".join(job["labels"])}
                row["merged_into"], steps = read_log(gh("api", f"repos/{repository}/actions/jobs/{job['id']}/logs"))
                names = {"Check requirements, cases and operations without regeneration": "design",
                         "Test migration tooling and design projections": "tools",
                         "Check isolated UNHARNESS components": "unharness"}
                row["steps"] = {names[s["name"]]: {"conclusion": s["conclusion"], **steps.get(names[s["name"]], {})}
                                for s in job["steps"] if s["name"] in names}
            except (ValueError, KeyError) as error:
                row["error"] = str(error) or "job"
    except (ValueError, KeyError) as error:
        return {"error": str(error)}
    return rows


def collect(ref, extra=()):
    """Read again if the base or any PR moved while the checks were being fetched."""
    owner, name = gh("repo", "view", "--json", "owner,name", "--jq", '.owner.login+"/"+.name').strip().split("/")
    for _ in range(3):
        base, rows, _ = _pulls(owner, name, ref, extra)
        place = lambda rows: {n: (row["headRefOid"], row["baseRefName"]) for n, row in rows.items()}
        heads = {n: row["headRefOid"] for n, row in rows.items()}
        checks = {n: _checks(f"{owner}/{name}", head) for n, head in heads.items()}
        again, latest, outside = _pulls(owner, name, ref, extra)
        if again == base and place(latest) == place(rows):
            break
    else:
        raise ValueError("pull requests kept moving; try again")
    subprocess.run(["git", "fetch", "-q", "--no-write-fetch-head", "origin", base,
                    *(f"refs/pull/{n}/head" for n in heads)], cwd=ROOT, check=True)
    pulls = []
    for number, row in sorted(latest.items()):
        pages = [row["reviews"], row["reviewThreads"]]
        reviews = {"error": "100件を超える"} if any(p["pageInfo"]["hasNextPage"] for p in pages) else {
            "reviews": [{"author": (r["author"] or {}).get("login"), "state": r["state"], "at": r["submittedAt"],
                         "commit": (r["commit"] or {}).get("oid")} for r in row["reviews"]["nodes"]],
            "open_threads": sum(not t["isResolved"] for t in row["reviewThreads"]["nodes"])}
        body = row["body"] or ""
        refs = re.search(r"Refs ((?:#\d+[,、 ]*)+)", body)
        entry = {"number": number, "state": row["state"], "draft": row["isDraft"], "head": heads[number],
                 "issues": [int(n) for n in re.findall(r"\d+", refs[1])] if refs else [],
                 "body": body, "checks": checks[number], "reviews": reviews}
        if row["parent"] is not None:
            entry |= {"parent": row["parent"], "target": row["baseRefName"]}
        if row["state"] == "MERGED":
            # Judge the merge as it was: the integration branch just before it.
            entry["base"] = json.loads(gh("api", f"repos/{owner}/{name}/commits/{row['mergeCommit']['oid']}"))["parents"][0]["sha"]
        pulls.append(entry)
    return {"taken_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "ref": ref, "base": base,
            "pulls": pulls, "outside": outside}


def add_evidence(inputs, evidence):
    for key, value in evidence.items():
        if key in ("runs", "verdicts"):
            inputs[key] = inputs.get(key, []) + value
        elif key == "writers" and isinstance(value, dict) and isinstance(inputs.get(key), dict):
            # Records that disagree about one pull request leave its authors unknown, and only its own.
            old = inputs[key]
            # Compared as JSON text: true == 1 == 1.0 would let the order of the files decide the result.
            said = lambda record: json.dumps(record, sort_keys=True)
            inputs[key] = old | {n: row if said(old.get(n, row)) == said(row) else {"families": [], "complete": False}
                                 for n, row in value.items()}
        elif key in ("writers", "families", "environments", "order") and key not in inputs:
            inputs[key] = value
        else:
            raise ValueError(f"unexpected or repeated evidence: {key}")


def lines(report):
    for step in report["order"]:
        yield f"統合順 #{step['pr']}: " + ("競合 " + "、".join(step["conflicts"]) if "conflicts" in step else "競合なし")
    for row in report["outside"]:
        yield f"照合の対象外 #{row['pr']}: 合流先 {row['target']}"
    for row in report["pulls"]:
        states = Counter(c["state"] for c in row["checks"])
        yield (f"\n#{row['pr']} {row['head'][:7]} {row['state']}: "
               + ("条件成立。実行直前に再照会" if row["ready"] else "保留 " + "、".join(row["stop"])))
        yield f"  試験ファイル {len(row['checks'])}（確認済み{states['passed']}・失敗{states['failed']}・不足{states['missing']}）"
        for (hosted, local), count in Counter((c["ci"]["state"], c["local"]["state"]) for c in row["checks"]
                                              if c["state"] != "passed").items():
            yield f"    {count}ファイル: CI={hosted} / 手元={local}"
        for unread in (c["suite"] for c in row["checks"] if c["declared"] is None and c["suite"] != DOCS):
            yield f"    試験IDの宣言を読めない {unread}（実行側の一覧だけで確認。登録漏れは査読で確認）"
        review = row["review"]
        yield f"  独立判定 {review['state']}　未解決 {len(review['unresolved'])}件"
        if row["claims"]["versions"] and not row["claims"]["current"]:
            yield "  PR本文の結果は旧版"
        for clash in row["conflicts"]["open"]:
            yield f"  競合 #{clash['with']}: " + "、".join(f["path"] for f in clash["files"])
        for step in row["next"]:
            yield f"  次 {step['who']}: {step['do']} → 再開条件 {step['resume']}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", default="main", help="Integration branch")
    parser.add_argument("--pr", type=int, action="append", default=[], help="Also inspect this merged PR")
    parser.add_argument("--snapshot", type=Path, help="Judge a saved snapshot instead of GitHub")
    parser.add_argument("--evidence", type=Path, action="append", default=[],
                        help="JSON with runs, verdicts, writers, families, environments or order")
    parser.add_argument("--save", type=Path, help="Keep the snapshot and report in this new directory")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        inputs = json.loads(args.snapshot.read_text("utf8")) if args.snapshot else collect(args.ref, args.pr)
        for path in args.evidence:
            add_evidence(inputs, json.loads(path.read_text("utf8")))
        with Repo() as repository:
            result = inspect(repository, inputs)
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as problem:
        parser.exit(2, f"判定保留: {type(problem).__name__}: {problem}\n")
    if args.save:
        args.save.mkdir(parents=True)
        for title, data in (("snapshot", inputs), ("report", result)):
            (args.save / f"{title}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf8")
    sys.stdout.reconfigure(encoding="utf8")
    print(json.dumps(result, ensure_ascii=False, indent=1) if args.json else "\n".join(lines(result)))
