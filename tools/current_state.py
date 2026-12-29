"""Render what each open PR waits for from issue_intake.py output, and the planned edit of #1.

    python -B tools/issue_intake.py policy.json --report report.json > intake.json
    gh issue view 1 --json body,updatedAt > issue.json
    python -B tools/current_state.py intake.json --issue issue.json

Prints text only. Nothing is written to GitHub. Whatever the record lacks is shown as unknown.
"""
import argparse
from datetime import datetime, timedelta, timezone
import difflib
import json
from pathlib import Path
import sys

UNKNOWN = "不明"
BEGIN, END = "<!-- unharness:current -->", "<!-- /unharness:current -->"
HAND = ("- **今の状態**", "- **待ちの理由と次の担当**")
KINDS = {"candidate": "個別候補", "source": "取込み元", "proposal": "提案"}
REVIEWS = {"pass": "合格", "reject": "差戻し", "rejected": "差戻し", "withdrawn": "撤回", "missing": "合格なし",
           "writers_unknown": "作成系列不明"}


# Checks that do not stand in the way, as issue_intake.py counts them.
PASSING = {"passed", "not_in_workflow", "not_triggered", "wrong_environment"}


def cell(value):
    text = " ".join(str(value).split()) if value not in (None, "", "未確認") else UNKNOWN
    return text.replace("\\", "\\\\").replace("&", "&amp;").replace("<", "&lt;").replace("|", "\\|").replace("@", "&#64;")


def moment(ms):
    if type(ms) is not int or ms <= 0:
        return UNKNOWN
    return datetime.fromtimestamp(ms / 1000, timezone(timedelta(hours=9))).strftime("%Y-%m-%d %H:%M JST")


def ready(row, complete):
    """Every condition for showing a pull request as ready, in one place. Anything missing fails it."""
    ci = row.get("ci")
    return (complete and row.get("ready") is True and row.get("kind") == "candidate" and row.get("review") == "pass"
            and row.get("checked") is True and row.get("draft") is False and row.get("route") == "direct"
            and row.get("in_main") is False and row.get("hold") is None
            and isinstance(ci, dict) and bool(ci) and ci.keys() <= PASSING)


def line(row, complete):
    kind = KINDS.get(row.get("kind"), UNKNOWN)
    review = REVIEWS.get(row.get("review"), UNKNOWN)
    if row.get("kind") == "source":
        kind += f" → #{cell(row.get('into'))}"
    ci = row.get("ci")
    if isinstance(ci, list) and all(isinstance(item, str) and item.strip() for item in ci):
        ci = "、".join(map(cell, ci)) or UNKNOWN  # Observations that the policy file recorded.
    else:
        ci = "、".join(f"{cell(k)} {cell(v)}" for k, v in ci.items()) if isinstance(ci, dict) and ci else UNKNOWN
    if ready(row, complete):
        kind += f"（合流可、{moment(row.get('ready_since_ms'))} から）"
    elif row.get("ready") is True:
        kind += f"（合流可否は{UNKNOWN}）"
    waits = dict.fromkeys(f"{cell(w.get('who'))}: {cell(w.get('resume'))}" for w in row.get("next") or ())
    return f"| #{cell(row.get('number'))} | {kind} | {review} | {ci} | {'<br>'.join(waits) or UNKNOWN} |"


def render(intake):
    mapping = lambda value: value if isinstance(value, dict) else {}  # Another shape records nothing.
    integration, timing = mapping(intake.get("integration")), mapping(intake.get("timing"))
    out = [BEGIN, f"自動生成（照合記録の取得 {moment(timing.get('report_ms'))}、基準 {cell(str(integration.get('base') or '')[:7])}）。"
           "手で直さず再生成する。", ""]
    if intake.get("status") != "ok":
        out += [f"- 新しいIssueの取りこぼし確認: {UNKNOWN}"]
    rows = integration.get("pulls")
    if not isinstance(rows, list):
        return "\n".join(out + [f"- Open PR の待ち状態: {UNKNOWN}（照合できる記録が無い）", END])
    gaps = [f"#{cell(n)}" for n in integration.get("missing_pulls") or ()]
    broken = len(integration.get("invalid_rows") or ()) + sum(not isinstance(row, dict) for row in rows)
    rows = [row for row in rows if isinstance(row, dict)]
    if gaps or broken:
        out += [f"- 一覧は不完全。取得できないPR: {'、'.join(gaps) or UNKNOWN}、読めない記録: {broken}件。件数は{UNKNOWN}"]
    else:
        unclear = sum(r.get("ready") is True and not ready(r, True) for r in rows)
        out += [f"- Open PR {len(rows)}件、うち合流可 {sum(ready(r, True) for r in rows)}件"
                + (f"（ほかに{UNKNOWN} {unclear}件）" if unclear else "")]
    out += ["- 待ち始めた時刻は、合流可の行を除き記録が無いため不明", "",
            "| PR | 区分 | 査読 | CI | 次の担当と再開条件 |", "|---|---|---|---|---|"]
    return "\n".join(out + [line(row, not (gaps or broken)) for row in rows] + [END])


def place(body, block):
    """Replace the generated block, or the two hand-written status lines. Everything else stays."""
    end = "\r" if "\r\n" in body else ""  # For the new lines. Kept lines keep their own ending.
    raw = body.split("\n")
    lines = [text.removesuffix("\r") for text in raw]
    head = lines[:lines.index("---")] if "---" in lines else lines
    marks = [i for i, text in enumerate(head) if text in (BEGIN, END)]
    if marks:
        if len(marks) != 2 or head[marks[0]] != BEGIN or head[marks[1]] != END:
            raise ValueError("generated block markers are broken")
        first, last, hand = marks[0], marks[1] + 1, []
    else:
        hand = [i for i, text in enumerate(head) if text.startswith(HAND)]
        if not hand:
            raise ValueError("no place for the current state")
        first, last = hand[0], hand[0]
    kept = [text for i, text in enumerate(raw) if i >= last and i not in hand]
    out = "\n".join(raw[:first] + [text + end for text in block.split("\n")] + kept)
    return out if kept else out.removesuffix(end)


def plan(issue, block):
    old = issue["body"]
    return "\n".join(difflib.unified_diff(
        old.splitlines(), place(old, block).splitlines(), f"#1 updatedAt={issue['updatedAt']}", "#1 planned", lineterm=""))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("intake", type=Path, help="output of tools/issue_intake.py")
    parser.add_argument("--issue", type=Path, help="gh issue view --json body,updatedAt")
    args = parser.parse_args()
    read = lambda path: json.loads(path.read_text(encoding="utf-8-sig"))
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        block = render(read(args.intake))
        print(plan(read(args.issue), block) if args.issue else block)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        parser.error(f"cannot render: {error}")


if __name__ == "__main__":
    main()
