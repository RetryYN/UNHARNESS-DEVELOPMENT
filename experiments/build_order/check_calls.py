"""calls.py を、column_move.py の全順列の再生（正解）と照合する。正解のファイルは写さず、場所を引数で渡す。

使い方: python check_calls.py api_switch.py を置いたフォルダ [column_move.py を置いたフォルダ]
"""
import json
import sys
from collections import Counter
from itertools import permutations

from calls import run
from order import guarantees


def compare(oracle, ops=None):
    """呼ぶ条件ごとに、成立する順の集合と、最初の破綻点（手番と壊れた利用先）の一致を数える。"""
    ops, rows, out = ops or oracle.OPS, oracle.rows(), {}
    who = {next(iter(guarantees(rows, [f"{name}-old"]))): name for name in oracle.CONSUMERS.values()}
    start = {"base", "old", *(f"{name}-old" for name in oracle.CONSUMERS.values())}
    for condition, every in (("calls", True), ("no_calls", False)):
        count = Counter(total=0, valid=0, false_pass=0, false_drop=0, first_differs=0)
        for order in map("".join, permutations(ops)):
            at = set(range(1, len(order) + 1)) if every else {len(order)}
            got = run(rows, start, [oracle.EVENTS[op] for op in order], {key: at for key in who})
            truth = oracle.replay(order, every)
            first = got["first"] and (got["first"][0], who.get(got["first"][1], got["first"][1]))
            passed = got["verdict"] == "成立"
            count.update(total=1, valid=not truth, false_pass=passed and bool(truth),
                         false_drop=not passed and not truth,
                         first_differs=first != (truth and (truth[0], truth[2])))
        out[condition] = dict(count)
    return out


def column(move):
    """列移行を「部品の有無」だけで表した場合。書込先・コピー・読む列の値は入らない。"""
    base = dict(version="v1", entry="合成", removal="removable", basis="assumed", used_by=[], frees=[],
                enables=[], restore="")
    row = lambda i, guarantee, needs=(): dict(base, id=i, part=i, guarantee=guarantee, needs=list(needs))
    rows = {r["id"]: r for r in (
        row("old-col", "部品"), row("new-col", "部品"), row("keep", "部品"),
        *(row(f"{c}-{v}", f"{c}が読める", [[f"{v}-col"]]) for c in ("screen", "report") for v in ("old", "new")))}
    events = dict(A=[("add", "new-col")], X=[("remove", "old-col")], D=[], B=[], N=[],
                  U=[("add", "screen-new"), ("remove", "screen-old")],
                  R=[("add", "report-new"), ("remove", "report-old")])
    start, steps = {"old-col", "keep", "screen-old", "report-old"}, "ADBURNX"
    calls = {key: set(range(1, 8)) for c in ("screen", "report") for key in guarantees(rows, [f"{c}-old"])}
    count = Counter(total=0, valid=0, passed=0, false_pass=0, false_drop=0)
    for order in map("".join, permutations(steps)):
        passed = run(rows, start, [events[op] for op in order], calls)["verdict"] == "成立"
        truth = move.replay(order, len(order))
        count.update(total=1, valid=not truth, passed=passed, false_pass=passed and bool(truth),
                     false_drop=not passed and not truth)
    return dict(count)


if __name__ == "__main__":
    sys.path[1:1] = sys.argv[1:]
    import api_switch

    out = dict(api_switch=compare(api_switch),
               **{f"rollback_{op}": compare(api_switch, api_switch.OPS.replace("R", "") + op) for op in "ua"})
    if len(sys.argv) > 2:
        import column_move

        out["column_move_parts_only"] = column(column_move)
    print(json.dumps(out, ensure_ascii=False))
