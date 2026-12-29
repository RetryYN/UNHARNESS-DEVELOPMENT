"""顧客DBの列移行の順序を、メモリ上の SQLite で再生する（合成の表での再現と、途中で打ち切る探索）。

A 新列を追加 / D 二重書き込み / B 既存行のコピー / U 画面の切替 / R 帳票の切替 / N 新列だけに登録 / X 旧列を削除
使い方: python column_move.py  （版と、4条件の照合を JSON で出す）
人が定義した操作と判定だけを扱う。依存の抽出、同時更新、実環境の無停止移行は確かめない。
"""
from collections import Counter
from contextlib import closing
from itertools import permutations
import json
import platform
import sqlite3

CASES = dict(paused=("ADBURNX", False, True), live=("ADBURNX", True, True),
             screen_only=("ADBUNX", True, "帳票を使わないという仮定"), with_report=("ADBUNX", True, True))


def replay(prefix, total, writes=True, report=True):
    """最初の破綻 (手番, 操作, 利用先, 種別, 詳細)。無ければ None。total 手目の直後は必ず1件登録する。"""
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
        db.execute("CREATE TABLE customers(id INTEGER PRIMARY KEY, old_name TEXT)")
        db.execute("INSERT INTO customers VALUES(0, 'client-0')")
        expected, fields, ui, book = [(0, "client-0")], ["old_name"], "old_name", "old_name"
        for i, step in enumerate(prefix, 1):
            stage = step
            try:
                if step == "A":
                    db.execute("ALTER TABLE customers ADD COLUMN new_name TEXT")
                elif step == "D":
                    fields = ["old_name", "new_name"]
                elif step == "B":
                    db.execute("UPDATE customers SET new_name=old_name WHERE new_name IS NULL")
                elif step == "U":
                    ui = "new_name"
                elif step == "R":
                    book = "new_name"
                elif step == "N":
                    fields = ["new_name"]
                elif step == "X":
                    db.execute("ALTER TABLE customers DROP COLUMN old_name")
                else:
                    raise ValueError(step)
                if writes or i == total:
                    stage = "insert"
                    marks = ",".join("?" * (len(fields) + 1))
                    db.execute(f"INSERT INTO customers(id,{','.join(fields)}) VALUES({marks})",
                               [i] + [f"client-{i}"] * len(fields))
                    expected.append((i, f"client-{i}"))
                for stage, column in (("screen", ui), ("report", book))[:2 if report else 1]:
                    if db.execute(f"SELECT id, {column} FROM customers ORDER BY id").fetchall() != expected:
                        return i, step, stage, "data", "data mismatch"
            except sqlite3.OperationalError as error:
                return i, step, stage, "sql", str(error)
        columns = [row[1] for row in db.execute("PRAGMA table_info(customers)")]
        if len(prefix) == total and (columns != ["id", "new_name"] or fields != ["new_name"]):
            return total, prefix[-1], "final", "state", "wrong final state"
    return None


def exhaustive(steps, **options):
    return {order: replay(order, len(steps), **options) for order in map("".join, permutations(steps))}


def pruned(steps, **options):
    """破綻した並びの続きは再生しない（続きは同じ手順をたどり、同じ所で破綻する）。(順序ごとの結果, 再生回数)"""
    results, replays = {}, 0

    def walk(prefix, rest):
        nonlocal replays
        broken = None
        if prefix:
            replays += 1
            broken = replay(prefix, len(steps), **options)
        if broken or not rest:
            results.update((prefix + "".join(tail), broken) for tail in permutations(rest))
        else:
            for step in rest:
                walk(prefix + step, rest.replace(step, ""))

    walk("", steps)
    return results, replays


def search(steps, writes=True, report=True):
    """report は True（帳票も照合）、None（未観測）、照合から除外した根拠の文字列のいずれか。"""
    if not (report is True or report is None or isinstance(report, str) and report.strip()):
        raise ValueError("report は True、None、除外の根拠のどれか")
    results, replays = pruned(steps, writes=writes, report=report is True)
    unbroken = sorted(order for order, broken in results.items() if not broken)
    # 未観測の利用先があれば通る順序は確定しないので、passing に入れず undetermined に分ける。
    passing, undetermined = ([], unbroken) if report is None else (unbroken, [])
    return dict(
        verdict="追加調査" if report is None else "成立順あり" if passing else "成立順なし",
        passing=passing, undetermined=undetermined,
        checked=["screen", "report"] if report is True else ["screen"],
        excluded=report if isinstance(report, str) else None,
        breaks={order: broken for order, broken in results.items() if broken},
        business=dict(registration_paused=not writes, downtime="未測定", effort="未測定"),
        cost=dict(orders=len(results), replays=replays))


def compare(steps, writes=True, report=True):
    """打ち切る探索を全列挙と照合する。判定の関数は同じなので、確かめるのは打ち切り方だけ。"""
    full = exhaustive(steps, writes=writes, report=report is True)
    found = search(steps, writes, report)
    good = {order for order, broken in full.items() if not broken}
    passing = set(found["passing"] + found["undetermined"])  # 照合するのは打ち切り方なので、未確定の順も含める
    return dict(found, false_pass=sorted(passing - good), false_drop=sorted(good - passing),
                break_differs=sorted(o for o, broken in full.items() if broken != found["breaks"].get(o)))


if __name__ == "__main__":
    out = dict(python=platform.python_version(), sqlite=sqlite3.sqlite_version)
    for name, case in CASES.items():
        result = compare(*case)
        breaks = result.pop("breaks")
        out[name] = dict(result, break_kinds=Counter(f"{b[3]}:{b[2]}" for b in breaks.values()))
    print(json.dumps(out, ensure_ascii=False, indent=1))
