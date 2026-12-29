"""合成した残作業（remaining.json）で、構築順4案 × 旧経路の撤去3方式を比べる。時間・確率は全て仮定。採否や実行には使わない。

使い方: python compare.py  （表と、仮定を動かすと順位が入れ替わる箇所を出す）
"""
import json
import random
import sys
from pathlib import Path

from order import KEYS, run

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent / "orchestration"), str(HERE.parents[1] / "unharness")]
from allowance import Window  # noqa: E402
from rate_periods import OPEN, Condition, Use, charge  # noqa: E402

DATA = json.loads((HERE / "remaining.json").read_text(encoding="utf-8"))
ORDERS = ("現行順", "ガバナンスから", "CI観測から", "小さく組合せ")
REMOVALS = ("維持", "段階撤去", "一括撤去")
# 名前: (基準, 低, 高)。分・確率・倍率・pt
ASSUMED = dict(workers=(3, 2, 5), quota=(2600, 1500, 6000), multiplier=(0.5, 0.5, 2), switch_min=(600, 0, 1800),
               reset_min=(2400, 1200, 4800), coexist=(0.15, 0.02, 0.35), rework=(0.25, 0.1, 0.4),
               gov_effect=(0.6, 0.3, 1.0), observe_min=(90, 30, 360), observe_effect=(0.6, 0.3, 1.0),
               bulk_risk=(0.2, 0.0, 0.4), intervene=(0.15, 0.05, 0.3), false_stop=(0.08, 0.0, 0.2),
               miss=(0.1, 0.02, 0.2), read_effect=(0.5, 0.25, 1.0))
OVERHEAD = dict(migrate=90, reverify=60, remerge=30, remove=30, maintain=60)  # 仮定の分。維持は remove が0、撤去する案は maintain が0
STOP, REWORK = 30, 1.5  # 仮定: 介入・誤停止1回の分、手戻りした作業の時間の倍率
P0 = DATA["milestones"]["ガバナンスP0"]


def plan(order, removal, values):
    """作業の一覧 [(id, 分の三点, 先行, 使うCI枠, 撤去する旧経路)]。先頭ほど先に担当へ渡す。"""
    tasks = [(t["id"], t["minutes"], list(t["after"]), False, None) for t in DATA["tasks"]]
    area = {t["id"]: t["area"] for t in DATA["tasks"]}
    if order == "ガバナンスから":
        tasks = [(i, m, a + (P0 if area[i] != "gov" else []), c, r) for i, m, a, c, r in tasks]
    if order == "CI観測から":
        observe = values["observe_min"]
        tasks = [("ci-observe", [observe] * 3, [], True, None)] + [
            (i, m, a + (["ci-observe"] if area[i] == "sys" else []), c, r) for i, m, a, c, r in tasks]
    if order == "小さく組合せ":
        queues = [[t for t in tasks if area[t[0]] == k] for k in ("gov", "sys", "ci")]
        tasks = [q[n] for n in range(len(tasks)) for q in queues if n < len(q)]
    paths, share = DATA["paths"], len(DATA["paths"])
    groups = [[p] for p in paths] if removal == "段階撤去" else [paths]
    for n, group in enumerate(groups):
        last = [p["new"] for p in group]
        for kind in ("migrate", "reverify", "remerge", "remove"):
            minutes = 0 if (kind == "remove" and removal == "維持") else OVERHEAD[kind] * len(group) / share
            name = f"{kind}-{n}"
            tasks.append((name, [minutes] * 3, last, kind in ("reverify", "remerge"),
                          group if kind == "remove" and removal != "維持" else None))
            last = [name]
    tasks.append(("maintain", [OVERHEAD["maintain"] if removal == "維持" else 0] * 3,
                  [f"remove-{len(groups) - 1}"], False, None))
    return tasks


def simulate(order, removal, values, trial):
    """担当・CI1枠・週次1枠で順に割り当てる。乱数は作業ごとに固定し、案の間で共通にする。"""
    tasks, finish, free = plan(order, removal, values), {}, [0.0] * int(values["workers"])
    ci_free, balance, period, removed, events = 0.0, values["quota"], 0, set(), []
    count = dict(intervene=0, false_stop=0, rework=0, miss=0, effort=0.0)
    rate = Condition("rate", 1, "s", "c", "p", "weekly", ("*",), ("cli",), str(values["multiplier"]),
                     int(values["switch_min"]), OPEN, 0, "assumed")
    window = Window("org", "c", "s", "p", "weekly", 0, 10**9, "pt")
    pending, log = list(tasks), []
    while pending:
        ready = [t for t in pending if all(a in finish for a in t[2])]
        if not ready:
            raise ValueError("循環か未定義の先行作業")
        worker = min(range(len(free)), key=free.__getitem__)
        start_of = lambda t: max([free[worker], *(finish[a] for a in t[2]), ci_free if t[3] else 0])
        task = min(ready, key=lambda t: (start_of(t) > free[worker], pending.index(t)))
        name, (low, mode, high), _, ci, group = task
        pending.remove(task)
        draw = random.Random(f"{trial}:{name}")
        minutes = draw.triangular(low, high, mode) if high > low else low
        dice = [draw.random() for _ in range(4)]
        start = start_of(task)
        if minutes:
            done = {a for a, f in finish.items() if f <= start}
            minutes *= 1 + values["coexist"] * sum(p["old"] not in removed for p in DATA["paths"]) / len(DATA["paths"])
            chance = values["rework"] * (values["gov_effect"] if "gov-gate" in done else 1)
            chance *= values["observe_effect"] if "ci-observe" in done else 1
            chance += values["bulk_risk"] if removal == "一括撤去" and name.startswith("remove") else 0
            for key, p, die in zip(("rework", "intervene", "false_stop", "miss"),
                                   (chance, values["intervene"], values["false_stop"],
                                    values["miss"] * (values["read_effect"] if "gov-read" in done else 1)), dice):
                count[key] += die < p
            minutes *= (REWORK if dice[0] < chance else 1)
            minutes += STOP * ((dice[1] < values["intervene"]) + (dice[2] < values["false_stop"]))
            start = max(start, period * values["reset_min"])  # 次の回復分を回復前に使わない
            if start >= (period + 1) * values["reset_min"]:
                period, balance = int(start // values["reset_min"]), values["quota"]
            charged = lambda at: float(charge(window, [Use(name, int(minutes), int(at), "s", "c", "p", "m", "cli",
                                                           int(at + minutes) + 1)], [rate], 0).high)
            cost = charged(start)
            if cost > balance:  # 次の回復まで待つ
                period += 1
                start, balance = max(start, period * values["reset_min"]), values["quota"]
                cost = charged(start)  # 開始が変われば倍率も変わり得る
            if cost > balance:
                raise ValueError(f"1週の枠に収まらない作業: {name}")
            balance -= cost
            log.append((name, start, period, cost))
        finish[name] = start + minutes
        free[worker], ci_free = finish[name], finish[name] if ci else ci_free
        count["effort"] += minutes
        events += [("add", f"new-{p['new']}") for p in DATA["paths"] if p["new"] == name]
        for p in group or ():
            removed.add(p["old"])
            events += [("switch", p["old"], p["label"]), ("remove", p["old"])]
    return finish, count, events, log


def guard(events):
    """撤去の順を order.py で段階ごとに判定する。旧経路の外部利用は未確認として扱う。"""
    base = dict(dict.fromkeys(KEYS), needs=[], enables=[], frees=[], restore="旧経路へ戻す")
    rows = {}
    for p in DATA["paths"]:
        rows[p["old"]] = dict(base, id=p["old"], part=p["old"], guarantee=p["label"], removal="replace_then_remove",
                              used_by=[p["label"], "unknown:手順書に無い利用者"], basis="record")
        rows[f"new-{p['new']}"] = dict(base, id=f"new-{p['new']}", part=p["new"], guarantee=p["label"],
                                       removal="keep", used_by=[], basis="assumed")
    return run(rows, {p["old"] for p in DATA["paths"]}, events)


def summarize(order, removal, values, trials):
    results = [simulate(order, removal, values, n) for n in range(trials)]
    horizon = values["reset_min"]
    at = lambda xs, q: sorted(xs)[min(len(xs) - 1, int(q * len(xs)))]
    miles = {**DATA["milestones"], "全完了": list(results[0][0])}
    out = dict(order=order, removal=removal, milestones={})
    for name, ids in miles.items():
        xs = [max(f[i] for i in ids) for f, *_ in results]
        out["milestones"][name] = (at(xs, 0.5), at(xs, 0.9))
    out["unfinished"] = sum(t > horizon for f, *_ in results for t in f.values()) / trials
    out.update({k: sum(c[k] for _, c, *_ in results) / trials for k in results[0][1]})
    checked = guard(results[0][2])
    out.update(guarantee=checked["verdict"], first_missing=checked["first"] or next(iter(checked["held"]), None), assumed=checked["assumed"])
    return out


def compare(values=None, trials=200):
    values = values or {k: v[0] for k, v in ASSUMED.items()}
    rows = [summarize(o, r, values, trials) for o in ORDERS for r in REMOVALS]
    base = rows[0]["milestones"]
    for row in rows:
        row["diff"] = {m: (base[m][0] - v[0], (base[m][0] - v[0]) / base[m][0]) for m, v in row["milestones"].items()}
        names = list(row["diff"])  # その節目から後がすべて短い、最初の節目
        row["payback"] = next((m for n, m in enumerate(names) if all(row["diff"][x][0] > 0 for x in names[n:])),
                              "回収なし")
    return rows


def ranking(rows):
    """全完了の中央値が短い順。必須の保証を損なう案は除く。"""
    return [(r["order"], r["removal"]) for r in sorted(rows, key=lambda r: r["milestones"]["全完了"][0])
            if r["guarantee"] != "不成立"]


def flips(trials=200):
    """仮定を1つずつ低・高にし、首位か現行順・維持との優劣が変わるものを返す。"""
    base_values = {k: v[0] for k, v in ASSUMED.items()}
    key = lambda rows: (ranking(rows)[0], {(r["order"], r["removal"]): r["diff"]["全完了"][0] > 0 for r in rows})
    first, signs = key(compare(base_values, trials))
    found = []
    for name, (_, low, high) in ASSUMED.items():
        for value in (low, high):
            top, other = key(compare(dict(base_values, **{name: value}), trials))
            changed = sum(signs[k] != other[k] for k in signs)
            if top != first or changed:
                found.append((name, value, "×".join(top), changed))
    return found


def report(rows, found):
    lines = ["全て仮定の値による試算。案の採否には使わない。差は「現行順・維持 − その案」の中央値（正なら短い）。",
             "仮定: " + ", ".join(f"{k}={v[0]} [{v[1]}〜{v[2]}]" for k, v in ASSUMED.items()),
             f"固定の仮定: 分 {OVERHEAD}、介入・誤停止1回 {STOP}分、手戻り {REWORK}倍。作業の時間は remaining.json", "",
             "| 案 | 節目 | 中央値 分 | 90% 分 | 差 分 | 差 率 |", "|" + " --- |" * 6]
    for r in rows:
        lines += [f"| {r['order']}×{r['removal']} | {m} | {mid:.0f} | {slow:.0f} | {r['diff'][m][0]:+.0f} | "
                  f"{r['diff'][m][1]:+.0%} |" for m, (mid, slow) in r["milestones"].items()]
    lines += ["", "回収点は、その節目から後がすべて現行順・維持より短くなる最初の節目。未完了は1回目の枠の回復時刻より後に終わる作業数。",
              "", "| 案 | 回収点 | 未完了 | 介入 | 誤停止 | 手戻り | 検査漏れ | 工数 分 | 保証 |", "|" + " --- |" * 9]
    lines += [f"| {r['order']}×{r['removal']} | {r['payback']} | {r['unfinished']:.1f} | {r['intervene']:.1f} | "
              f"{r['false_stop']:.1f} | {r['rework']:.1f} | {r['miss']:.1f} | {r['effort']:.0f} | {r['guarantee']} |"
              for r in rows]
    unlimited = compare({k: v[0] for k, v in ASSUMED.items()} | {"quota": 10**9})
    gap = max(abs(r["milestones"]["全完了"][0] - r["milestones"]["自己適用"][0]) for r in unlimited)
    lines += ["", "注意: 全完了の差は週次枠の回復待ちの影響を含み、案の良さではない。"
              f"枠を実質無制限にすると、自己適用と全完了の中央値の差は最大 {gap:.0f} 分。"]
    lines += ["", "全完了の首位か、現行順・維持との優劣が入れ替わる仮定（1つずつ動かした）:"]
    lines += [f"- {n}={v}: 首位 {t}、優劣が逆になる案 {c}件" for n, v, t, c in found] or ["- 試した範囲では無し"]
    lines += ["", "結論: 保留。" + ("仮定を動かすと順位が入れ替わる。" if found else "値が仮定で、実測していない。"),
              "保証の「保留」の理由: " + str(sorted({r["first_missing"] for r in rows if r["first_missing"]})),
              "仮定に依存する成立（basis=assumed）: " + ", ".join(sorted({i for r in rows for i in r["assumed"]}))]
    return "\n".join(lines)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    print(report(compare(), flips()))
