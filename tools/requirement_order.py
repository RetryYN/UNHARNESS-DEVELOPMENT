"""Read the priorities in ROADMAP.md and join them to the existing design. No scheduling."""
import argparse
import json
import re
from pathlib import Path

import design_views as views
from design_views import require
from process_plan import compile_plan

START = "<!-- requirement-order:start -->"
END = "<!-- requirement-order:end -->"
COLUMNS = ("機能", "定義", "実装", "判断期限", "実装・確認先", "決めること", "遅らせた場合の損失", "判断に使う証拠")
PHASES = range(1, 5)
PHASE_HEADING = "## 再編した機能を試す順序"


def read_order(document):
    require(document.count(START) == document.count(END) == 1, "要件優先表の区切りを確認してください")
    block, end, _ = document.split(START)[1].partition(END)
    lines = block.strip().splitlines()
    require(end and len(lines) >= 3, "要件優先表が空か、区切りが逆です")

    def cells(line):
        require(line.startswith("|") and line.endswith("|"), f"表の行を確認してください {line}")
        parts = tuple(v.strip() for v in line[1:-1].split("|"))
        require(len(parts) == len(COLUMNS) and all(parts), f"列の過不足または空欄 {line}")
        return parts

    require(cells(lines[0]) == COLUMNS and all(re.fullmatch(r":?-{3,}:?", c) for c in cells(lines[1])),
            "要件優先表の見出しが不正です")
    priorities = {}
    for line in lines[2:]:
        key, define, build, moment, route, question, risk, check = cells(line)
        require(key not in priorities, f"{key} の重複")
        require(all(re.fullmatch(r"P[0-4]", p) for p in (define, build)), f"{key} の優先度が不正です")
        priorities[key] = dict(define=int(define[1]), build=int(build[1]), moment=moment, route=route,
                               question=question, risk=risk, check=check)
    return priorities


def phase_members(document, features, phase):
    """Check the roadmap's assembly order without changing the scheduling graph."""
    require(phase in PHASES, f"開発段階が不正です {phase}")
    lines = document.splitlines()
    require(lines.count(PHASE_HEADING) == 1, "開発段階の見出しを確認してください")
    assigned = {}
    previous = 0
    for line in lines[lines.index(PHASE_HEADING) + 1:]:
        if line.startswith("## "):
            break
        if not line.startswith("|") or line in ("| 段階 | 確かめること | 機能 |", "| --- | --- | --- |"):
            continue
        cells = [v.strip() for v in line.strip("|").split("|")]
        require(len(cells) == 3 and all(cells) and cells[0].isdigit(), f"開発段階の行を確認してください {line}")
        number = int(cells[0])
        require(number in PHASES and previous <= number <= previous + 1, f"開発段階の順序が不正です {number}")
        previous = number
        for key in cells[2].split("・"):
            require(key in features, f"開発段階の機能が未定義です {key}")
            require(key not in assigned, f"開発段階で {key} が重複しています")
            missing = set(features[key]["depends_on"]) - assigned.keys()
            require(not missing, f"{key} より先に依存先を配置してください {sorted(missing)}")
            assigned[key] = number
    require(previous == PHASES[-1], "開発段階が不足しています")
    require(assigned.keys() == features.keys(), f"開発段階に未掲載 {sorted(features.keys() - assigned.keys())}")
    return {key for key, number in assigned.items() if number == phase}


def downstream(features):
    """Declared feature dependencies only. Shared interfaces need separate examination."""
    follows = {key: set() for key in features}
    for key, item in features.items():
        for parent in item["depends_on"]:
            follows[parent].add(key)
    for key in follows:
        seen, pending = set(), [key]
        while pending:
            new = follows[pending.pop()] - seen
            seen.update(new)
            pending.extend(new)
        yield key, sorted(seen)


def report(document, data, *, order="define", focus=(), project=None, phase=None, design_dir=None):
    priority = read_order(document)
    if design_dir is None:
        views.validate(data)
    else:
        views.validate(data, design_dir=design_dir)
    features = {item["id"]: item for item in data["changes"]}
    require(priority.keys() == features.keys(),
            f"表に未掲載 {sorted(features.keys() - priority.keys())} / 未定義 {sorted(priority.keys() - features.keys())}")
    impact = dict(downstream(features))
    wanted = phase_members(document, features, phase) if phase is not None else set()
    if project is not None:
        plan = compile_plan(project)
        require(plan["features"], "対象の機能がない計画です")
        wanted.update(plan["features"])
    for term in focus:
        matched = {k for k, f in features.items()
                   if term in (k, f["source"], f["need"]) or any(c["id"] == term for c in f["cases"])}
        require(matched, f"未登録の番号 {term}")
        wanted.update(matched)
    result = []
    for key in sorted(priority, key=lambda k: priority[k][order]):
        if wanted and key not in wanted:
            continue
        f = features[key]
        row = {field: f[field] for field in ("id", "source", "title", "need", "actor", "depends_on")}
        row.update(priority[key], impact=impact[key])
        row["cases"] = [{k: case[k] for k in ("id", "title", "stage", "quality", "system", "operations")}
                        for case in f["cases"]]
        if project is not None:
            row["scope"] = plan["features"][key]["scope"]
        result.append(row)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--order", choices=("define", "build"), default="define")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--phase", type=int, choices=PHASES, help="主に検証する開発段階で絞り込みます")
    mode.add_argument("--focus", action="append", metavar="R/UH/F/AT")
    mode.add_argument("--plan", type=Path, help="既存の工程計画の入力ファイル。依存先も含めて表示します")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        rows = report((views.ROOT / "ROADMAP.md").read_text(encoding="utf-8"), views.load(),
                      order=args.order, focus=args.focus or (), phase=args.phase,
                      project=views.read(args.plan) if args.plan else None)
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return
    print(f"{len(rows)}件の計画案。着手可否・受領・合否は判定しません。")
    for r in rows:
        print(f"{r['id']} {r['title']}  定義P{r['define']}（{r['moment']}） 実装P{r['build']}（{r['route']}）")
        print(f"  問い  {r['question']} / 先送りの影響  {r['risk']}")
        print(f"  照合  {r['check']}")
        print("  対応  " + "・".join([r["need"], r["source"], *(c["id"] for c in r["cases"])]))
        print("  直接依存  " + "、".join(r["depends_on"] or ["記載なし"]) +
              " / 影響候補  " + "、".join(r["impact"] or ["記載なし"]))


if __name__ == "__main__":
    main()
