"""Rebuild Issue #1 and the remaining plan at each host event or recovery.

Inputs are a trusted development control, a full issue_intake.collect snapshot
and the host's current per-task PR bindings and verified decisions. No grants,
edits or approvals: only the recorder may publish the checked preview.
"""
from collections import Counter
from hashlib import sha256
import json

import current_state as page
import development as dev
import issue_intake as intake
import merge_evidence
import supervisor_plan as supervisor
from design_views import require


NEXT = {
    "draft": "作成者が残作業を確認",
    "investigate": "調査担当が異常終了を確認",
    "check_ci": "進行役が必須 CI の結果を照合",
    "check_independent_review": "進行役が独立判定を確認",
    "merge": "合流担当が対象版と権限を再照合",
    "rejected": "作成者が差戻しに対応",
    "closed": "進行役が見送り後の残作業を確認",
    "receive": "受領担当が合流結果を照合",
    "received": "受領済み",
    "refresh": "進行役が変更後の版を再取得",
    "unavailable": "進行役が照合できない記録を再取得",
    "unbound": "進行役が作業との対応を確認",
}


def state(task, host, link, snapshot, opened, get):
    key, repo, base = task["id"], snapshot["repo"], snapshot["base"]
    order = host["orders"][key]
    run = dev.identity(task, order)["run"]
    number, head = link["number"], link["head"]
    require(intake.SHA.fullmatch(head), "invalid head")
    live = host["live"][key]
    if (link["repo"] != repo or link["run"] != run or head != dev.target(order, live)
            or live["snapshot"]["run"] != run or live.get("invalid_reason")):
        return "refresh"
    for source, version in task.get("sources", {}).items():
        current = host["board"]["observed"][source]
        if current["version"] != version or current["reviewed"] is not True:
            return "refresh"
    url = f"repos/{repo}/pulls/{number}"
    pr = get(url)
    original = pr["base"]["sha"]
    if (type(pr["number"]) is not int or pr["number"] != number or pr["head"]["sha"] != head
            or pr["base"]["ref"] != "main" or original != order["base"] or not intake.SHA.fullmatch(original)
            or pr["base"]["repo"]["full_name"] != repo or pr["head"]["repo"]["full_name"] != repo):
        return "refresh"
    # The host replaces a decision on withdrawal, rejection or a new receipt.
    decision = link.get("decision")
    if decision is not None:
        require(decision["verified"] is True and dev.text(decision["ref"]) and type(decision["number"]) is int
                and all(decision[k] == link[k] for k in ("repo", "run", "number", "head")),
                "decision does not match binding")
        if decision["base"] != original or decision.get("valid", True) is not True:
            decision = None
    if pr["state"] == "open":
        listed = opened[number]
        if (listed["head"] != head or listed.get("mismatch") or original != base or pr["merged"] is not False
                or listed.get("draft", pr["draft"]) is not pr["draft"]
                or listed.get("owner", repo) != repo or listed.get("target", "main") != "main"
                or listed["updated"] != pr["updated_at"]):
            return "refresh"
        action = supervisor.ci_route(repo, number, base, head, get)["action"]
        if action in ("refresh", "unavailable"):
            return action
        if decision and decision["kind"] == "rejected":
            return "rejected"
        if (action == "check_independent_review" and decision
                and decision["kind"] == "reviewed" and decision["valid"] is True):
            return "merge"
        return action
    require(pr["state"] == "closed" and number not in opened, "inconsistent snapshot")
    if pr["merged"] is False:
        return "closed"
    merge = pr["merge_commit_sha"]
    require(pr["merged"] is True and intake.SHA.fullmatch(merge), "unknown merge")
    if merge != base:
        behind = get(f"repos/{repo}/compare/{merge}...{base}")["behind_by"]
        require(type(behind) is int and behind == 0, "merge not in current main")
    if decision and decision["kind"] == "rejected":
        return "rejected"
    if (decision and decision["kind"] == "received" and dev.text(link["recipient"])
            and decision["recipient"] == link["recipient"]
            and decision["commit"] == merge):
        return "received"
    return "receive"


def rebuild(host, snapshot, links, get=merge_evidence.github, phase=2):
    """Recompute from primary records; replays never accumulate or dispatch work."""
    require(intake.SOURCE.fullmatch(f"https://github.com/{snapshot['repo']}/issues/1")
            and intake.SHA.fullmatch(snapshot["base"]), "invalid source")
    require(snapshot["missing_pulls"] == snapshot["invalid_pulls"] == [], "incomplete inventory")
    opened = intake.index(snapshot["pulls"])
    board, faults = dev.isolate(host["board"])
    require(isinstance(board["tasks"], list), "missing board")
    numbers = {key: v["number"] for key, v in links.items()
               if isinstance(v, dict) and v.get("repo") == snapshot["repo"]
               and type(v.get("number")) is int and v["number"] > 0}
    counts = Counter(numbers.values())
    rows, states, pulls = [], {}, dict.fromkeys(opened, "unbound")
    for task in board["tasks"]:
        key = task["id"]
        if key in links and links[key] is None:  # Explicitly PR-free, not an absent binding.
            rows.append(task)
            continue
        number = numbers.get(key)
        try:
            require(counts[number] == 1 and key not in faults, "unknown or ambiguous task")
            result = state(task, host, links[key], snapshot, opened, get)
        except intake.INVALID:
            result = "unavailable"
        states[key] = result
        if result not in ("refresh", "unavailable") or (number in opened and counts[number] == 1):
            pulls[number] = result
        status = "done" if result == "received" else None if result in ("unavailable", "refresh") else "reserved"
        rows.append(dict(task, state=status))
    projection = supervisor.plan(dict(board, tasks=rows), host["free"], phase)
    remaining = [row["id"] for row in rows if row["state"] != "done"]
    lines = [page.BEGIN, f"基準 {snapshot['base'][:7]} / Open PR {len(opened)} 件 / "
             f"ボードの残作業 {len(remaining)} 件 / ロードマップの未計画機能 {len(projection['unplanned'])} 件", ""]
    lines += [f"- #{n} {NEXT[action]}" for n, action in sorted(pulls.items())]
    return dict(roadmap=projection, remaining=remaining, states=states, pulls=pulls,
                block="\n".join(lines + [page.END]))


def refresh(host, repo, links, get, phase=2):
    """On receipt, rejection, merge, replan or restart, replace the preview from scratch.

    Use issue_intake.collect's read-only API adapter, including pagination. Links
    come from the recorder, never PR text. Do not publish a partial inventory.
    """
    snapshot = intake.collect(repo, get)
    report = rebuild(host, snapshot, links, lambda path: get(path, False), phase)
    issue = get(f"repos/{repo}/issues/1", False)
    prior = snapshot["issues"]["1"]
    content = [issue["title"], issue["body"], issue["comments"], issue["user"]["login"]]
    require(issue["updated_at"] == prior["updated"] and issue["html_url"] == prior["url"]
            and sha256(json.dumps(content).encode()).hexdigest() == prior["digest"], "issue changed")
    require(snapshot == intake.collect(repo, get), "refresh changed during projection")
    incomplete = any(v in ("refresh", "unavailable") for v in report["states"].values())
    return dict(report, issue_updated=prior["updated"], issue_digest=prior["digest"],
                preview=None if incomplete else page.place(issue["body"], report["block"]))
