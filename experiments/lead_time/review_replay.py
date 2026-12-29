"""合成した査読10判定（review_replay.json）を、査読の頼み方を替えて再生する。通信・送信・承認・合流はしない。

時間は計算しない。投稿の間隔は作業時間ではないため。
"""
from collections import Counter
import json
from pathlib import Path

CONTENT = ("initial", "fix", "carried_fix")
ORDERS = ("current", "batched", "batched_strict", "reuse")


def load():
    return json.loads(Path(__file__).with_name("review_replay.json").read_text(encoding="utf-8"))


def replay(data, order, missed=()):
    """missed は、事前照合が指摘を見落とし、正式査読で差戻しになる設計PR。"""
    if order not in ORDERS:
        raise ValueError("未知の順: " + order)
    formal, reasons, precheck, reused = [], Counter(), 0, 0
    for pr in data["prs"]:
        versions = [r for r in data["judgments"] if r["pr"] == pr]
        content = [r for r in versions if r["change"] in CONTENT]
        if order in ("current", "reuse"):
            # reuse は、状態か件名だけの変更に前の PASS を流用する対照（採用しない案）。
            own = [r for r in versions if order == "current" or r["change"] in CONTENT]
            reused += len(versions) - len(own)
            reasons.update(r["change"] for r in own[1:])
        else:
            precheck += len(content)
            own = [versions[-1]]
            if order == "batched_strict" and data["prs"][pr]["kind"] == "design":
                own = [content[-1], versions[-1]]  # confirmed の前に正式 PASS が要る場合
                reasons[versions[-1]["change"]] += 1
            if pr in missed:
                if not any(r["findings"] for r in content):
                    raise ValueError("指摘のないPRは見落とせない: " + pr)
                own = [content[0], *own]
                reasons["precheck_missed"] += 1
        formal += own
    return dict(order=order, formal=len(formal), rejudged=sum(reasons.values()), reasons=dict(reasons),
                precheck=precheck, stale_pass=reused, adopted=reused == 0,
                judged_before_ci=sum(not r["ci_ok_at"] or r["ci_ok_at"] > r["at"] for r in formal),
                open_findings=0, subagents="欠測", cost="欠測")


def blockers(data, pr, head, at, merged=()):
    """その時刻に合流できない理由。公開保留と設計依存は、どの順でも同じ。"""
    rows = [r for r in data["judgments"] if r["pr"] == pr and r["at"] <= at]
    own = [r for r in rows if r["sha"] == head]
    out = []
    if at < data["publish_released"]:
        out.append("公開保留")
    if data["prs"][pr]["needs"] not in (None, *merged):
        out.append("設計依存")
    if not own or own[-1]["verdict"] != "PASS":
        out.append("現行版の PASS なし")
        if rows and rows[-1]["verdict"] == "FLAG":
            out.append("未解消の FLAG")
    if not own or not own[-1]["ci_ok_at"] or own[-1]["ci_ok_at"] > at:
        out.append("必須CI未完")
    return out


if __name__ == "__main__":
    recorded = load()
    print(recorded["status"])
    for name in ORDERS:
        print(json.dumps(replay(recorded, name), ensure_ascii=False))
