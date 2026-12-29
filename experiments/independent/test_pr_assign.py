"""pr_check.md「CIと手元」「読めない記録」を合成履歴で inspect と比較する。

python -B experiments/independent/test_pr_assign.py

集約では各OSの手元結果は1件まで。PRのreadyと、試験全体・CI・手元の状態を
比較する。同じ重さなら先に指定したOSを表示する前提。割当てでは成功済みの
3件に読めない記録を1件だけ加え、PR別の試験全体と手元の状態を比較する。
手元の再試行の時系列、査読・競合を含む複数PRのready、理由文、表示する
試行番号・OS・個別IDの内訳は比較しない。既知コミットと異なるツリーの申告、
コミットとツリーがともに形式の正しい未知の値で親が対象版1件だけの場合も
対象外。後者を旧合流予定とみなすかは規則から確定できない。
Linux CIの段にskipがあるとき、この2OSの範囲でWindowsだけの指定と全ID成功を
合格とする期待値は、test_pr_check.py の「Nor one that skipped something」
の例に合わせた。規則の文だけからは、指定OSにLinuxを含む場合を区別できない。
"""
from functools import cache
from itertools import product
from time import perf_counter
import unittest

import pr_check
import test_pr_check as fixtures


TOOLS = "tools/test_a.py"
SYSTEMS = ((), ("Linux",), ("Windows",), ("Linux", "Windows"), ("Windows", "Linux"))
LOCAL = ("absent", "pass", "fail", "missing", "skip")


def expected_ready(ci, linux, windows, required):
    results = {"Linux": linux, "Windows": windows}
    if {"fail", "missing"} & set(results.values()):
        return False
    if ci == "outside":
        if required:
            return all(results[os] == "pass" for os in required)
        return "pass" in results.values() and "skip" not in results.values()
    if ci == "skip":
        # CIの段にskipがある場合、別途指定したWindowsの全ID成功が必要。
        return required == ("Windows",) and windows == "pass"
    # 全件実行したLinux CIと同じOSのskipは、Windowsだけを指定しても残る。
    return (ci in ("pass", "retry_pass") and linux != "skip"
            and ("Windows" not in required or windows == "pass"))


def expected_states(ci, linux, windows, required):
    """各指定OSに不足があるかを列挙し、表示される最も重い判定を求める。"""
    results = {"Linux": linux, "Windows": windows}
    hosted = {"outside": "not_in_workflow", "absent": "no_record", "old": "old_version",
              "fail": "failed", "retry_fail": "failed", "pass": "passed", "retry_pass": "passed",
              "skip": "skipped", "stale": "stale", "unknown": "unavailable"}[ci]
    outcomes = []
    for system in required or (None,):
        remote = hosted
        if system == "Windows" and hosted in ("passed", "skipped"):
            remote = "wrong_environment"
        # 失敗と欠落は指定外でも残る。全件実行したCIと同じOSのskipも同様。
        relevant = list(results.values()) if system is None else [results[system]]
        if "fail" in results.values():
            local_state = "failed"
        elif "missing" in results.values():
            local_state = "incomplete"
        elif "skip" in relevant or (hosted == "passed" and linux == "skip"):
            local_state = "skipped"
        elif "pass" in relevant:
            local_state = "passed"
        elif linux == windows == "absent":
            local_state = "no_record"
        else:
            local_state = "wrong_environment"
        if hosted == "failed" or local_state == "failed":
            state = "failed"
        elif ci in ("stale", "unknown"):
            state = "missing"
        else:
            wanted = (system,) if system else ()
            state = "passed" if expected_ready(ci, linux, windows, wanted) else "missing"
        outcomes.append((state, remote, local_state))
    return min(outcomes, key=lambda item: ("failed", "missing", "passed").index(item[0]))


def expected_missing(child, commit, tree, parents):
    # Bの失敗とAの旧合流予定を区別できないのは、Bのコミットを確認できず
    # 親の一覧にAが残る場合。壊れた一覧でも読めた部分は有効。
    lead = child and commit != "B" and parents in ("known", "broken")
    if commit == "B" or tree == "B":
        return {1, 2} if lead else {2}
    if lead:
        return {1}
    if commit == tree == "other" and parents != "broken":
        return set()  # 判定結果だけが壊れた別版
    return {1, 2, 3}


def orders(rows):
    yield rows
    if len(rows) > 1:
        yield rows[::-1]


def local(row, result):
    if result == "absent":
        return []
    events = [] if result == "missing" else [[key, result] for key in row["selected"]]
    return [row | {"events": events, "exit": int(result == "fail")}]


class Assignment(unittest.TestCase):
    def setUp(self):
        self.start = perf_counter()
        self.count = 0
        self.errors = []
        self.f = fixtures.Synthetic()
        self.addCleanup(self.f.doCleanups)
        self.f.setUp()
        # 同じオブジェクトIDのGit操作だけを再利用する。判定は毎回実行する。
        repo = self.f.repo
        for name in ("git", "contains", "known", "holds"):
            setattr(repo, name, cache(getattr(repo, name)))

    def compare(self, case, expected, actual):
        self.count += 1
        if expected != actual:
            self.errors.append(f"{case}: expected {expected}, got {actual}")

    def aggregate(self, case, data, suite, ci, linux, windows, required):
        pull = pr_check.inspect(self.f.repo, data)["pulls"][0]
        check = self.f.suite(pull, suite)
        actual = (check["state"], check["ci"]["state"], check["local"]["state"])
        expected = expected_states(ci, linux, windows, required)
        self.compare(case, (expected[0] == "passed", expected), (pull["ready"], actual))

    def tearDown(self):
        print(f"{self._testMethodName}: {self.count} comparisons, {len(self.errors)} mismatches, "
              f"{perf_counter() - self.start:.2f}s")
        if self.errors:
            self.fail("\n".join(self.errors[:10]))

    def test_ci_and_local(self):
        f = self.f
        head = f.branch(f.base, {"tools/a.py": "A = 2\n"})
        success = f.hosted(head)
        failure = success | {"steps": {"tools": {"conclusion": "failure"}}}
        cases = {
            "pass": [success], "fail": [failure], "absent": [], "old": [f.hosted(f.base)],
            "skip": [success | {"steps": {"tools": {"conclusion": "success", "tests": 1, "skipped": 1}}}],
            "retry_pass": [failure, success | {"attempt": 2}],
            "retry_fail": [success, failure | {"attempt": 2}],
            "outside": [],
        }
        tool = f.run_row(head, TOOLS, ["A.test_a"])
        app = f.run_row()
        snapshot = f.snapshot()
        for ci, checks in cases.items():
            row = app if ci == "outside" else tool
            version = row["commit"]
            for linux, windows, required in product(LOCAL, LOCAL, SYSTEMS):
                runs = local(row | {"env": {"os": "Linux"}}, linux) + local(row, windows)
                for i, records in enumerate(orders(runs)):
                    for j, hosted in enumerate(orders(checks)):
                        data = snapshot | {"pulls": [f.pull(head=version, checks=hosted)], "runs": records,
                                           "verdicts": [f.verdict(version)], "environments": {row["suite"]: list(required)}}
                        case = (ci, linux, windows, required, i, j)
                        self.aggregate(case, data, row["suite"], ci, linux, windows, required)

        # 実行番号を試行番号より優先する。先着順・後着順のどちらでも決められない。
        for result, older, newer in (("fail", success, failure), ("pass", failure, success)):
            for i, hosted in enumerate(orders([older | {"attempt": 2}, newer | {"run": 2}])):
                data = snapshot | {"pulls": [f.pull(head=head, checks=hosted)], "runs": [tool],
                                   "verdicts": [f.verdict(head)]}
                self.aggregate(("new run", result, i), data, TOOLS, result, "absent", "pass", ())

    def test_moved_base(self):
        f = self.f
        head = f.branch(f.base, {"tools/a.py": "A = 2\n"})
        moved = f.branch(f.base, {TOOLS: fixtures.FILES[TOOLS] + "\n    def test_b(self):\n        pass\n"})
        run = f.run_row(f.merged(moved, head), TOOLS, ["A.test_a", "A.test_b"])
        # 基準に試験が増えた。現在の合流予定での手元の成功は古いCIを補えない。
        for ci, base in (("stale", f.base), ("unknown", None), ("pass", moved)):
            hosted = f.hosted(head) | {"merged_into": base}
            for required in SYSTEMS:
                data = f.snapshot(base=moved, pulls=[f.pull(head=head, checks=[hosted])], runs=[run],
                                  verdicts=[f.verdict(head, base=moved)], environments={TOOLS: list(required)})
                self.aggregate((ci, required), data, TOOLS, ci, "absent", "pass", required)

        # 現行CIはLinuxだけ。対象版で成功したWindowsの記録には基準側のtest_bがない。
        old = f.run_row(head, TOOLS, ["A.test_a"])
        data = f.snapshot(base=moved, pulls=[f.pull(head=head, checks=[f.hosted(head, moved)])],
                          runs=[old], verdicts=[f.verdict(head, base=moved)], environments={TOOLS: ["Windows"]})
        pull = pr_check.inspect(f.repo, data)["pulls"][0]
        check = f.suite(pull, TOOLS)
        self.compare("head before base change", (False, "missing", "wrong_environment", "stale"),
                     (pull["ready"], check["state"], check["ci"]["state"], check["local"]["state"]))

    def assignment(self, snapshot, case, broken, missing):
        for direction in (1, -1):
            data = snapshot | {"pulls": snapshot["pulls"][::direction],
                               "runs": (snapshot["runs"] + [broken])[::direction]}
            report = pr_check.inspect(self.f.repo, data)
            checks = {p["pr"]: self.f.suite(p) for p in report["pulls"]}
            actual = {i: (s["state"], s["local"]["state"]) for i, s in checks.items()}
            expected = {i: ("missing", "incomplete") if i in missing else ("passed", "passed")
                        for i in (1, 2, 3)}
            self.compare((case, direction), expected, actual)

    def test_unreadable(self):
        f = self.f
        other = f.branch(f.base, {"app/other.py": "OTHER = 2\n"})
        merged = f.merged(other, f.one)
        third = f.branch(f.base, {fixtures.SUITE: fixtures.CORE + "\n# third\n"})
        for child in (False, True):
            heads = [f.one, merged if child else other, third]
            parents = [other, f.one] if child else [f.base]
            pulls = [f.pull(i, h) for i, h in enumerate(heads, 1)]
            runs = [f.run_row(h) for h in heads]
            snapshot = f.snapshot(pulls=pulls, runs=runs,
                                  writers=dict.fromkeys("123", {"families": ["openai"], "complete": True}),
                                  verdicts=[f.verdict(h, pr=i) for i, h in enumerate(heads, 1)])
            for case, broken, missing in broken_rows(runs[1], parents, child):
                self.assignment(snapshot, (child, case), broken, missing)

        # PR2をPR1に直接積む。appの試験に影響しない変更で基準だけ進め、
        # 対象版と合流予定を別のツリーにする。どちらもPR2を識別できる。
        direct = f.branch(f.one, {"app/other.py": "OTHER = 2\n"})
        moved = f.branch(f.base, {"tools/a.py": "A = 2\n"})
        planned = f.run_row(f.merged(moved, direct))
        heads = [f.one, direct, third]
        runs = [f.run_row(h) for h in heads]
        snapshot = f.snapshot(base=moved, pulls=[f.pull(i, h) for i, h in enumerate(heads, 1)], runs=runs,
                              writers=dict.fromkeys("123", {"families": ["openai"], "complete": True}),
                              verdicts=[f.verdict(h, pr=i, base=moved) for i, h in enumerate(heads, 1)])
        failed = runs[1] | {"exit": 1, "events": [[key, "fail"] for key in fixtures.IDS]}
        unread = failed | {"commit": None}
        self.assertNotEqual(unread["tree"], planned["tree"])
        self.assignment(snapshot, "suite missing", failed | {"suite": None}, {2})
        self.assignment(snapshot, "head tree", unread, {2})
        self.assignment(snapshot, "planned tree", unread | {"tree": planned["tree"]}, {2})
        self.assignment(snapshot, "head and parent", unread | {"parents": [f.one]}, {1, 2})
        self.assignment(snapshot, "parent only", unread | {"parents": [f.one], "tree": "2" * 40}, {1})


def broken_rows(row, parents, child):
    values = ("B", "other", "broken")
    for commit, tree, family, exit_bad in product(values, values, ("known", "none", "broken", "unlisted"), (False, True)):
        if family == "unlisted" and (commit, tree) != ("broken", "other"):
            continue
        if commit == "B" and tree == "other":
            continue  # 既知コミットと異なるツリーを申告する記録は対象外
        damaged = "broken" in (commit, tree, family)
        if not damaged and not exit_bad:
            continue
        for invalid in ([None, "?"] if damaged else [None]):
            record = row | {
                "commit": {"B": row["commit"], "other": "1" * 40, "broken": invalid}[commit],
                "tree": {"B": row["tree"], "other": "2" * 40, "broken": invalid}[tree],
                "parents": {"known": parents, "none": [], "broken": parents + [invalid],
                            "unlisted": [parents[0], "3" * 40]}[family],
                "events": [[key, "fail"] for key in row["selected"]], "exit": None if exit_bad else 1,
            }
            case = (commit, tree, family, exit_bad, invalid)
            yield case, record, expected_missing(child, commit, tree, family)


if __name__ == "__main__":
    unittest.main()
