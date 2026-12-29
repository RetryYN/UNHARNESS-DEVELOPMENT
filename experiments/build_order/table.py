"""事例ファイルから、課題へ返す表の下書きを order.py の判定だけで作る。事例は直さない。

使い方: python table.py [--for21] 事例.json [...]（--for21 は課題へ返す形）
"""
import sys
from collections import Counter
from itertools import combinations

from order import established, externals, guarantees, load, run, survey


def cell(items):
    return "、".join(items).replace("|", "／") or "—"


def remove_one(rows, ident, facts=()):
    """その行だけを今すぐ外した場合の (判定, 最初に欠ける条件か保留の理由)。"""
    result = run(rows, set(rows), [("remove", ident)], facts)
    return result["verdict"], result["first"] or next(iter(result["held"]), "")


def pairs(rows, facts=()):
    """片方ずつなら保証が残り、同時に外すと消える組。撤去区分と利用先は別に見る。"""
    done = established(rows, set(rows), facts)
    held = guarantees(rows, done)
    lost = lambda gone: sorted(held - guarantees(rows, established(rows, set(rows) - gone, facts)))
    alone = [i for i in sorted(done) if not lost({i})]
    return [(a, b, both) for a, b in combinations(alone, 2) if (both := lost({a, b}))]


def findings(rows):
    """行どうしの食い違いと、足りない条件の候補。作成担当が確かめる。"""
    out = []
    same = Counter(row["guarantee"] for row in rows.values())
    for ident, row in rows.items():
        needed = {u for u, other in rows.items() if any(ident in g for g in other["needs"])}
        listed = {u for u in row["used_by"] if u in rows}
        out += [f"{ident}: used_by の {u} は needs にこの行が無い" for u in sorted(listed - needed)]
        out += [f"{ident}: {u} の needs にあるが used_by に無い" for u in sorted(needed - listed)]
        out += [f"{ident}: used_by の {u} は行の id でも unknown: でもない"
                for u in row["used_by"] if u not in rows and not u.startswith("unknown:")]
        if row["removal"] in ("removable", "replace_then_remove") and same[row["guarantee"]] == 1:
            out.append(f"{ident}: 区分は {row['removal']} だが、同じ保証を持つ置換先の行が無い")
    return out


def report(rows):
    facts, present = externals(rows), set(rows)
    done = established(rows, present)
    lines = ["## 機械的に出した表", "", "**事例の全行が在る前提の判定です。過去の順序は示しません。**", "",
             "| 行 | 成立条件（現在の判定） | 次に可能な作業 | 外せる旧依存（今の判定） | 残る保証 | 切戻し |",
             "|" + " --- |" * 6]
    for ident, row in rows.items():
        needs = " または ".join("＋".join(g) for g in row["needs"]) or "条件なし"
        state = "成立" if ident in done else "未確認・未成立"
        frees = [f"{t}（{remove_one(rows, t)[0]}）" if t in rows else f"{t}（説明のみ・未判定）" for t in row["frees"]]
        lines.append(f"| {ident}（{row['basis']}） | {needs}（{state}） | {cell(row['enables'])} | {cell(frees)} | "
                     f"{cell([row['guarantee']])} | {cell([row['restore']])} |")
    lines += ["", "## 一つだけ外した場合", "", "| 行 | 区分 | 判定 | 最初に欠ける条件・保留の理由 | 外部条件が全て成立する場合 |",
              "|" + " --- |" * 5]
    for ident, row in rows.items():
        now, full = remove_one(rows, ident), remove_one(rows, ident, facts)
        lines.append(f"| {ident} | {row['removal']} | {now[0]} | {cell([now[1]] if now[1] else [])} | "
                     f"{'同じ' if now == full else full[0] + ': ' + full[1]} |")
    state = survey(rows, present)
    lines += ["", "## 同時に外すと保証が消える組", ""]
    lines += [f"- {a} ＋ {b}: {cell(lost)}" for a, b, lost in pairs(rows)] or ["- 無し"]
    lines += ["", "## 根拠の区分", "",
              "行の件数: " + "、".join(f"{k} {v}" for k, v in sorted(Counter(r["basis"] for r in rows.values()).items())),
              f"- assumed に頼った成立: {cell(state['assumed'])}",
              f"- basis が unknown: {cell(sorted(i for i, r in rows.items() if r['basis'] == 'unknown'))}",
              f"- 成立を数えていない行: {cell(state['unconfirmed'])}",
              f"- 未確認の外部条件: {cell(sorted(facts))}",
              f"- 利用先が未確認: {cell(sorted(i for i, r in rows.items() if any(u.startswith('unknown:') for u in r['used_by'])))}",
              "", "## 部品間の循環", ""]
    lines += [f"- {' ↔ '.join(c)}" for c in state["cycles"]] or ["- 無し"]
    lines += ["", "## 入力の食い違い・不足の候補（直していない）", ""]
    lines += [f"- {f}" for f in findings(rows)] or ["- 無し"]
    return "\n".join(lines)


def removal_order(rows, present):
    """keep・unknown 以外の行を、成立するものから1つずつ外せるだけ外した順。"""
    present, order = set(present), []
    while True:
        for ident in [i for i in rows if i in present and rows[i]["removal"] not in ("keep", "unknown")]:
            result = run(rows, present, [("remove", ident)])
            if result["verdict"] == "成立":
                present, order = result["present"], [*order, ident]
                break
        else:
            return order


def split(rows):
    """単独撤去の判定を、確定の行だけで決まるものと、assumed・unknown・保留が入るものに分ける。"""
    assumed = {i for i, row in rows.items() if row["basis"] == "assumed"}
    sure, unsure = [], []
    for ident, row in rows.items():
        verdict, why = remove_one(rows, ident)
        same = ident not in assumed and run(rows, set(rows) - assumed, [("remove", ident)])["verdict"] == verdict
        firm = row["basis"] in ("measured", "record") and verdict != "保留" and same
        (sure if firm else unsure).append((ident, row["removal"], verdict, why))
    return sure, unsure


def for21(rows):
    """課題へ返す形。保証（版と入口ごと）にまとめる。"""
    groups = {}
    for ident, row in rows.items():
        groups.setdefault((row["guarantee"], row["version"], row["entry"]), []).append(ident)
    lines = ["| 残す保証 | 最小の部品と証拠 | 次に可能な作業 | 外せる旧依存（今の判定） | "
             "先に切り離す利用先・代替が必要な箇所 | 失効時に戻す処理 |", "|" + " --- |" * 6]
    for (guarantee, _, _), ids in groups.items():
        parts, cuts, frees = [], [], []
        for ident in ids:
            row = rows[ident]
            needs = " または ".join("＋".join(g) for g in row["needs"]) or "なし"
            proof = "証拠なし"
            if row["evidence"]:
                source = row["evidence"][0]
                proof = f"`{source}`" if source.startswith("synthetic:") else f"[証拠]({source})"
            parts.append(f"{ident}（{row['basis']}・{row['removal']}。条件: {needs}。{proof}）")
            frees += [f"{t}（{remove_one(rows, t)[0]}）" if t in rows else f"{t}（説明のみ・未判定）"
                      for t in row["frees"]]
            if row["used_by"]:
                cuts.append(f"{ident} の利用先: {cell(row['used_by'])}")
            if row["removal"] == "replace_then_remove":
                others = [i for i in ids if i != ident]
                cuts.append(f"{ident} の代わり: {cell(others) if others else '同じ版と入口の行は無い'}")
        lines.append(f"| {cell([guarantee])} | {'<br>'.join(parts)} | "
                     f"{cell(sorted({w for i in ids for w in rows[i]['enables']}))} | {cell(frees)} | "
                     f"{'<br>'.join(cuts) or '—'} | {cell(sorted({rows[i]['restore'] for i in ids}))} |")
    assumed = {i for i, row in rows.items() if row["basis"] == "assumed"}
    lines += ["", "**単独撤去の判定**（区分が keep の行は区分どおり不成立なので省きます）"]
    for title, found in zip(("確定の行（measured・record）だけで決まる", "assumed・unknown・保留が入る"), split(rows)):
        lines += ["", f"{title}:", ""]
        full = {i: remove_one(rows, i, externals(rows))[0] for i, *_ in found}
        lines += [f"- {i}（{kind}）: {verdict}。{why or '欠ける条件なし'}"
                  + (f"（未観測の外部条件が全て成立すれば{full[i]}）" if full[i] != verdict else "")
                  for i, kind, verdict, why in found if kind != "keep"] or ["- 無し"]
    lines += ["", "**続けて外せる順**（keep・unknown 以外を、成立する順に1つずつ）", "",
              f"- 全行: {' → '.join(removal_order(rows, set(rows))) or '無し'}",
              f"- assumed の行を除く: {' → '.join(removal_order(rows, set(rows) - assumed)) or '無し'}",
              "", "**同時に外すと保証が消える組**", ""]
    lines += [f"- {a} ＋ {b}" for a, b, _ in pairs(rows)] or ["- 無し"]
    lines += ["", "**入力の食い違い・不足の候補**（直していない。上の利用先の欄は事例の used_by のまま）", ""]
    lines += [f"- {f}" for f in findings(rows)] or ["- 無し"]
    return "\n".join(lines)


NAMES = dict(governance="ガバナンス", systemize="システム化", ci="CI強化")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    paths = [a for a in sys.argv[1:] if a != "--for21"]
    render = report if len(paths) == len(sys.argv) - 1 else for21
    for path in paths:
        name = path.replace(chr(92), "/").rsplit("/", 1)[-1]
        stem = name.rsplit(".", 1)[0]
        title = f"# {name}" if render is report else f"### {NAMES.get(stem, stem)}"
        print(f"{title}\n\n{render(load([path]))}\n")
    if len(paths) > 1:
        load(paths)  # ファイルをまたぐ id の重複と未定義の参照を調べる
