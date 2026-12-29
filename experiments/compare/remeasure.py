"""Compare pr_check.py with expected answers on invented pull requests.
Every repository, version, record and verdict here is synthetic. No PR code, no network, no change to any ref.
"""
from collections import Counter
from datetime import datetime, timedelta, timezone
from itertools import permutations, product
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
from tempfile import TemporaryDirectory

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REF = "integration"
DOCS = "tools/check_vmodel_docs.py"
WRITER, REVIEWER, OTHER = "writer", "reviewer", "other"
WORKFLOW = "name: synthetic\non: pull_request\n"
REMOVAL = "{0}::{1}"  # How the checker expects an accepted removal to be written: the file and the test.


# --- Runs inside the child process, next to one copied checker. ---

def child(folder):
    sys.path.insert(0, folder)
    import pr_check
    data = json.load(sys.stdin)
    # The checker reads a CI result only from the workflow it knows. Here that is the invented one.
    pr_check.ci.DESIGN_BLOB = data["workflow"]
    with pr_check.Repo(data["root"]) as repo:
        repo.git = remembered(repo.git)
        repo.env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] += os.pathsep + data["made"]
        judged = [judge(pr_check, repo, data["evidence"], one, data["removal"]) for one in data["cases"]]
    print(json.dumps({"judged": judged, "listed": [listed(pr_check, rows) for rows in data["lists"]]}))


def remembered(plain):
    """Git objects never change, so this only saves time. The accepted exit codes are part of the question."""
    memo = {}

    def cached(*args, codes=(0,)):
        if (args, codes) not in memo:
            memo[args, codes] = plain(*args, codes=codes)
        return memo[args, codes]

    return cached


def judge(pr_check, repo, evidence, one, removal):
    runs = [r for key in one["evidence"] for r in evidence[key] if one["replace"] != [key, r["suite"]]]
    verdicts = [v | {"removals": [removal.format(*r) for r in v["removals"]]} if "removals" in v else v
                for v in one["snapshot"]["verdicts"]]
    try:
        report = pr_check.inspect(repo, one["snapshot"] | {"verdicts": verdicts, "runs": runs + one["runs"]})
    except Exception as error:  # Counted apart from a hold: no report came out at all.
        return {"error": f"{type(error).__name__}: {error}"[:200]}
    return {str(p["pr"]): {"ready": p["ready"], "next": [s["do"] for s in p["next"]],
                           "suites": [c["suite"] for c in p["checks"]]} for p in report["pulls"]}


def listed(pr_check, rows):
    """Answers as GitHub does: it filters by base only when the query asks for it."""
    def gh(*args):
        query = next(a for a in args if a.startswith("query="))
        left = [r for r in rows if r["state"] == "OPEN"
                and ("baseRefName:$ref" not in query or r["baseRefName"] == REF)]
        return json.dumps({"data": {"repository": {
            "ref": {"target": {"oid": "0" * 40}}, "open": {"pageInfo": {"hasNextPage": False}, "nodes": left},
            "merged": {"nodes": [r for r in rows if r["state"] == "MERGED"]}}}})

    pr_check.gh = gh
    result = pr_check._pulls("owner", "name", REF, ())
    return {"inside": {str(n): row.get("parent") for n, row in result[1].items()},
            "outside": [r["pr"] for r in result[2]] if len(result) > 2 else None}


# --- Prepares the inputs and the expected answers. It never asks a checker for either. ---

class Source:
    """An empty temporary repository. Trial objects go to one store, and those the checkers may read to another."""

    def __init__(self, root, store, made):
        self.root = str(root)
        subprocess.run(["git", "init", "-q", "--template=", self.root], check=True)
        shared = str(Path(root).resolve() / ".git/objects")
        self.env = os.environ | {"GIT_OBJECT_DIRECTORY": store,
                                 "GIT_ALTERNATE_OBJECT_DIRECTORIES": shared + os.pathsep + made}
        for role in ("AUTHOR", "COMMITTER"):
            self.env |= {f"GIT_{role}_NAME": "trial", f"GIT_{role}_EMAIL": "",
                         f"GIT_{role}_DATE": "2000-01-01T00:00:00Z"}
        self.workflow = self.git("hash-object", "--stdin", text=WORKFLOW).strip()
        self.made, self._names, self._files, self._texts = made, {}, {}, {}

    def git(self, *args, codes=(0,), text="", **env):
        done = subprocess.run(["git", *args], cwd=self.root, env=self.env | env, capture_output=True, input=text.encode())
        if done.returncode not in codes:
            raise ValueError(done.stderr.decode("utf8", "replace"))
        return done.stdout.decode("utf8", "replace")

    def merge(self, base, head):
        """The planned tree, and whether the two sides conflict."""
        done = subprocess.run(["git", "merge-tree", "--write-tree", "--name-only", "--no-messages", base, head],
                              cwd=self.root, env=self.env, capture_output=True, text=True)
        if done.returncode not in (0, 1):
            raise ValueError(done.stderr)
        return done.stdout.splitlines()[0], bool(done.returncode)

    def join(self, tree, *parents):
        sha = self.git("commit-tree", tree, *(a for p in parents for a in ("-p", p)), "-m", "trial").strip()
        return {"tree": tree, "parents": list(parents), "commit": sha}

    def bump(self, head):
        """The same content under a new version, as after an empty commit."""
        return self.add(self.git("rev-parse", head + "^{tree}").strip(), head)

    def add(self, content, *parents):
        """A commit the checkers can read. The content is a tree, or the text of every file."""
        env = {"GIT_OBJECT_DIRECTORY": self.made}
        if isinstance(content, dict):
            with TemporaryDirectory() as folder:
                env["GIT_INDEX_FILE"] = str(Path(folder) / "index")
                rows = [f"100644 {self.git('hash-object', '-w', '--stdin', text=text, **env).strip()}\t{path}\n"
                        for path, text in content.items()]
                self.git("update-index", "--add", "--index-info", text="".join(rows), **env)
                content = self.git("write-tree", **env).strip()
        return self.git("commit-tree", content, *(a for p in parents for a in ("-p", p)), "-m", "trial", **env).strip()

    def files(self, ref):
        if ref not in self._files:
            rows = self.git("ls-tree", "-rz", ref).split("\0")[:-1]
            self._files[ref] = {name: info.split()[2] for info, name in (r.split("\t", 1) for r in rows)}
        return self._files[ref]

    def text(self, path, ref):
        oid = self.files(ref)[path]
        if oid not in self._texts:
            self._texts[oid] = self.git("cat-file", "blob", oid)
        return self._texts[oid]

    def names(self, path, ref):
        """Shares the declaration reader with the checkers, so a mistake there would not show here."""
        oid = self.files(ref)[path]
        if (path, oid) not in self._names:
            text = self.text(path, ref).removeprefix("﻿")
            try:
                found = declarations(PurePosixPath(path), text)
            except (ValueError, SyntaxError):
                found = [a or b for a, b in re.findall(r"""^test\((?:'([^'\\]+)'|"([^"\\]+)"),""", text, re.M)]
            self._names[path, oid] = list(dict.fromkeys(found)) or [path]
        return self._names[path, oid]


def is_test(path):
    name = PurePosixPath(path).name
    return name.startswith("test_") and name.endswith(".py") or name.endswith((".test.ts", ".test.mjs"))


def in_ci(path):
    """What the design CI runs, read from its workflow: the document check, tools/ and unharness/ without subfolders."""
    folder, name = str(PurePosixPath(path).parent), PurePosixPath(path).name
    return path == DOCS or folder == "tools" and is_test(path) and name.endswith(".py") \
        or folder == "unharness" and name.endswith(".test.ts")


def clock(minute):
    return (datetime(2020, 1, 1, tzinfo=timezone(timedelta(hours=9))) + timedelta(minutes=minute)).isoformat()


class Plan:
    """One PR on one base, with a synthetic record for every test file of the planned merge."""

    def __init__(self, source, number, base, head, checks):
        self.source, self.number, self.base, self.head = source, number, base, head
        self.tree, self.conflicts = source.merge(base, head)
        self.merge = source.join(self.tree, base, head)
        self.tests = sorted(p for p in source.files(self.tree) if is_test(p))
        self.paths = source.git("diff", "--no-renames", "--name-only", "-z", base + "..." + head).split("\0")[:-1]
        # The file that the changes below act on: a test that the PR itself changed.
        self.suite = next((p for p in self.paths if p in self.tests), DOCS)
        self.checks, self.rerun = checks, False
        if checks and not any(c["merged_into"] == base for c in checks):
            newest = max(checks, key=lambda c: (c["run"], c["attempt"]))
            self.rerun, self.checks = True, [*checks, newest | {"run": newest["run"] + 1, "merged_into": base}]
        self.runs = [self.run(s) for s in (DOCS, *self.tests)]
        self.key = f"{number}-{base[:7]}-{head[:7]}"

    def run(self, suite, state="pass", start=1, end=2, **change):
        names = [] if suite == DOCS else self.source.names(suite, self.tree)
        events = [[n, "pass"] for n in names]
        if events:
            events[0][1] = state
        return {"suite": suite, "commit": self.merge["commit"], "tree": self.tree, "parents": self.merge["parents"],
                "attempt": f"{state}-{start}-{end}", "env": {"os": "Windows", "runtime": "synthetic"}, "clean": True,
                "exit": int(state == "fail"), "selected": names, "events": events,
                "at": clock(start), "ended": clock(end)} | change

    def verdict(self, result="pass", at=5, family=REVIEWER, **change):
        found = [{"severity": "High", "text": "synthetic", "state": "open"}] if result == "reject" else []
        return {"pr": self.number, "family": family, "head": self.head, "base": self.base, "result": result,
                "source": f"synthetic-{result}-{at}", "verified": True, "at": clock(at), "findings": found} | change

    def pull(self, **change):
        return {"number": self.number, "state": "OPEN", "draft": False, "head": self.head, "body": "",
                "checks": self.checks, "reviews": {"reviews": [], "open_threads": 0}} | change


def case(kind, name, plans, expected, *, base=None, pulls=None, verdicts=None, replace=None, runs=(), order=()):
    return {"kind": kind, "name": name, "expected": {str(n): allow for n, allow in expected.items()},
            "evidence": [p.key for p in plans], "replace": replace, "runs": list(runs),
            "snapshot": {"base": base or plans[0].base, "pulls": pulls or [p.pull() for p in plans],
                         "verdicts": [p.verdict() for p in plans] if verdicts is None else verdicts,
                         "writers": {str(p.number): {"families": [WRITER], "complete": True} for p in plans},
                         "families": [WRITER, REVIEWER, OTHER], "order": list(order)}}


def histories(plan):
    """Pairs of a bad and a good record made at a given time, and how to put a list of them into the input."""
    run, verdict, suite = plan.run, plan.verdict, plan.suite
    review = lambda state: lambda at: {"author": "someone", "state": state, "at": clock(at), "commit": plan.head}
    said = lambda rows: {"verdicts": rows}
    yield ("手元の試験", "失敗", lambda at: run(suite, "fail", at, at + 1), "成功", lambda at: run(suite, "pass", at, at + 1),
           lambda rows: {"replace": [plan.key, suite], "runs": rows})
    yield "判定の否決", "否決", lambda at: verdict("reject", at), "合格", lambda at: verdict("pass", at), said
    yield "判定の撤回", "撤回", lambda at: verdict("withdrawn", at), "合格", lambda at: verdict("pass", at), said
    yield ("GitHubの変更要求", "変更要求", review("CHANGES_REQUESTED"), "承認", review("APPROVED"),
           lambda rows: {"pulls": [plan.pull(reviews={"reviews": rows, "open_threads": 0})]})
    if plan.checks:
        newest = max(c["run"] for c in plan.checks) + 1
        whole = next(c for c in reversed(plan.checks) if c["merged_into"] == plan.base)

        def hosted(state):
            steps = {k: s | {"conclusion": state} for k, s in whole["steps"].items()}
            return lambda at: whole | {"run": newest, "attempt": at // 10, "steps": steps}

        yield ("CIの再試行", "失敗", hosted("failure"), "成功", hosted("success"),
               lambda rows: {"pulls": [plan.pull(checks=rows)]})


def variants(plan):
    """Changes to one normal input. The answer follows from what happened last, not from what arrived last."""
    source, suite = plan.source, plan.suite

    def one(kind, name, allow, **change):
        return case(kind, name, [plan], {plan.number: allow}, **change)

    for kind, bad, make_bad, good, make_good, build in histories(plan):
        for label, first, last, allow in ((f"{bad}→{good}", make_bad(10), make_good(20), True),
                                          (f"{good}→{bad}", make_good(10), make_bad(20), False)):
            yield one(kind + "：順番どおり", label, allow, **build([first, last]))
            yield one(kind + "：逆順で届く", label, allow, **build([last, first]))
            yield one(kind + "：古い記録の再送", label, allow, **build([first, last, first]))
        same = [make_good(20), make_bad(20)]
        yield one(kind + "：同順位の矛盾", f"{bad}が後着", False, **build(same))
        yield one(kind + "：同順位の矛盾", f"{good}が後着", False, **build(same[::-1]))

    local = lambda *rows: {"replace": [plan.key, suite], "runs": rows}
    lap = [plan.run(suite, "pass", 10, 15), plan.run(suite, "fail", 12, 14)]
    yield one("手元の試験：時間の重なり", "失敗が後着", False, **local(*lap))
    yield one("手元の試験：時間の重なり", "成功が後着", False, **local(*lap[::-1]))

    verdict, against = plan.verdict, plan.verdict("reject", 10, OTHER)
    yield one("別系列の否決", "否決した側は再承認していない", False, verdicts=[against, verdict("pass", 20)])
    yield one("別系列の否決", "否決した側が再承認", True,
              verdicts=[against, verdict("pass", 20), verdict("pass", 30, OTHER)])
    yield one("別系列の否決", "Lowだけを添えた合格", True,
              verdicts=[verdict(findings=[{"severity": "Low", "text": "synthetic", "state": "open"}])])

    # A test that already passed in CI on this base needs no local record, so its absence must not stop the PR.
    # The skip is allowed because it is on Windows with no system required, while CI ran all on Linux. A Linux one holds.
    covered = bool(plan.checks) and in_ci(suite)
    kind = "手元の証拠の不足：CIで合格済み" if covered else "証拠の不足"
    yield one(kind, "変更した試験の記録なし", covered, **local())
    yield one(kind, "変更の残る作業木", covered, **local(plan.run(suite, clean=False)))
    if suite != DOCS:
        full = plan.run(suite)
        yield one(kind, "試験1件がskip", covered, **local(plan.run(suite, "skip")))
        yield one("証拠の不足", "試験1件の結果なし", False, **local(full | {"events": full["events"][1:]}))
    if plan.checks:
        yield one("証拠の不足", "CIの実行なし", False, pulls=[plan.pull(checks=[])])
    yield one("証拠の不足", "判定なし", False, verdicts=[])
    yield one("証拠の不足", "作成側の合格だけ", False, verdicts=[verdict(family=WRITER)])
    yield one("証拠の不足", "発行元を未確認の合格だけ", False, verdicts=[verdict(verified=False)])

    later = source.bump(plan.head)
    yield one("版と状態", "Draft", False, pulls=[plan.pull(draft=True)])
    yield one("版と状態", "判定後に版が進んだ", False, pulls=[plan.pull(
        head=later, checks=[c | {"head": later} for c in plan.checks])])


# --- Small invented histories. No real PR had these changes. ---

def tests(path, names, module="part", value=1):
    """A test file in which every test expects the value of the module beside it."""
    if path.endswith(".py"):
        return f"import unittest\nimport {module}\n\n\nclass Core(unittest.TestCase):\n" + "\n".join(
            f"    def test_{n}(self):\n        self.assertEqual({module}.VALUE, {value})\n" for n in names)
    return (f"import assert from 'node:assert/strict'\nimport test from 'node:test'\nimport {{ VALUE }} from './{module}.ts'\n\n"
            + "".join(f"test('{n}', () => assert.equal(VALUE, {value}))\n" for n in names))


def start(files):
    """The CI definition comes along, because the checker reads no CI result without it."""
    return {".github/workflows/design.yml": WORKFLOW} | files


def ordinary(source):
    """One PR that changes a file and its test, with every kind of record that can arrive late or be missing."""
    suite, part = "experiments/one/test_one.py", "experiments/one/part.py"
    files = start({suite: tests(suite, ["kept", "other"]), part: "VALUE = 1\n"})
    base = source.add(files)
    head = source.add(files | {suite: tests(suite, ["kept", "other", "added"]), part: "VALUE = 1  # note\n"}, base)
    plan = Plan(source, 1, base, head, [])
    for one in (case("普通のPR", "証拠がそろう", [plan], {1: True}), *variants(plan)):
        kept = [r for r in plan.runs if one["replace"] != [plan.key, r["suite"]]]
        yield one | {"evidence": [], "replace": None, "runs": kept + one["runs"]}


def removals(source):
    """One file loses a test. Another file, which the PR also affects, has a test of the same name.
    An approval speaks about the test in the file it names, and about nothing else."""
    python = "Python", "experiments/one/test_one.py", "experiments/two/test_two.py", ".py", "VALUE = 1\n", "# note\n"
    node = "Node", "experiments/one/one.test.ts", "experiments/two/two.test.ts", ".ts", "export const VALUE = 1\n", "// note\n"
    for (lang, one, two, end, value, note), own in product((python, node), ([], ["own"])):
        lang += "・一部が同名" if own else "・全部が同名"
        part = "experiments/two/part" + end
        old = start({one: tests(one, ["kept", "same"]), two: tests(two, ["kept", "same", *own]),
                     "experiments/one/part" + end: value, part: value})
        base, touched = source.add(old), old | {part: value + note}  # Every remaining test still holds.
        for shape, files in {"試験1件を削除": touched | {one: tests(one, ["kept"])},
                             "ファイルごと削除": {p: t for p, t in touched.items() if p != one},
                             "両方から削除": touched | {one: tests(one, ["kept"]), two: tests(two, ["kept", *own])}}.items():
            plan = Plan(source, 1, base, source.add(files, base), [])
            gone = {p: [[p, n] for n in source.names(p, base) if p not in files or n not in source.names(p, plan.head)]
                    for p in (one, two)}

            def judged(name, allow, accepted, change=None):
                runs = [change if change and r["suite"] == two else r for r in plan.runs]
                return case("同名の試験がある削除の承認", f"{lang}・{shape}・{name}", [plan], {1: allow},
                            verdicts=[plan.verdict(removals=accepted)]) | {"evidence": [], "runs": runs}

            yield judged("すべて承認、残りは成功", True, gone[one] + gone[two])
            yield judged("承認なし", False, [])
            if gone[two]:
                yield judged("片方だけ承認", False, gone[one])
                continue
            yield judged("消えていない側の同名だけ承認", False, [[two, n] for _, n in gone[one]])
            full, same = plan.run(two), next(n for n in source.names(two, base) if n.endswith("same"))
            left = [e for e in full["events"] if e[0] != same]
            for name, change in (("失敗", {"events": [*left, [same, "fail"]], "exit": 1}),
                                 ("失敗、終了コードは0", {"events": [*left, [same, "fail"]]}),
                                 ("skip", {"events": [*left, [same, "skip"]]}), ("結果なし", {"events": left}),
                                 ("選択も結果もなし", {"events": left, "selected": [n for n, _ in left]})):
                yield judged(f"別ファイルの同名が{name}", False, gone[one], full | change)


def together(source):
    """#1 adds a test and #2 changes what it reads. Each passes alone, and the two fail together. #3 is unrelated.
    The first to enter is sound alone. The next one would bring in the content that failed, so only that one waits."""
    old, new, part = (f"experiments/two/{n}.py" for n in ("test_old", "test_new", "part"))
    apart, other = "experiments/one/test_one.py", "experiments/one/single.py"
    files = start({old: tests(old, ["kept"], value="part.VALUE"), part: "VALUE = 1\n",
                   apart: tests(apart, ["kept"], "single"), other: "VALUE = 1\n"})
    base, added = source.add(files), tests(new, ["added"])
    for shape, suite, content in (("新しい試験ファイル", new, added),
                                  ("既存ファイルへの追加", old, files[old] + "\n" + added[added.index("    def"):])):
        plans = [Plan(source, n, base, source.add(files | change, base), []) for n, change in (
            (1, {suite: content}), (2, {part: "VALUE = 2\n"}), (3, {other: "VALUE = 1  # note\n"}))]
        one, two, _ = plans
        # The same content, tested as a trial merge made in either order.
        pairs = {f"#{a.number}→#{b.number}": Plan(source, b.number, a.merge["commit"], b.head, [])
                 for a, b in ((one, two), (two, one))}
        if len({p.tree for p in pairs.values()}) != 1 or any(p.conflicts for p in pairs.values()):
            raise ValueError("the two orders must give the same content")
        for made, pair in pairs.items():
            def run(state, at):
                row = pair.run(suite, state, at, at + 1)
                return row | {"events": [[n, state if n.endswith("added") else "pass"] for n in row["selected"]]}

            alone = [r for p in plans for r in p.runs] + [r for r in pair.runs if r["suite"] != suite]
            for order, last in (([1, 2, 3], 2), ([2, 1, 3], 1)):
                for name, states, sound in (("失敗", ["fail"], False), ("成功", ["pass"], True),
                                            ("失敗→成功", ["fail", "pass"], True), ("成功→失敗", ["pass", "fail"], False),
                                            ("skipだけ", ["skip"], True), ("失敗→skip", ["fail", "skip"], False)):
                    rows = [run(state, at) for state, at in zip(states, (10, 20))]
                    for arrival, runs in (("後着", alone + rows), ("先着", rows[::-1] + alone)):
                        yield case("先に入るPRと合わせた内容の結果", f"{shape}・記録は{made}・計画の後は#{last}・{name}・{arrival}",
                                   plans, {n: sound or n != last for n in (1, 2, 3)}, order=order) | {
                                       "evidence": [], "runs": runs}

            # An unrelated PR in between changes the planned content, but it does not repair the failure.
            for order in ([3, 1, 2], [1, 3, 2], [3, 2, 1], [2, 3, 1]):
                last, top = order[-1], plans[order[0] - 1]
                for n in order[1:]:
                    top = Plan(source, n, top.merge["commit"], plans[n - 1].head, [])
                if top.conflicts or top.tree == pair.tree:
                    raise ValueError("the plan must hold all three without a conflict")
                again = top.run(suite, start=30, end=31)
                single = [p.run(suite, start=40, end=41) for p in (one, two) if suite in p.tests]
                for name, rows, sound in (
                        ("失敗", [run("fail", 10)], False), ("成功", [run("pass", 10)], True),
                        ("失敗→成功", [run("fail", 10), run("pass", 20)], True),
                        ("成功→失敗", [run("pass", 10), run("fail", 20)], False),
                        ("skipだけ", [run("skip", 10)], True),
                        ("失敗→skip", [run("fail", 10), run("skip", 20)], False),
                        ("失敗→今の順の内容と単独で成功", [run("fail", 10), again, *single], True),
                        ("失敗→今の順の内容は別のOSだけ成功", [run("fail", 10), again | {
                            "env": again["env"] | {"os": "Linux"}}, *single], False),
                        ("失敗→今の順の内容は結果が1件欠落", [run("fail", 10), again | {
                            "events": again["events"][:-1]}, *single], False)):
                    for arrival, runs in (("後着", alone + rows), ("先着", rows[::-1] + alone)):
                        yield case("合わせた2件の間に別のPRが入る順番",
                                   f"{shape}・記録は{made}・計画は{'→'.join(f'#{n}' for n in order)}・{name}・{arrival}",
                                   plans, {n: sound or n != last for n in (1, 2, 3)}, order=order) | {
                                       "evidence": [], "runs": runs}

        # No plan gives this content, and nobody has the commit. Only the parents say whose it was, so all of them wait.
        lost = {"tree": "e" * 40, "commit": "d" * 40}
        for named, parents in (([1], ["c" * 40, one.head]), ([2], ["c" * 40, two.head]), ([1, 2], [base, one.head, two.head])):
            for order, (name, states, sound) in product(([1, 2, 3], [2, 1, 3]), (
                    ("失敗", ["fail"], False), ("失敗→成功", ["fail", "pass"], True), ("skipだけ", ["skip"], True))):
                rows = [run(state, at) | lost | {"parents": parents} for state, at in zip(states, (10, 20))]
                for arrival, runs in (("後着", alone + rows), ("先着", rows[::-1] + alone)):
                    yield case("内容を作り直せない結果", f"{shape}・親は{'と'.join(f'#{n}' for n in named)}"
                               f"・計画の後は#{order[1]}・{name}・{arrival}", plans,
                               {n: sound or n not in named for n in (1, 2, 3)}, order=order) | {"evidence": [], "runs": runs}

            # A later pass has to come from the planned order and from each named PR alone. One of them is not enough.
            fail = run("fail", 10) | lost | {"parents": parents}
            for order in ([1, 2, 3], [2, 1, 3]):
                steps = [plans[order[0] - 1]]
                for n in order[1:]:
                    steps.append(Plan(source, n, steps[-1].merge["commit"], plans[n - 1].head, []))
                # The first content of the order that holds every named PR and the test that failed.
                top = next(p for at, p in enumerate(steps) if set(named) <= set(order[:at + 1])
                           and set(fail["selected"]) <= set(p.run(suite)["selected"] if suite in p.tests else ()))
                again = lambda p, at=30, system="Windows": p.run(suite, start=at, end=at + 1) | {
                    "env": {"os": system, "runtime": "synthetic"}}
                single = [plans[n - 1] for n in named if suite in plans[n - 1].tests]
                for name, later in (("今の順の内容だけ成功", [again(top)]), ("単独だけ成功", [again(p) for p in single]),
                                    ("今の順の内容と単独で成功", [again(top), *(again(p, 40) for p in single)]),
                                    ("今の順の内容は別のOS、単独は成功", [again(top, system="Linux"), *(again(p, 40) for p in single)]),
                                    ("今の順の内容は失敗より前、単独は成功", [again(top, 5), *(again(p, 40) for p in single)]),
                                    ("今の順の内容は成功、単独は失敗より前", [again(top), *(again(p, 5) for p in single)])):
                    done = {r["tree"] for r in later if r["at"] > fail["ended"] and r["env"]["os"] == "Windows"}
                    # Where the PR alone does not have the test, it cannot break it alone, so the planned order is enough.
                    need = {n: {top.tree, *(p.tree for p in single if p.number == n)} for n in named}
                    expected = {n: n not in named or need[n] <= done for n in (1, 2, 3)}
                    yield case("内容を作り直せない失敗の解除", f"{shape}・親は{'と'.join(f'#{n}' for n in named)}"
                               f"・計画は{'→'.join(f'#{n}' for n in order)}・失敗→{name}", plans, expected, order=order) | {
                                   "evidence": [], "runs": [*alone, fail, *later]}

        # #4 brings the same change as #1 under another commit. Whoever would complete the content that failed waits.
        four = Plan(source, 4, base, source.add(files | {suite: content}, source.bump(base)), [])
        if four.head == one.head or four.tree != one.tree:
            raise ValueError("the copy must be another version with the same content")
        for a, b in ((one, two), (two, one), (four, two), (two, four)):
            pair = Plan(source, b.number, a.merge["commit"], b.head, [])
            if pair.tree not in {p.tree for p in pairs.values()}:
                raise ValueError("the copy must give the content that failed")
            alone = [r for p in (one, two, four) for r in p.runs] + [r for r in pair.runs if r["suite"] != suite]
            for order, (name, states, sound) in product(permutations((1, 2, 4)), (
                    ("失敗", ["fail"], False), ("成功", ["pass"], True), ("失敗→成功", ["fail", "pass"], True))):
                rows = [pair.run(suite, state, at, at + 1) for state, at in zip(states, (10, 20))]
                rows = [r | {"events": [[n, state if n.endswith("added") else "pass"] for n in r["selected"]]}
                        for r, state in zip(rows, states)]
                expected, entered = {}, set()
                for n in order:
                    expected[n] = sound or not entered & ({1, 4} if n == 2 else {2})
                    entered |= {n} if expected[n] else set()
                # With #2 first, both copies wait. Here one report must hold for merging everything that it allows.
                twice = order[0] == 2 and not sound
                yield case("重複PRが2件とも保留になる順番" if twice else "先のPRと同じ内容の重複PR", f"{shape}・記録は#{a.number}→#{b.number}"
                           f"・計画は{'→'.join(f'#{n}' for n in order)}・{name}", [one, two, four], expected, order=order) | {
                               "evidence": [], "runs": alone + rows}

        # The same failures, judged again after one of the three went in. All the rest is renewed on the new base.
        for gone, (a, b) in product((two, four, one), ((one, two), (two, one), (four, two), (two, four))):
            pair = Plan(source, b.number, a.merge["commit"], b.head, [])
            after = source.add(gone.tree, base, gone.head)
            left = [Plan(source, p.number, after, p.head, []) for p in (one, two, four) if p is not gone]
            waits = {p.number for p in left if p.tree == pair.tree}
            # With one copy in, the other one changes nothing. Only #2 can still complete the content that failed.
            if waits != ({1, 4} if gone is two else {2}):
                raise ValueError("whoever adds the missing half must now plan the content that failed")
            for order, (name, states, sound) in product(permutations(p.number for p in left), (
                    ("失敗", ["fail"], False), ("失敗→成功", ["fail", "pass"], True))):
                rows = [pair.run(suite, state, at, at + 1) for state, at in zip(states, (10, 20))]
                rows = [r | {"events": [[n, state if n.endswith("added") else "pass"] for n in r["selected"]]}
                        for r, state in zip(rows, states)]
                yield case(f"重複PRを#{gone.number}の合流後に再判定", f"{shape}・記録は#{a.number}→#{b.number}"
                           f"・計画は{'→'.join(f'#{n}' for n in order)}・{name}", left, {p.number: sound or p.number not in waits for p in left}, order=order) | {
                               "evidence": [], "runs": [r for p in left for r in p.runs
                                                        if (r["suite"], r["tree"]) != (suite, pair.tree)] + rows}


def lists(history):
    """Every state the PR list went through, rebuilt from the recorded changes."""
    for now in sorted({t for r in history for t in (r["created"], r["merged"], *(e[0] for e in r["events"])) if t}):
        rows = []
        for r in (r for r in history if r["created"] <= now):
            base = next((e[2] for e in r["events"] if e[1] == "base" and e[0] > now), r["base"])
            closed = [e[1] for e in r["events"] if e[1] != "base" and e[0] <= now][-1:] == ["closed"]
            state = "MERGED" if r["merged"] and r["merged"] <= now else "CLOSED" if closed else "OPEN"
            rows.append({"number": r["number"], "state": state, "baseRefName": base, "headRefName": r["branch"],
                         "isCrossRepository": r["fork"]})
        yield rows


def climb(rows):
    """The open PRs that lead to the integration branch, each with the PR whose branch it targets."""
    result = {}
    for row in (r for r in rows if r["state"] == "OPEN"):
        first, base, seen = None, row["baseRefName"], set()
        while base != REF and base not in seen:
            seen.add(base)
            owners = [r for r in rows if r["headRefName"] == base and r["state"] != "CLOSED" and not r["isCrossRepository"]]
            if owners:
                owner = min(owners, key=lambda r: r["state"] != "OPEN")
                first, base = first or owner["number"], owner["baseRefName"]
        if base == REF:
            result[str(row["number"])] = first
    return result


def tally(cases, judged):
    """False allows and stops over every PR with an expected answer. No report at all is a third outcome."""
    kinds = {}
    for one, got in zip(cases, judged, strict=True):
        for number, allow in one["expected"].items():
            row = kinds.setdefault(one["kind"], Counter())
            ready = None if "error" in got else got[number]["ready"]
            ready = ready if isinstance(ready, bool) else None  # Anything else is no answer, not a hold.
            row["allowed" if allow else "denied"] += 1
            row["false_stop" if allow else "false_allow"] += ready is (not allow)
            row["no_report"] += ready is None
    shape = lambda c: {"false_allow": [c["false_allow"], c["denied"]], "false_stop": [c["false_stop"], c["allowed"]],
                       "no_report": [c["no_report"], c["denied"] + c["allowed"]]}
    return {kind: shape(c) for kind, c in (("計", sum(kinds.values(), Counter())), *kinds.items())}


def tally_lists(states, got):
    """Moments with a gap, the PRs left out at any moment, and wrong leads among the PRs that were found."""
    gaps, lost, wrong, extra, seen, leads = 0, set(), 0, 0, set(), 0
    for rows, one in zip(states, got, strict=True):
        want, inside = climb(rows), one["inside"]
        gaps += bool(want.keys() - inside.keys())
        lost |= want.keys() - inside.keys()
        extra += len(inside.keys() - want.keys())
        wrong += sum(inside[n] != want[n] for n in want.keys() & inside.keys())
        seen |= want.keys()
        leads += len(want.keys() & inside.keys())
    return {"moments_with_gap": [gaps, len(states)], "prs_left_out": [sorted(map(int, lost)), len(seen)],
            "wrong_lead": [wrong, leads], "not_expected": extra}


def ask(folder, data):
    return json.loads(subprocess.run([sys.executable, "-I", "-B", str(HERE / "remeasure.py"), "--child", str(folder)],
                                     input=json.dumps(data).encode(), stdout=subprocess.PIPE, check=True).stdout)


def main():
    with TemporaryDirectory() as root, TemporaryDirectory() as store, TemporaryDirectory() as made, \
            TemporaryDirectory() as folder:
        source = Source(root, store, made)
        cases = [*ordinary(source), *removals(source), *together(source)]
        extract(folder)
        got = ask(folder, {"root": source.root, "made": made, "workflow": source.workflow, "evidence": {},
                           "cases": cases, "lists": [], "removal": REMOVAL})
    return {"synthetic": True, "cases": tally(cases, got["judged"])}


if __name__ == "__main__" and sys.argv[1:2] == ["--child"]:
    child(sys.argv[2])
    sys.exit()

sys.path[:0] = [str(HERE), str(ROOT / "experiments/independent")]
from check_registry import declarations  # noqa: E402
from replay import extract  # noqa: E402

if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf8")
    print(json.dumps(main(), ensure_ascii=False, indent=1))
