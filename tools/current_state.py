"""Render what each open PR waits for from issue_intake.py output, and the planned edit of #1.

    python -B tools/issue_intake.py policy.json --report report.json > intake.json
    gh issue view 1 --json body,updatedAt > issue.json
    python -B tools/current_state.py intake.json --issue issue.json

Prints text only. Nothing is written to GitHub. Whatever the record lacks is shown as unknown.
"""
import argparse
from datetime import datetime, timedelta, timezone
import difflib
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

UNKNOWN = "不明"
BEGIN, END = "<!-- unharness:current -->", "<!-- /unharness:current -->"
GENERATED = "<!-- unharness:current:generated"
GENERATED_END = "<!-- /unharness:current:generated -->"
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
KINDS = {"candidate": "個別候補", "source": "取込み元", "proposal": "提案"}
REVIEWS = {"pass": "合格", "reject": "差戻し", "rejected": "差戻し", "withdrawn": "撤回", "missing": "合格なし",
           "writers_unknown": "作成系列不明"}


# Checks that do not stand in the way, as issue_intake.py counts them.
PASSING = {"passed", "not_in_workflow", "not_triggered", "wrong_environment"}


URL = re.compile(r"(?<![A-Za-z0-9_])(?:https?://|www\.)\S+", re.IGNORECASE)


def _escape_md(text):
    return re.sub(r"([|_*`\[\]~])", r"\\\1", text)


def cell(value):
    text = " ".join(str(value).split()) if value not in (None, "", "未確認") else UNKNOWN
    text = text.replace("\\", "\\\\").replace("&", "&amp;").replace("<", "&lt;").replace("@", "&#64;")
    parts, pos = [], 0
    for match in URL.finditer(text):
        parts.append(_escape_md(text[pos:match.start()]))
        parts.append(match.group(0).replace("|", "\\|"))
        pos = match.end()
    parts.append(_escape_md(text[pos:]))
    return "".join(parts)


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


def format_wait(w):
    who, resume = cell(w.get("who")), cell(w.get("resume"))
    do = w.get("do")
    action = cell(do) if isinstance(do, str) and do.strip() else None
    return f"{who}: {action} / {resume}" if action and action != resume else f"{who}: {resume}"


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
    waits = [format_wait(w) for w in row.get("next") or () if isinstance(w, dict)]
    return f"| #{cell(row.get('number'))} | {kind} | {review} | {ci} | {'<br>'.join(waits) or UNKNOWN} |"


def render(intake):
    mapping = lambda value: value if isinstance(value, dict) else {}  # Another shape records nothing.
    integration, timing = mapping(intake.get("integration")), mapping(intake.get("timing"))
    out = [f"自動生成（照合記録の取得 {moment(timing.get('report_ms'))}、基準 {cell(str(integration.get('base') or '')[:7])}）。"
           "手で直さず再生成する。", ""]
    if intake.get("status") != "ok":
        out += [f"- 新しいIssueの取りこぼし確認: {UNKNOWN}"]
    rows = integration.get("pulls")
    if not isinstance(rows, list):
        return generated(out + [f"- Open PR の待ち状態: {UNKNOWN}（照合できる記録が無い）"])
    gaps = [f"#{cell(n)}" for n in integration.get("missing_pulls") or ()]
    broken = len(integration.get("invalid_rows") or ()) + sum(not isinstance(row, dict) for row in rows)
    rows = [row for row in rows if isinstance(row, dict)]
    drift = integration.get("workflow_drift")
    has_drift = drift not in (None, [], ())
    def _valid_pr_drift(item):
        return (isinstance(item, dict) and item.get("scope") in ("head", "merge")
                and type(item.get("pr")) is int and item["pr"] > 0
                and isinstance(item.get("path"), str) and bool(item["path"].strip()))
    base_drift = has_drift and (
        not isinstance(drift, list)
        or any(not _valid_pr_drift(item) for item in drift)
    )
    if gaps or broken:
        out += [f"- 一覧は不完全。取得できないPR: {'、'.join(gaps) or UNKNOWN}、読めない記録: {broken}件。件数は{UNKNOWN}"]
    else:
        complete = not base_drift
        unclear = sum(r.get("ready") is True and not ready(r, complete) for r in rows)
        out += [f"- Open PR {len(rows)}件、うち合流可 {sum(ready(r, complete) for r in rows)}件"
                + (f"（ほかに{UNKNOWN} {unclear}件）" if unclear else "")]
    if has_drift:
        labels = []
        if isinstance(drift, list):
            for item in drift:
                if not _valid_pr_drift(item):
                    labels.append(
                        cell(item.get("path")) if isinstance(item, dict) and item.get("scope", "base") == "base"
                        and isinstance(item.get("path"), str) and item["path"].strip() else UNKNOWN
                    )
                else:
                    labels.append(f"#{cell(item.get('pr'))} {cell(item.get('path'))}")
        else:
            labels.append(UNKNOWN)
        detail = "、".join(dict.fromkeys(labels)) or UNKNOWN
        out += [f"- 警告: ワークフロー定義が照合済みの版と不一致（{detail}）。黙って不明に戻さないため該当PRを保留中"]
    out += ["- 待ち始めた時刻は、合流可の行を除き記録が無いため不明", "",
            "| PR | 区分 | 査読 | CI | 次の担当と再開条件 |", "|---|---|---|---|---|"]
    return generated(out + [line(row, not (gaps or broken or base_drift)) for row in rows])


def _generated_start(lines):
    digest = sha256("\n".join(lines).encode("utf-8")).hexdigest()
    return f"{GENERATED} {digest} -->"


def generated(lines):
    lines = list(lines)
    return "\n".join([BEGIN, _generated_start(lines), *lines, GENERATED_END, END])


class PlacementError(ValueError):
    """The issue body needs a manual check before the preview can be edited."""


def _markers(lines):
    found, fence = [], None
    for i, line in enumerate(lines):
        match = FENCE.fullmatch(line)
        if fence:
            if match and match[1].startswith(fence) and not match[2].strip(" \t"):
                fence = None
            continue
        if match and (match[1][0] == "~" or "`" not in match[2]):
            fence = match[1]
            continue
        # A separator belongs to the surrounding issue unless it is inside the current section.
        if line == "---" and (not found or found[-1][1] == END):
            break
        kind = GENERATED if line.startswith(GENERATED) else line
        if kind in (BEGIN, END, GENERATED, GENERATED_END):
            found.append((i, kind))
    return found


def place(body, block):
    """Replace only verified generated lines, or fill an explicitly empty slot."""
    if not isinstance(body, str):
        raise PlacementError("missing issue body; prepare an empty slot")
    raw = body.split("\n")
    lines = [line.removesuffix("\r") for line in raw]
    found = _markers(lines)
    kinds = [kind for _, kind in found]
    if kinds == [BEGIN, GENERATED, GENERATED_END, END]:
        first, end = found[1][0], found[2][0]
        if lines[first] != _generated_start(lines[first + 1:end]):
            raise PlacementError("generated current state was edited; preserve changes and migrate the slot")
        last, anchor = end + 1, first
    elif kinds == [BEGIN, END]:
        anchor, end = found[0][0], found[1][0]
        if any(line.strip() for line in lines[anchor + 1:end]):
            raise PlacementError("legacy current state needs manual migration to an empty slot")
        first = last = anchor + 1
    elif not kinds:
        raise PlacementError("no current state slot; prepare an empty slot and preserve existing notes")
    else:
        raise PlacementError("current state markers are broken; check the original issue body")

    new = block.split("\n")
    if (len(new) < 4 or new[0] != BEGIN or new[-2:] != [GENERATED_END, END]
            or new[1] != _generated_start(new[2:-2])):
        raise ValueError("invalid generated current state")
    ending = "\r" if raw[anchor].endswith("\r") else ""
    return "\n".join(raw[:first] + [line + ending for line in new[1:-1]] + raw[last:])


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
