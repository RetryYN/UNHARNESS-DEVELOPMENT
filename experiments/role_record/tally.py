"""Tally past reviews by author and reviewer lineage from the fixed record. No network, no new scoring."""
import argparse
import copy
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from statistics import median

HERE = Path(__file__).parent
UNKNOWN, JOINT = "不明", "共同"
SIZES = (("小（200行以下）", 200), ("中（201〜1000行）", 1000), ("大（1001行以上）", float("inf")))
LEVELS = dict(C="Critical", H="High", M="Medium", L="Low")
RETURNS = ["差戻し", *LEVELS.values(), "重大度の記載なし", "1回の指摘数"]


def load():
    """Attach the pre-review flag and the time that the lead time record holds for each verdict."""
    data = json.loads((HERE / "reviews.json").read_text(encoding="utf-8"))
    records = json.loads((HERE.parent / "lead_time" / "records.json").read_text(encoding="utf-8"))
    known = {p["n"]: p["verdicts"] for p in records["prs"]}
    for p in data["prs"]:
        rows = iter(known.get(p["n"], ()))
        for v in p["verdicts"]:
            if v["added_at"]:
                v.update(pre=False, at=v["added_at"])
                continue
            r = next(rows, None)
            if r is None or (r["version"], r["result"]) != (v["version"], v["result"]):
                raise ValueError(f"#{p['n']} {v['version'][:7]} does not match the lead time record")
            v.update(pre=r["pre"], at=r["github"])
        if next(rows, None):
            raise ValueError(f"#{p['n']} misses a verdict of the lead time record")
    return data


def lineage(names):
    return UNKNOWN if not names else names[0] if len(names) == 1 else JOINT


def size(p):
    return next(name for name, top in SIZES if p["lines"] <= top)


def reviewers(v):
    return [r["by"] or UNKNOWN for r in v["reviews"]]


def formal(p):
    return [v for v in p["verdicts"] if not v["pre"]]


def stands(rows, i):
    """A pass counts only while no later verdict returns or withdraws the same version."""
    return rows[i]["result"] == "P" and all(
        v["result"] == "P" for v in rows[i + 1:] if v["version"] == rows[i]["version"])


def rework(p):
    """Verdicts after the first return or withdrawal up to the next standing pass. The count is None while it is open."""
    rows = formal(p)
    start = next((i for i, v in enumerate(rows) if v["result"] != "P"), None)
    if start is None:
        return None
    end = next((i for i in range(start + 1, len(rows)) if stands(rows, i)), None)
    count = None if end is None else sum(v["result"] != "V" for v in rows[start + 1:end + 1])
    return dict(author=lineage(rows[start]["authors"]), count=count)


def first(prs, group):
    """First formal verdict per PR: passes, passes that did not stand, and PRs with a verdict."""
    out = {}
    for p in prs:
        rows = formal(p)
        for name in group(rows[0]) if rows else ():
            n = out.setdefault(name, Counter())
            n["all"] += 1
            n["pass"] += rows[0]["result"] == "P"
            n["undone"] += rows[0]["result"] == "P" and not stands(rows, 0)
    return out


def whole(v):
    """One verdict as one entry. `same` lists the lighter copy of each finding that the record says two reviewers share."""
    severity, kinds = {}, [k for r in v["reviews"] for k in r["kinds"]]
    for k in LEVELS:
        stated = [r["severity"][k] for r in v["reviews"] if r["severity"][k] is not None]
        severity[k] = sum(stated) if stated else None
    for level, kind in v.get("same", ()):
        severity[level] -= 1
        kinds.remove([level, kind])
    return [dict(severity=severity, kinds=kinds)]


def each(v):
    return v["reviews"]


def returns(prs, group, entries=whole):
    """Findings in returns. A severity that the record does not state stays unknown, never zero."""
    out = {}
    for p in prs:
        for v in p["verdicts"]:
            for r in entries(v) if v["result"] == "F" else ():
                n = out.setdefault(group(v, r), dict(rounds=0, silent=0, pre=0, severity=Counter(), sizes=[],
                                                     kinds=Counter()))
                stated = [x for x in r["severity"].values() if x is not None]
                n["rounds"] += 1
                n["pre"] += v["pre"]
                n["silent"] += not stated
                n["severity"].update({k: x for k, x in r["severity"].items() if x})
                n["kinds"].update(kind for _, kind in r["kinds"])
                if stated:
                    n["sizes"].append(sum(stated))
    return out


def written(v, r):
    return lineage(v["authors"])


def found(v, r):
    return r["by"] or UNKNOWN


def spread(values):
    return f"{median(values):g}（{min(values)}〜{max(values)}、{len(values)}件）" if values else "0件"


def share(n):
    return f"{n['pass']}/{n['all']}（{n['pass'] / n['all']:.0%}）" if n and n["all"] else "—"


def grid(head, rows):
    return "\n".join("| " + " | ".join(map(str, r)) + " |" for r in [head, ["---"] * len(head), *rows])


def order(names):
    return sorted(names, key=["Claude", "Codex", "AG", JOINT, UNKNOWN].index)


def returned(n):
    if not n:
        return [0] * (len(RETURNS) - 1) + ["0件"]
    pre = f"（うち事前{n['pre']}）" if n["pre"] else ""
    return [f"{n['rounds']}{pre}", *[n["severity"][k] for k in LEVELS], n["silent"], spread(n["sizes"])]


def authors(data):
    passed = first(data["prs"], lambda v: [lineage(v["authors"])])
    sent, loops = returns(data["prs"], written), [r for r in map(rework, data["prs"]) if r]
    rows = []
    for name in order({*passed, *sent}):
        mine = [r["count"] for r in loops if r["author"] == name]
        rows.append([name, share(passed.get(name)), passed.get(name, Counter())["undone"], *returned(sent.get(name)),
                     spread([c for c in mine if c is not None]), mine.count(None)])
    return grid(["作成系列", "初回合格", "うち後で取消し・差戻し", *RETURNS, "合格までの再査読", "未完"], rows)


def judged(data):
    passed, sent = first(data["prs"], reviewers), returns(data["prs"], found, each)
    passes = Counter(n for p in data["prs"] for v in p["verdicts"] if v["result"] == "P" for n in reviewers(v))
    late, early = (Counter(n for m in data["misses"] if m["basis"].startswith("査読前") == flag
                           for n in m["missed_by"]) for flag in (False, True))
    wrong, lowered = (Counter(r["by"] for r in data[k]) for k in ("rejected", "downgraded"))
    return grid(["査読系列", "初回合格", *RETURNS, "合格の判定", "合格後に分かった見逃し", "査読前の点検の見落とし",
                 "不採用の指摘", "重大度の引下げ"],
                [[n, share(passed.get(n)), *returned(sent.get(n)), passes[n], late[n], early[n], wrong[n], lowered[n]]
                 for n in order({*passed, *sent, *passes, *late, *early})])


def pairs(data):
    rows = first(data["prs"], lambda v: [(lineage(v["authors"]), n) for n in reviewers(v)])
    left, right = order({a for a, _ in rows}), order({b for _, b in rows})
    return grid(["作成＼査読", *right], [[a, *[share(rows.get((a, b))) for b in right]] for a in left])


def kinds(data):
    """Kinds of findings in returns, by who wrote the version and by who found them."""
    made, seen = returns(data["prs"], written), returns(data["prs"], found, each)
    missed = Counter(k for m in data["misses"] for k in m["kinds"])
    left, right = order(made), order(seen)
    return grid(["種類", *["作成 " + n for n in left], *["査読 " + n for n in right], "見逃し"],
                [[name, *[made[n]["kinds"][int(k)] for n in left], *[seen[n]["kinds"][int(k)] for n in right],
                  missed[int(k)]] for k, name in data["kinds"].items()])


def splits(data):
    rows = []
    for title, key in (("工程", lambda p: p["stage"]), ("技術領域", lambda p: p["area"]),
                       ("言語", lambda p: p["language"]), ("大きさ", size)):
        for name in [n for n, _ in SIZES] if key is size else dict.fromkeys(map(key, data["prs"])):
            part = [p for p in data["prs"] if key(p) == name]
            passed = first(part, lambda v: [lineage(v["authors"])])
            sent = returns(part, lambda v, r: name).get(name)
            rows.append([f"{title}: {name}", len(part), share(sum(passed.values(), Counter())),
                         *[share(passed.get(n)) for n in ("Claude", "Codex", JOINT, UNKNOWN)],
                         *([sent["rounds"], sent["severity"]["H"], sent["severity"]["M"]] if sent else [0] * 3)])
    return grid(["区分", "PR", "初回合格", "作成 Claude", "作成 Codex", "作成 共同", "作成 不明",
                 "差戻し", "High", "Medium"], rows)


def misses(data):
    return grid(["PR", "版", "見逃した系列", "見つけた側", "記録上の根拠", "種類"],
                [[f"#{m['pr']}", f"`{m['version']}`", "・".join(m["missed_by"]), m["found_by"], m["basis"],
                  "、".join(data["kinds"][str(k)] for k in dict.fromkeys(m["kinds"]))] for m in data["misses"]])


def environment(data):
    return grid(["PR", "環境の失敗"], [[f"#{e['pr']}", e["note"]] for e in data["environment"]])


def recount(data, d):
    """Apply the other reading of one doubtful case to its own PR. Two PRs can hold the same version."""
    data, patch = copy.deepcopy(data), d["patch"]
    for p in data["prs"]:
        if p["n"] != d["pr"]:
            continue
        if "drop" in patch:
            version, result = patch["drop"]
            p["verdicts"] = [v for v in p["verdicts"]
                             if not (v["version"].startswith(version) and v["result"] == result)]
        if "add" in patch:
            side, version, new = patch["add"]
            i = next(i for i, v in enumerate(p["verdicts"]) if v["version"].startswith(version))
            near = p["verdicts"][i]
            review = dict(by=new.get("by"), severity={k: new.get("severity", {}).get(k) for k in LEVELS},
                          kinds=new.get("kinds", []))
            p["verdicts"].insert(i + (side == "after"), dict(
                version=new.get("version", near["version"]), result=new["result"], pre=False, at=None,
                authors=new.get("authors", near["authors"]), reviews=[review]))
        active = False
        for v in p["verdicts"]:
            if "authors" in patch:
                start, names = patch["authors"]
                active = active or v["version"].startswith(start)
                if "until" in patch and v["version"].startswith(patch["until"]):
                    break
                if active:
                    v["authors"] = names
            if "by" in patch and v["version"].startswith(patch["by"][0]):
                v["reviews"][0]["by"] = patch["by"][1]
            if "result" in patch and v["version"].startswith(patch["result"][0]):
                v["result"] = patch["result"][1]
            if "same" in patch and v["version"].startswith(patch["same"][0]):
                v["same"] = [patch["same"][1]]
    if "miss" in patch:
        data["misses"].append(dict(pr=d["pr"], version=patch["miss"][1], missed_by=[patch["miss"][0]], basis="", kinds=[]))
    if "unmiss" in patch:
        data["misses"] = [m for m in data["misses"] if (m["pr"], m["version"]) != (d["pr"], patch["unmiss"])]
    if "rejected" in patch:
        data["rejected"].append(dict(by=patch["rejected"]))
    return data


def cells(data):
    out = {}
    for make in (authors, judged):
        head, _, *rows = [[c.strip() for c in line.strip("|").split("|")] for line in make(data).splitlines()]
        out.update({(head[0], r[0], h): c for r in rows for h, c in zip(head[1:], r[1:])})
    return out


def doubts(data):
    before, rows = cells(data), []
    for d in data["doubts"]:
        after = cells(recount(data, d)) if d["patch"] else before
        moved = [f"{a} {b} {h}: {before.get((a, b, h), '—')} → {after.get((a, b, h), '—')}"
                 for a, b, h in dict.fromkeys([*before, *after]) if before.get((a, b, h)) != after.get((a, b, h))]
        text = "<br>".join(moved) or ("変化なし" if d["patch"] else "種類・重大度の読みだけの違い。合格率と回数は同じ")
        rows.append([f"#{d['pr']}", d["note"], text])
    return grid(["PR", "迷った点と採った数え方", "別の数え方での変化"], rows)


def cases(data):
    """What this record can hand to benchmarks.Trial and Evidence. None marks a value nobody measured."""
    out = []
    for p in data["prs"]:
        rows = formal(p)
        if not rows:
            continue
        last, who = rows[-1], [r["by"] for r in rows[-1]["reviews"]]
        out.append(dict(case=f"PR-{p['n']}", stage=p["stage"], correct=stands(rows, len(rows) - 1) or None,
                        elapsed_ms=None, usage=None, redos=len({v["version"] for v in rows if v["result"] != "P"}),
                        independent=bool(who and last["authors"]) and None not in who
                        and not set(who) & set(last["authors"]),
                        judged_at=last["at"] and int(datetime.fromisoformat(last["at"]).timestamp()),
                        lineage=lineage(last["authors"]), actual_model=None))
    return out


def summary(data):
    prs, ready = data["prs"], cases(data)
    every = [(p, v) for p in prs for v in p["verdicts"]]
    own = [f"#{p['n']} `{v['version'][:7]}`" for p, v in every if set(reviewers(v)) & set(v["authors"])]
    results = Counter(v["result"] for _, v in every)
    return grid(["項目", "数"], [
        ["PR（うち正式な判定なし）", f"{len(prs)}（{sum(not formal(p) for p in prs)}）"],
        ["判定（合格／差戻し／合格の取消し）", f"{len(every)}（{results['P']}／{results['F']}／{results['V']}）"],
        ["初回合格", share(first(prs, lambda v: ["all"])["all"])],
        ["作成に加わった系列も査読した判定", "、".join(own) or 0],
        ["採点の入力に一部を渡せるPR（合格が確定／最後の判定の独立を確認／判定時刻あり）",
         f"{len(ready)}（{sum(c['correct'] is True for c in ready)}／{sum(c['independent'] for c in ready)}"
         f"／{sum(c['judged_at'] is not None for c in ready)}）"]])


TABLES = dict(summary=summary, authors=authors, reviewers=judged, pairs=pairs, kinds=kinds, splits=splits,
              misses=misses, environment=environment, doubts=doubts)


def render(text, data):
    for name, make in TABLES.items():
        text, n = re.subn(rf"(<!-- {name} -->\n).*?(<!-- /{name} -->)",
                          lambda m: m[1] + "\n" + make(data) + "\n\n" + m[2], text, flags=re.S)
        if n != 1:
            raise ValueError(f"README.md needs one {name} table")
    return text


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", action="store_true", help="print the values benchmarks.Trial could take")
    parser.add_argument("--write", action="store_true", help="refresh the tables in README.md")
    args = parser.parse_args()
    data, readme = load(), HERE / "README.md"
    if args.cases:
        for row in cases(data):
            print(json.dumps(row, ensure_ascii=False))
    elif args.write:
        text = render(readme.read_text(encoding="utf-8"), data)
        readme.write_text(text, encoding="utf-8", newline="\n")
    else:
        for name, make in TABLES.items():
            print(f"\n## {name}\n\n{make(data)}")


if __name__ == "__main__":
    main()
