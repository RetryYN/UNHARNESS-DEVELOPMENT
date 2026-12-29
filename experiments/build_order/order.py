"""成立・失効・撤去のたびに、保証・着手できる作業・外せる旧依存を再計算する。

入力の記述上の関係だけを判定する。実物の参照、実行時の互換性、所要時間は調べない。
使い方: python order.py 事例.json [...]
"""
import json
import sys
from itertools import combinations
from pathlib import Path

KEYS = ("id part version entry guarantee needs evidence introduced shipped first_used enables "
        "frees used_by lost_when restore removal counterexample maps_to basis").split()
REMOVALS = ("keep", "simplify", "merge", "replace_then_remove", "removable", "unknown")


def load(paths):
    rows = {}
    for path in paths:
        for row in json.loads(Path(path).read_text(encoding="utf-8"))["rows"]:
            missing = [key for key in KEYS if key not in row]
            if missing or row["id"] in rows or row["removal"] not in REMOVALS:
                raise ValueError(f"行が不正: {row.get('id')} {missing}")
            rows[row["id"]] = row
    for row in rows.values():
        for ref in (ref for group in row["needs"] for ref in group):
            if ref not in rows and not ref.startswith("ext:"):
                raise ValueError(f"未定義の条件: {row['id']} -> {ref}")
    return rows


def established(rows, present, facts=(), unsure=False):
    """条件が下から順に揃う行だけを返す。循環は自分を根拠にできず、basis=unknown は unsure の時だけ数える。"""
    done = set()
    while True:
        more = {i for i in present - done if (unsure or rows[i]["basis"] != "unknown") and (
            not rows[i]["needs"] or any(set(g) <= done | set(facts) for g in rows[i]["needs"]))}
        if not more:
            return done
        done |= more


def cycles(rows, present):
    """在る行の needs を部品間の参照とみなし、互いに到達できる部品の組を返す。"""
    edges = {}
    for i in present:
        edges.setdefault(rows[i]["part"], set()).update(
            rows[r]["part"] for g in rows[i]["needs"] for r in g if r in present)

    def reach(part, seen):
        for nxt in edges.get(part, set()) - seen:
            seen.add(nxt)
            reach(nxt, seen)
        return seen

    found = {tuple(sorted(q for q in reach(p, set()) if p in reach(q, set()))) for p in edges}
    return sorted(group for group in found if len(group) > 1)


def externals(rows):
    return {r for row in rows.values() for g in row["needs"] for r in g if r.startswith("ext:")}


def guarantees(rows, ids):
    """同じ文言でも、対象版か入口が違えば別の保証として数える。"""
    return {f'{rows[i]["guarantee"]}（{rows[i]["version"]}／{rows[i]["entry"]}）' for i in ids}


def assumptions(rows, ids):
    """成立に数えた行のうち、仮定にすぎないもの。"""
    return {i for i in ids if rows[i]["basis"] == "assumed"}


def step(rows, present, switched, event, facts=()):
    """1操作を適用する。event は (add|remove|lapse, id) か (switch, id, 利用先)。"""
    kind, target = event[:2]
    before = established(rows, present, facts)
    after_present = present | {target} if kind == "add" else present - {target} if kind != "switch" else present
    after = established(rows, after_present, facts)
    broken, held = [], []
    if kind in ("remove", "switch") and target not in before:  # 無い物は撤去も切替もできない
        # 根拠や外部条件を観測していないだけなら、無いとは断定しない
        if target in established(rows, present, set(facts) | externals(rows), unsure=True):
            held.append(f"対象の成立が未確認: {target}")
        else:
            broken.append(f"対象が成立していない: {target}")
    if kind == "add" and target not in after:
        unmet = [[r for r in g if r not in after and r not in facts] for g in rows[target]["needs"]]
        broken.append(f"条件不足: {target} {unmet or 'basis=unknown'}")
    if kind == "remove" and rows[target]["removal"] in ("keep", "unknown"):
        (broken if rows[target]["removal"] == "keep" else held).append(f"撤去区分が{rows[target]['removal']}: {target}")
    broken += [f"保証の喪失: {g}" for g in sorted(guarantees(rows, before) - guarantees(rows, after))]
    # 成立未確認の行を外す場合も、利用先は確かめる
    for gone in sorted((before - after) | (present - after_present)):
        for user in rows[gone]["used_by"]:
            if user.startswith("unknown:"):  # だれかを特定できないので、切替の記録では解消しない
                held.append(f"利用先が未確認: {user[8:]} -> {gone}")
            elif (gone, user) in switched:
                continue
            elif user not in rows:
                broken.append(f"利用先が未切替: {user} -> {gone}")
            elif user in after_present and not (user in after and any(gone in g for g in rows[user]["needs"])):
                broken.append(f"利用先が切れる: {user} -> {gone}")
    restore = [rows[i]["restore"] for i in sorted(before - after)] if kind == "lapse" else []
    # 起こせない操作と成立していない切替は、状態を進めない。起きて保証が減る結果はそのまま反映する
    if kind == "switch" and target in before:
        switched = switched | {(target, event[2])}
    happens = kind == "lapse" or (target in after if kind == "add" else
                                  target in before and rows[target]["removal"] != "keep")
    return (after_present if happens else present), switched, dict(event=event, broken=broken, held=held,
                                                                  restore=restore)


def run(rows, present, events, facts=(), switched=(), prior=None):
    """途中の各段階を判定する。最初に欠ける条件は first、前後だけの対照は endpoint。

    各段階の opened・freed・closed は、新たに着手できる、外せる、使えなくなる後続の差分。
    switched は前の run の結果を渡すと、切替の状態を引き継ぐ。
    次の区間の成立は、全工程の成立を意味しない。通しの判定は全部のイベントを1回で渡す。区間を分ける時は
    前の結果を prior に渡すと、前の不成立と保留を引き継ぐ（endpoint と steps はこの区間だけ）。
    """
    start, now, switched, steps = set(present), set(present), set(switched), []
    planned = set(present)  # 対照の「前後だけ」は、起こせたかを見ず全操作を当てた状態で採点する
    view = survey(rows, now, facts, switched)
    relied = set(view["assumed"])
    for event in events:
        old, was = view, established(rows, now, facts)
        now, switched, result = step(rows, now, switched, event, facts)
        if event[0] != "switch":
            planned = planned | {event[1]} if event[0] == "add" else planned - {event[1]}
        view, done = survey(rows, now, facts, switched), established(rows, now, facts)
        ahead, behind = ({*v["ready"], *v["startable"]} for v in (view, old))
        relied |= set(view["assumed"])
        steps.append(dict(result, cycles=view["cycles"], assumed=view["assumed"],
                          opened=sorted(ahead - behind - {event[1]}),
                          freed=sorted(set(view["removable"]) - set(old["removable"])),
                          closed=sorted((behind - ahead - done) | (was - done - {event[1]}))))
    first = (prior or {}).get("first") or next((s["broken"][0] for s in steps if s["broken"]), None)
    held = [*(prior or {}).get("held", ()), *(h for s in steps for h in s["held"])]
    lost = guarantees(rows, established(rows, start, facts)) - guarantees(rows, established(rows, planned, facts))
    return dict(verdict="不成立" if first else "保留" if held else "成立", first=first, held=held,
                endpoint="不成立" if lost else "成立", steps=steps, present=now, switched=switched,
                assumed=sorted(relied))


def survey(rows, present, facts=(), switched=()):
    done = established(rows, present, facts)
    safe = lambda i: not any(step(rows, present, set(switched), ("remove", i), facts)[2][k] for k in ("broken", "held"))

    def together(a, b):
        left = established(rows, present - {a, b}, facts)
        return sorted(guarantees(rows, done) - guarantees(rows, left))

    alone = [i for i in sorted(done) if safe(i)]
    freed = {t for i in done for t in rows[i]["frees"]}
    return dict(
        guarantees=sorted(guarantees(rows, done)),
        startable=sorted({w for i in done for w in rows[i]["enables"]}),
        ready=sorted(i for i in set(rows) - present if i in established(rows, present | {i}, facts)),
        removable=sorted(t for t in freed if t in done and safe(t)),
        claimed=sorted(t for t in freed if t not in rows),
        pairs=[(a, b, lost) for a, b in combinations(alone, 2) if (lost := together(a, b))],
        cycles=cycles(rows, present),
        unconfirmed=sorted(i for i in present - done),
        assumed=sorted(assumptions(rows, done)))


if __name__ == "__main__":
    loaded = load(sys.argv[1:])
    print(json.dumps(survey(loaded, set(loaded)), ensure_ascii=False, indent=2))  # 全行が在る状態を調べる
