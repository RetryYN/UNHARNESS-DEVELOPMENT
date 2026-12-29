"""停止の記録を割当の前に引く方法の模擬。値と時刻は全て仮定で、何も発注・停止・合流しない。"""
import sys

from replay import judge  # 割当に出すかは既存の規則で決め、案ごとに「その作業に見える停止と解除」だけを変える

# 仮定値（分）。割当の確認は EVERY ごと。停止は RAISE に出て LIFT に解ける。OUTAGE の間は停止の記録が読めない。
# 取りこぼした解除は REPAIR 分後に気づいて書き直す。
EVERY, END, RAISE, LIFT, OUTAGE, REPAIR, KEY = 10, 120, 5, 60, (0, 30), 30, dict(goal="g", version="v1", generation=1)
JOBS = {"合流A": ("main", 0), "合流B": ("main", 0), "Pack合流": ("pack", 0), "Pack更新": ("pack", 0), "文書": ("docs", 0),
        "後から出た合流": ("main", 30)}  # 作業: (経路, 着手可能になる分)
RUNNING = ("走行中の合流", "main")  # 停止の前に始まっていた作業
APPROACHES = ("作業ごと・読めなければ割当", "作業ごと・読めなければ保留",
              "一覧・読めなければ割当", "一覧・読めなければ保留", "出した側が書込み")
SITUATIONS = {  # scope は実際に止める経路
    "公開中の合流停止": dict(scope=("main", "pack")), "一部の経路だけ": dict(scope=("pack",)),
    "解除の取りこぼし": dict(scope=("main", "pack"), lost=True), "二重の記録": dict(scope=("main", "pack"), twice=True),
    "記録が読めない": dict(scope=("main", "pack"), outage=True)}


def source(sit):
    """停止を記録する作業。対象の経路で最初の1件。"""
    return next(n for n, (r, _) in JOBS.items() if r in sit["scope"])


def records(job, route, approach, sit, now, late_written, coarse, all_fail):
    """この案で job の割当を決める時に読める停止と解除の行。"""
    ready = JOBS.get(job, (route, 0))[1]
    scope = ("main", "pack") if coarse else sit["scope"]  # coarse: 記録した範囲が実際より広い
    one = all_fail or job == "合流B"  # 書込みが失敗する先は合流Bの1件と仮定。all_fail は全件
    if approach.startswith("作業ごと"):
        sees = job == source(sit)
    elif approach == "出した側が書込み":
        sees = route in scope and (late_written or ready <= RAISE)  # 停止の時点で無い作業には書けない
        sees = sees and not (sit.get("outage") and one)  # 読めない先には書けず、再送しない
    else:
        sees = route in scope
    stops = ["stop1", "stop2"] if sit.get("twice") else ["stop1"]
    rows = []
    if sees and now >= RAISE:
        rows = [dict(KEY, id=f"{s}-{job}", kind="hold", request=job, at=RAISE, by="人") for s in stops]
        lost = sit.get("lost") and (approach != "出した側が書込み" or one)  # 抜けた解除は LIFT+REPAIR に書き直す
        if now >= LIFT + (REPAIR if lost else 0):  # 解除は1つ目の停止だけを指す
            rows.append(dict(KEY, id=f"lift-{job}", kind="release", request=job, at=LIFT, by="人", releases=f"stop1-{job}"))
    return rows


def unreadable(approach, job, sit, now, blind=None):
    """停止を置いた場所が読めない。書込みの案は、読めない間に書けなかった先（records）で表す。
    blind は読めない範囲。無指定は置き場ごと（作業ごとは停止元の1件、一覧は全作業）、"one"・"all" は両方をそろえる。
    """
    if approach == APPROACHES[-1] or not sit.get("outage") or not OUTAGE[0] <= now < OUTAGE[1]:
        return False
    return (blind or ("all" if approach.startswith("一覧") else "one")) == "all" or job == source(sit)


def visible(job, approach, sit, now, late_written=False, coarse=False, all_fail=False, blind=None):
    """割当の確認で実際に読める行。置き場が読めない間は何も読めない。"""
    if unreadable(approach, job, sit, now, blind):
        return []
    return records(job, JOBS[job][0], approach, sit, now, late_written, coarse, all_fail)


def assignable(job, approach, sit, now, **assumed):
    ready = JOBS[job][1]
    rows = visible(job, approach, sit, now, **assumed)
    if approach.endswith("保留") and unreadable(approach, job, sit, now, assumed.get("blind")):  # 指す先の無い解除で judge の「不明」にする
        rows = [dict(KEY, id="unread", kind="release", request=job, at=ready, releases="読めない")]
    begin = dict(KEY, id="begin", kind="begin", at=0, workers=["担当"])  # 担当の空きは制約にしない
    found = judge([begin, dict(KEY, id=f"ready-{job}", kind="ready", request=job, at=ready), *rows], now)
    return any(f["sign"] == "未割当" and f["status"] == "検出" for f in found)


def run(approach, name, **assumed):
    sit, got = SITUATIONS[name], dict(wrong_assign=0, wrong_hold=0, lift_delay=0, stuck=0, writes=0, reads=0)
    defaults = dict(late_written=False, coarse=False, all_fail=False, blind=None) | assumed
    for job, (route, ready) in JOBS.items():
        ticks = [t for t in range(EVERY, END + 1, EVERY) if t > ready]
        chosen = None
        for now in ticks:
            listed = approach.startswith("一覧")  # 一覧は毎回全行、ほかは自分の作業の行を読む
            seen = source(sit) if listed else job
            rows = records(seen, JOBS[seen][0], approach, sit, now,
                           **{k: v for k, v in defaults.items() if k != "blind"})
            got["reads"] += 1 + (0 if unreadable(approach, job, sit, now, defaults["blind"]) else len(rows))
            if assignable(job, approach, sit, now, **assumed):
                chosen = now
                break
        stopped = route in sit["scope"]
        got["wrong_assign"] += stopped and chosen is not None and RAISE <= chosen < LIFT
        # 対象外なのに、最初の確認で割り当てられなかった
        got["wrong_hold"] += not stopped and chosen != ticks[0]
        if stopped and chosen is None:
            got["stuck"] += 1
        elif stopped and chosen >= LIFT:
            got["lift_delay"] += chosen - min(t for t in ticks if t >= LIFT)
    # 書く側: 一覧は停止と解除を1行ずつ、書込みは対象の作業ごと、作業ごとは記録した1件だけ
    every = [*JOBS.items(), (RUNNING[0], (RUNNING[1], 0))]
    stored = {k: v for k, v in defaults.items() if k != "blind"}  # 置き場の行。読めるかは別
    written = [records(j, r, approach, sit, END, **stored) for j, (r, _) in every]
    got["writes"] = max(map(len, written)) if approach.startswith("一覧") else sum(map(len, written))
    got["running_told"] = approach == "出した側が書込み" and bool(records(*RUNNING, approach, sit, LIFT - 1, **stored))
    return got


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print("仮定の模擬。列は 誤割当 / 誤停止 / 解除の遅れ(分) / 解けないまま / 書く行 / 読む行 / 走行中へ届く")
    for label, assumed in (("基本", {}), ("後の作業にも書ける", dict(late_written=True)), ("停止の範囲が広い", dict(coarse=True)),
                           ("書込みが全件失敗", dict(all_fail=True))):
        for name in SITUATIONS:
            for approach in APPROACHES:
                print(label, name, approach, *run(approach, name, **assumed).values())
