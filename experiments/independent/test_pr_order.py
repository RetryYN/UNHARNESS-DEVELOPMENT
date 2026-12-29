"""pr_check.md「判定の決まり」と手元の試験判定を比較する。

python -B experiments/independent/test_pr_order.py          # 長さ0～2と長さ3の重点例
python -B experiments/independent/test_pr_order.py --three  # 長さ3の組合せも追加

1試行は結果5種 × 終了日時4種 × ツリー3種 × OS2種。長さ2は順次、包含、
同時、終始の境界一致の4配置で全対。終了正常の対には逆順到着と部分重複も加える。
長さ3の重点例はskipと旧版からの復旧を到着順6通りで試す。--three は上の4配置で
任意の2位置の全対と、Linux・終了正常での全結果×ツリー列を追加する。
必要OSは指定なし、Linux、Windows。
Windows指定でLinuxにskipがあれば、LinuxのCIが全件実行した場合も比べる。
比較は合否だけ。保留の種類・優先順位、残す試行や出力の順序は比べない。
Gitと依存関係は模擬し、repo.known は常に None。子PRの除外と既知コミットの
親参照は通らない。試験IDは1つで宣言の読取りは whole=True 固定。dirty は成功のみ。
at の欠損・不正、壊れた記録の割当て、CIと複数OS指定の集約は対象外。
"""
from collections import Counter
from itertools import permutations, product
from types import SimpleNamespace
import sys
import unittest

import pr_check


SUITE = "one/test_a.py"
SYSTEMS = ("Linux", "Windows")
RESULTS = ("pass", "fail", "missing", "skip", "dirty")
TREES = ("head", "merge", "old")
COMMITS = dict(zip(TREES, ("1" * 40, "2" * 40, "3" * 40)))
TREE_IDS = dict(zip(TREES, ("a" * 40, "b" * 40, "c" * 40)))
FORK, BASE, PREVIOUS = "4" * 40, "5" * 40, "6" * 40
TRIALS = list(product(RESULTS, ("valid", "absent", "reversed", "invalid"), TREES, SYSTEMS))
TIMES = (
    ((2, 3), (4, 5), (6, 7)),
    ((2, 5), (3, 4), (4, 6)),
    ((2, 3), (2, 3), (2, 3)),
    ((2, 3), (3, 4), (4, 5)),
)


def sequences(length):
    if length < 3:
        yield from product(TRIALS, repeat=length)
        return
    # Fixing any two indices determines the third modulo the number of trials.
    for i, j in product(range(len(TRIALS)), repeat=2):
        yield TRIALS[i], TRIALS[j], TRIALS[(i + j) % len(TRIALS)]
    for choices in product(product(RESULTS, TREES), repeat=3):
        yield tuple((result, "valid", tree, "Linux") for result, tree in choices)


def cases(max_length):
    for length in range(max_length + 1):
        for seq in sequences(length):
            times = TIMES[:1] if length < 2 else TIMES
            if length == 2 and all(trial[1] == "valid" for trial in seq):
                times += (((4, 5), (2, 3)), ((2, 4), (3, 5)))
            for intervals in times:
                yield tuple(trial + interval for trial, interval in zip(seq, intervals))

    for result, system in product(("fail", "missing"), SYSTEMS):
        other = "Windows" if system == "Linux" else "Linux"
        # A skip on the first OS must not hide its failure behind a pass elsewhere.
        yield from permutations(((result, "valid", "head", system, 2, 3),
                                 ("skip", "valid", "head", system, 4, 5),
                                 ("pass", "valid", "merge", other, 4, 5)))
        # Both passes overlap, but only the later start proves recovery.
        yield from permutations(((result, "valid", "old", system, 2, 4),
                                 ("pass", "valid", "merge", system, 3, 6),
                                 ("pass", "valid", "merge", system, 5, 7)))


def expected(trials, affected, required, whole):
    # 「失効」「読めない記録」旧版の成功で過去の失敗を解消できても、
    # 有効なツリーでの成功は別に必要。汚れた作業木はどちらにも使えない。
    current = {"merge"} if affected else {"head", "merge"}
    passed = False
    for result, ending, tree, system, _, end in trials:
        if result == "dirty":
            continue
        relevant = required is None or system == required
        if result == "pass":
            passed |= relevant and tree in current
            continue
        # 「CIと手元」指定外でも失敗・欠落と、全件実行したCIと同じOSのskipは残る。
        if result == "skip" and not relevant and not (whole and system == "Linux"):
            continue
        # 「記録の順番」不利な記録ごとに、終了後の同じOSでの成功を探す。
        # 「読めない記録」失効したツリーは現在の合流予定でも解消できる。
        if ending != "valid" or not any(
            outcome == "pass" and status == "valid" and start > end and os == system
            and (target == tree or (tree not in current and target == "merge"))
            for outcome, status, target, os, start, _ in trials
        ):
            return False
    return passed


def record(index, trial):
    result, ending, tree, system, start, end = trial

    def stamp(second):
        return f"2026-12-01T00:00:{second:02d}+00:00"

    row = dict(suite=SUITE, attempt=str(index), commit=COMMITS[tree], tree=TREE_IDS[tree],
               parents=[PREVIOUS, COMMITS["head"]] if tree == "old" else [],
               clean=result != "dirty", env={"os": system}, at=stamp(start),
               selected=["id"], exit=int(result == "fail"),
               events=[] if result == "missing" else [["id", "pass" if result == "dirty" else result]])
    if ending != "absent":
        row["ended"] = {"valid": stamp(end), "reversed": stamp(start - 1), "invalid": "bad"}[ending]
    return pr_check._run(row)


def fixture(affected):
    repo = SimpleNamespace(files=lambda tree: {SUITE: "d" * 40}, tree=lambda head: TREE_IDS["head"],
                           known=lambda commit: None)
    return SimpleNamespace(repo=repo, head=COMMITS["head"], heads=[COMMITS["head"]],
                           tree=TREE_IDS["merge"], base=BASE, fork=FORK, conflicts=[],
                           ids=lambda suite, row: (["id"], True),
                           moved=lambda ref: ([SUITE] if affected and ref == FORK else [], []))


class OrderTest(unittest.TestCase):
    max_length = 2

    def test_local_order(self):
        counts = Counter()
        examples = {}
        total = 0
        pulls = [(affected, fixture(affected)) for affected in (False, True)]
        for trials in cases(self.max_length):
            contexts = [(None, False), ("Linux", False), ("Windows", False)]
            if any(r == "skip" and os == "Linux" for r, _, _, os, _, _ in trials):
                contexts.append(("Windows", True))
            rows = [record(i, trial) for i, trial in enumerate(trials)]
            for affected, pull in pulls:
                for required, whole in contexts:
                    wanted = [required] if required else []
                    state = pr_check._local(pull, SUITE, rows, wanted, [],
                                            hosted="Linux", whole=whole)["state"]
                    want = expected(trials, affected, required, whole)
                    total += 1
                    if (state == "passed") != want:
                        key = "false pass" if state == "passed" else "false hold"
                        counts[key] += 1
                        examples.setdefault(key, (trials, affected, required, whole, state))
        print(f"{total} comparisons, {sum(counts.values())} mismatches")
        if counts:
            self.fail("\n".join(
                f"{key} ({counts[key]}): {trials}, {affected=}, {required=}, {whole=}, {state=}"
                for key, (trials, affected, required, whole, state) in examples.items()))


if __name__ == "__main__":
    if "--three" in sys.argv:
        OrderTest.max_length = 3
        sys.argv.remove("--three")
    unittest.main()
