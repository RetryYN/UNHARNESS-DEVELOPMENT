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
from process_review import receipt_matches, review, scope


NEXT = {
    "draft": "作成者が残作業を確認",
    "investigate": "調査担当が異常終了を確認",
    "check_ci": "進行役が必須 CI の結果を照合",
    "check_independent_review": "進行役が独立判定を確認",
    "merge": "合流担当が対象版と権限を再照合",
    "rejected": "作成者が差戻しに対応",
    "closed": "進行役が見送り後の残作業を確認",
    "check_main_ci": "本線 CI 待ち。進行役が合流版の結果を照合",
    "investigate_main_ci": "本線 CI 異常。調査担当が合流版の結果を確認",
    "receive": "受領担当が合流結果を照合",
    "received": "受領済み",
    "reopened": "受領後の差戻しまたは保留。進行役が工程の記録を照合",
    "update_base": "旧基準のため更新待ち。作成者が main を反映後、進行役が版を照合",
    "refresh": "進行役が変更後の版を再取得",
    "unavailable": "進行役が照合できない記録を再取得",
    "unbound": "進行役が作業との対応を確認",
    "unmatched_merge": "合流済み・作業との対応は未照合。進行役が作業と受領原本を照合",
}
NEEDS_READ = {"refresh", "unavailable"}


def pull_matches(pr, repo, number):
    return (type(pr["number"]) is int and pr["number"] == number and pr["base"]["ref"] == "main"
            and pr["base"]["repo"]["full_name"] == repo
            and intake.SHA.fullmatch(pr["base"]["sha"]) and intake.SHA.fullmatch(pr["head"]["sha"]))


def require_ancestor(repo, ancestor, base, get):
    if ancestor != base:
        behind = get(f"repos/{repo}/compare/{ancestor}...{base}")["behind_by"]
        require(type(behind) is int and behind == 0, "commit is not confirmed in current main")


def merged_commit(pr, repo, base, get):
    if pr["merged"] is False:
        return None
    merge = pr["merge_commit_sha"]
    require(pr["merged"] is True and intake.SHA.fullmatch(merge), "unknown merge")
    require_ancestor(repo, merge, base, get)
    return merge


def main_ci_action(repo, merge, get):
    """Only the main push for this merge can advance an unreceived task."""
    def rows(path, field):
        response = get(f"repos/{repo}/actions/{path}")
        items = response[field]
        require(isinstance(items, list) and type(response["total_count"]) is int
                and len(items) == response["total_count"], "incomplete Actions list")
        return intake.index(items, "id").values()

    def attempts():
        runs = rows(f"runs?event=push&branch=main&head_sha={merge}&per_page=100", "workflow_runs")
        current = {}
        for name, path in merge_evidence.WORKFLOWS.items():
            run, = [row for row in runs if row["path"] == path]
            attempt = run["run_attempt"]
            require(run["event"] == "push" and run["repository"]["full_name"] == repo
                    and run["head_branch"] == "main" and run["head_sha"] == merge
                    and type(attempt) is int and attempt > 0, "wrong main push")
            current[name] = run["id"], attempt, run["status"], run["conclusion"]
        return current

    before = attempts()
    waiting = failed = False
    seen = set()
    for name, (run, attempt, status, outcome) in before.items():
        if status in ("queued", "in_progress", "waiting", "requested", "pending") and outcome is None:
            waiting = True
            continue
        require(status == "completed", "unknown main run status")
        jobs = rows(f"runs/{run}/attempts/{attempt}/jobs?per_page=100", "jobs")
        ids = {job["id"] for job in jobs}
        require(seen.isdisjoint(ids), "main workflows share a job")  # Each job belongs to one run.
        seen |= ids
        if not jobs:
            # A complete empty list can explain a run-level incident, never a job result.
            require(outcome in ("failure", "cancelled", "timed_out", "action_required", "startup_failure",
                                "stale", "skipped", "neutral"), "missing main job")
            failed = True
            continue
        job, = [row for row in jobs if row["name"] == name]
        require(type(job["run_id"]) is int and job["run_id"] == run and job["head_sha"] == merge
                and type(job["run_attempt"]) is int and job["run_attempt"] == attempt
                and job["status"] == "completed", "wrong main job")
        if supervisor._incident(dict(conclusions=(job["conclusion"], outcome))):
            failed = True
        else:
            require(job["conclusion"] == outcome == "success", "inconsistent main results")
    # A rerun keeps its run ID, even when an earlier failure has been superseded.
    require(before == attempts(), "main CI changed during observation")
    if failed:
        return "investigate_main_ci"
    return "check_main_ci" if waiting else "receive"


def checked_decision(link, original):
    # The host replaces a decision on withdrawal, rejection or a new receipt.
    decision = link.get("decision")
    if decision is None:
        return None
    require(decision["verified"] is True and dev.text(decision["ref"]) and type(decision["number"]) is int
            and all(decision[k] == link[k] for k in ("repo", "run", "number", "head"))
            and decision["kind"] in ("received", "reviewed", "rejected")
            and decision.get("revoked", False) is False
            and intake.SHA.fullmatch(decision["base"]), "decision does not match binding")
    if decision["kind"] != "received" and (decision["base"] != original or decision.get("valid", True) is not True):
        return None
    return decision


def require_receipt(decision, link, base, merge):
    require(decision["base"] == base and decision.get("valid", True) is True
            and dev.text(link["recipient"]) and decision["recipient"] == link["recipient"]
            and decision["commit"] == merge, "receipt does not match original version, recipient or merge")


def received_steps(plan, snap, run):
    """When one run received each step, by the rules of process_review. Not only what the ordered target needs."""
    ends = {step: review(plan, dict(snap, run=run, target=step), strict_reset=True)["target_received_s"]
            for step in plan["steps"]}
    return {step: end for step, end in ends.items() if end is not None}


def redone(plan, snap, run, received, step, back, end):
    """Whether this run received the step again after a return to an earlier one that was received at the given time."""
    def usable(row):
        if back in scope(plan, row["step"]):
            return row["start"] > end
        # Of the steps before the destination, keep the counted receipt. Attempts it replaced look like duplicates.
        return dev.reconcile(row, snap["as_of"]).get("received") == received.get(row["step"])

    rows = [row for row in snap["attempts"] if row["plan"] == snap["plan"] and usable(row)]
    again = review(plan, dict(snap, run=run, target=step, attempts=rows), strict_reset=True)
    return again["target_received_s"] is not None


def returns_settled(plan, snap):
    """Every recorded return ends with its source received again, which needs all steps before it."""
    runs = {row["run"] for row in snap["attempts"] if row["plan"] == snap["plan"]} | {snap["run"]}
    received = {run: received_steps(plan, snap, run) for run in runs}
    settled = True
    for row in (row for row in snap["attempts"] if "cause" in row):
        if row["plan"] == snap["plan"] and row["step"] in received[row["run"]]:
            continue
        # A new policy or source version starts a new run, which settles nothing by itself.
        # It can redo the work, from the destination of the return on, once the return was received.
        row = dev.reconcile(row, snap["as_of"])
        end = row.get("received")
        if end is None or not receipt_matches(row):
            settled = False
            continue
        require(all(type(t) is int for t in (row["start"], row["delivered"], end))
                and 0 <= row["start"] <= row["delivered"] <= end <= snap["as_of"], "invalid return chronology")
        back = plan["steps"].get(row["step"], {"back": {}})["back"].get(row["cause"])
        # The rules of its own run already left it open.
        others = runs - {row["run"]} if row["plan"] == snap["plan"] else runs
        if back is None or not any(redone(plan, snap, run, received[run], row["step"], back, end) for run in others):
            settled = False
    return settled


def received_state(task, host, link):
    """A PR receipt does not settle a recorded return or hold of the same task.

    Steps that were never started are no objection: a receipt may follow the build alone.
    """
    live = host["live"].get(task["id"])
    if live is None:  # A finished task may have left the control. There is nothing to contradict it.
        return "received"
    order, snap = host["orders"][task["id"]], live["snapshot"]
    if (live.get("invalid_reason") or snap["target"] != order["target"]
            or snap["run"] not in (link["run"], dev.identity(task, order)["run"])):
        return "refresh"
    plan = dev._compile(order["config"])
    settled = returns_settled(plan, snap)  # First, because an unreadable record confirms nothing, even a hold.
    return "received" if settled and not snap.get("holds") else "reopened"


def state(task, host, link, snapshot, opened, get):
    key, repo, base = task["id"], snapshot["repo"], snapshot["base"]
    order = host["orders"][key]
    number, head = link["number"], link["head"]
    require(link["repo"] == repo and intake.SHA.fullmatch(head) and dev.text(link["run"]), "invalid binding")
    archived = "request" in link or "base" in link
    original = link["base"] if archived else order["base"]
    if archived:
        require(dev.text(link["request"]) and intake.SHA.fullmatch(original), "invalid original request binding")
        if link["request"] != order["run"]:
            return "refresh"
    pr = get(f"repos/{repo}/pulls/{number}")
    if (not pull_matches(pr, repo, number) or pr["head"]["repo"]["full_name"] != repo
            or pr["head"]["sha"] != head):
        return "refresh"
    observed_base = pr["base"]["sha"]
    if observed_base != original and not (pr["state"] == "open" and observed_base == base):
        return "refresh"
    decision = checked_decision(link, original)
    receipt = decision is not None and decision["kind"] == "received"
    if archived and receipt and pr["state"] == "closed" and pr["merged"] is True:
        require(number not in opened and decision["request"] == link["request"], "receipt request mismatch")
        require_receipt(decision, link, original, merged_commit(pr, repo, base, get))
        return received_state(task, host, link)

    live = host["live"][key]
    run = dev.identity(task, order)["run"]
    if (link["run"] != run or head != dev.target(order, live) or original != order["base"]
            or live["snapshot"]["run"] != run or live.get("invalid_reason")):
        return "refresh"
    for source, version in task.get("sources", {}).items():
        current = host["board"]["observed"][source]
        if current["version"] != version or current["reviewed"] is not True:
            return "refresh"
    if pr["state"] == "open":
        listed = opened[number]
        if (listed["head"] != head or listed.get("mismatch") or pr["merged"] is not False
                or type(pr["draft"]) is not bool
                or listed.get("draft", pr["draft"]) is not pr["draft"]
                or listed.get("owner", repo) != repo or listed.get("target", "main") != "main"
                or listed["updated"] != pr["updated_at"]):
            return "refresh"
        if original != base:
            require_ancestor(repo, original, base, get)
            if observed_base == base:
                # The open PR's base ref can advance without updating its head.
                behind = get(f"repos/{repo}/compare/{base}...{head}")["behind_by"]
                require(type(behind) is int and behind >= 0, "unknown head ancestry")
                if behind == 0:
                    return "refresh"
            return "update_base"
        action = supervisor.ci_route(repo, number, base, head, get)["action"]
        if action in NEEDS_READ:
            return action
        if decision and decision["kind"] == "rejected":
            return "rejected"
        if (action == "check_independent_review" and decision
                and decision["kind"] == "reviewed" and decision.get("valid") is True):
            return "merge"
        return action
    require(pr["state"] == "closed" and number not in opened, "inconsistent snapshot")
    merge = merged_commit(pr, repo, base, get)
    if merge is None:
        return "closed"
    if decision and decision["kind"] == "rejected":
        return "rejected"
    if receipt:
        require_receipt(decision, link, original, merge)
        return received_state(task, host, link)
    return main_ci_action(repo, merge, get)


def rebuild(host, snapshot, links, get=merge_evidence.github, phase=2, *, previous=None):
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
    active = {numbers[row["id"]] for row in board["tasks"] if row["id"] in numbers}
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
        if result not in NEEDS_READ or (number in opened and counts[number] == 1):
            pulls[number] = result
        status = "done" if result == "received" else None if result in NEEDS_READ else "reserved"
        rows.append(dict(task, state=status))
    repo = snapshot["repo"]
    unmatched = set(numbers.values()) - active
    # Keep the PR number across a replan even if the first detail read failed.
    # The inventory proves only that the PR closed. Recheck the merge and receipt separately.
    unmatched.update(active.intersection(snapshot.get("closed_pulls", ())))
    unmatched.update(n for n, action in pulls.items() if action == "unbound")
    if previous is not None:
        require(previous["repo"] == repo and isinstance(previous["pending"], list)
                and all(type(n) is int and n > 0 for n in previous["pending"]), "invalid previous PR list")
        unmatched.update(previous["pending"])
    unmatched.difference_update(n for n, action in pulls.items() if action not in NEEDS_READ | {"unbound"})
    for number in sorted(unmatched - opened.keys() - active):
        try:
            pr = get(f"repos/{repo}/pulls/{number}")
            require(pull_matches(pr, repo, number) and pr["state"] == "closed", "unmatched PR changed")
            if merged_commit(pr, repo, snapshot["base"], get) is None:
                unmatched.remove(number)
            else:
                pulls[number] = "unmatched_merge"
        except intake.INVALID:
            pulls[number] = "unavailable"
    projection = supervisor.plan(dict(board, tasks=rows), host["free"], phase)
    projection["faults"].update(faults)
    remaining = [row["id"] for row in rows if row["state"] != "done"]
    lines = [f"基準 {snapshot['base'][:7]} / Open PR {len(opened)} 件 / "
             f"ボードの残作業 {len(remaining)} 件 / ロードマップの未計画機能 {len(projection['unplanned'])} 件", ""]
    lines += [f"- #{n} {NEXT[action]}" for n, action in sorted(pulls.items())]
    # Keep bound but unfinished PRs too. A replan can drop a task and its binding together.
    pending = unmatched | {n for n, action in pulls.items() if action not in ("received", "closed")}
    return dict(roadmap=projection, remaining=remaining, states=states, pulls=pulls,
                checkpoint=dict(repo=repo, pending=sorted(pending)),
                block=page.generated(lines))


def refresh(host, repo, links, get, phase=2, *, previous=None):
    """On receipt, rejection, merge, replan or restart, replace the preview from scratch.

    Use issue_intake.collect's read-only API adapter, including pagination. Links
    come from the recorder. Pass the previous checkpoint to follow unmatched PRs.
    The host must revalidate the sources immediately before publishing the preview.
    """
    snapshot = intake.collect(repo, get)
    report = rebuild(host, snapshot, links, lambda path: get(path, False), phase, previous=previous)
    issue = get(f"repos/{repo}/issues/1", False)
    prior = snapshot["issues"]["1"]
    content = [issue["title"], issue["body"], issue["comments"], issue["user"]["login"]]
    require(issue["updated_at"] == prior["updated"] and issue["html_url"] == prior["url"]
            and sha256(json.dumps(content).encode()).hexdigest() == prior["digest"], "issue changed")
    require(snapshot == intake.collect(repo, get), "refresh changed during projection")
    incomplete = (any(v in NEEDS_READ for key in ("states", "pulls") for v in report[key].values())
                  or any(row.get("mismatch") or not isinstance(row.get("head"), str)
                         or not intake.SHA.fullmatch(row["head"]) for row in snapshot["pulls"]))
    preview = None
    if not incomplete:
        try:
            preview = page.place(issue["body"], report["block"])
        except page.PlacementError as error:
            report["preview_hold"] = str(error)
    return dict(report, issue_updated=prior["updated"], issue_digest=prior["digest"], preview=preview)
