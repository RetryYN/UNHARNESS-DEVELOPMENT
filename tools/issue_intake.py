"""Read-only Issue discovery and PR reconciliation. No receipts, checks, approvals or launches."""
import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time

from design_views import read, require
from instruction_watch import INVALID, SOURCE, exact_instant, floor_instant, instant

UNKNOWN = "未確認"
GITHUB_REVIEWS_UNAVAILABLE = "GitHubのレビューを取得できない"
MAIN = "main"
SHA = re.compile("[0-9a-f]{40}")
CHANGED = "repository changed during scan"
SHAPE = "予定外の応答を受け取った。gh api の応答を直接確かめる"
# What a failed scan may print. An error outside this list shows its type only, never its text.
CAUSES = {
    "gh auth": "gh の認証に失敗した。gh auth status で認証を確かめる",
    "gh rate": "GitHub の回数制限に達した。時間をおいて照会し直す",
    "gh access": "gh で対象を読めない。リポジトリ名と gh の権限を確かめる",
    "gh network": "GitHub との通信に失敗した。接続と GitHub の稼働状況を確かめて照会し直す",
    "gh timeout": "gh の応答が期限内に返らなかった。接続を確かめて照会し直す",
    "gh start": "gh を起動できない。gh の導入と PATH を確かめる",
    "pages": SHAPE, "base": SHAPE, "excessive gaps": SHAPE,
    "partial page": "途中のページの行が足りない。照会し直す",
    "incomplete tail": "一覧の末尾が最新の番号と合わない（末尾ページの不足か照会中の追加）。照会し直す",
    "missing or repeated number": "一覧の番号に不正か重複がある。照会し直す",
    CHANGED: "照会中に一覧か本線が変わった。照会し直す",
}


def explain(error):
    return CAUSES.get(str(error), f"原因不明（{type(error).__name__}）")


def response_cause(error):
    """While a response is read, a missing field or a wrong type means an unexpected shape."""
    return SHAPE if isinstance(error, (KeyError, TypeError, AttributeError)) else explain(error)


def gh_failure(error):
    """Name a failed gh call from its exit code and message. None when they do not tell."""
    if isinstance(error, subprocess.TimeoutExpired):
        return "gh timeout"
    if isinstance(error, OSError):
        return "gh start"
    text = (error.stderr or b"").decode("utf-8", "replace").lower()
    found = re.search(r"\(http (\d{3})\)", text)
    http = found[1] if found else ""
    if http == "429" or "rate limit" in text:
        return "gh rate"
    if http == "401" or error.returncode == 4:  # gh exits 4 when it has no login.
        return "gh auth"
    if http in ("403", "404"):
        return "gh access"
    if http.startswith("5") or "error connecting to" in text or 'get "https://' in text:
        return "gh network"
    return None


def pages(raw):
    require(isinstance(raw, list) and raw and all(isinstance(page, list) for page in raw), "pages")
    require(all(len(page) == 100 for page in raw[:-1]), "partial page")
    return [row for page in raw for row in page]


def index(rows, field="number"):
    result = {}
    for row in rows:
        n = row[field]
        require(type(n) is int and n > 0 and n not in result, "missing or repeated number")
        result[n] = row
    return result


def issue_page(repo, get):
    prefix = f"repos/{repo}/issues?state=all&sort=created&direction="
    rows = index(pages(get(prefix + "asc&per_page=100", True)))
    latest = get(prefix + "desc&per_page=1", False)
    require(rows and len(latest) == 1 and latest[0]["number"] == max(rows), "incomplete tail")
    require(max(rows) - len(rows) <= 100_000, "excessive gaps")  # Bound allocation on a corrupt tail.
    issues, opened, closed, invalid = {}, {}, [], []
    for n, row in rows.items():
        try:
            is_pr = "pull_request" in row
            url = f"https://github.com/{repo}/{'pull' if is_pr else 'issues'}/{n}"
            require(row["html_url"].casefold() == url.casefold() and row["state"] in ("open", "closed"), "binding")
            if is_pr:
                if row["state"] == "open":
                    opened[n] = row["updated_at"]
                else:
                    closed.append(n)
                continue
            content = [row["title"], row["body"], row["comments"], row["user"]["login"]]
            require(label(content[0]) and (content[1] is None or isinstance(content[1], str))
                    and type(content[2]) is int and content[2] >= 0 and label(content[3]), "Issue")
            instant(row["updated_at"])
            issues[str(n)] = dict(url=row["html_url"], state=row["state"], updated=row["updated_at"],
                                  digest=sha256(json.dumps(content).encode()).hexdigest())
        except INVALID:
            invalid.append(n)
    return dict(issues=issues, last=max(rows), gaps=sorted(set(range(1, max(rows)+1)) - rows.keys()),
                invalid_issues=sorted(invalid), opened=opened, closed_pulls=sorted(closed))


def capture(repo, get, partial, why):
    """Let independently verified pulls survive an incomplete Issue scan and vice versa. why keeps the first causes."""
    result = dict(repo=repo)
    try:
        result.update(issue_page(repo, get))
    except INVALID as error:
        if not partial:
            raise
        why.setdefault("issues", response_cause(error))
    try:
        prefix = f"repos/{repo}/"
        base = get(prefix + "git/ref/heads/" + MAIN, False)["object"]["sha"]
        require(SHA.fullmatch(base), "base")
        raw = pages(get(prefix + "pulls?state=open&sort=created&direction=asc&per_page=100", True))
        errors = []
        pulls = partition(raw, "number", errors)
        rows = []
        for n, pr in sorted(pulls.items()):
            try:
                require(pr["state"] == "open" and pr["html_url"].casefold() ==
                        f"https://github.com/{repo}/pull/{n}".casefold(), "PR binding")
                rows.append(dict(number=n, head=pr["head"]["sha"], branch=pr["head"]["ref"],
                                 owner=pr["head"]["repo"]["full_name"], target=pr["base"]["ref"],
                                 draft=pr["draft"], updated=pr["updated_at"]))
            except INVALID:
                rows.append(dict(number=n))
        result.update(base=base, pulls=rows, invalid_pulls=errors)
    except INVALID as error:
        if not partial:
            raise
        why.setdefault("pulls", response_cause(error))
    return result


def collect(repo, get, partial=False, why=None):
    """A partial scan leaves out a list it could not confirm, and puts the cause into why."""
    why = {} if why is None else why
    require(SOURCE.fullmatch(f"https://github.com/{repo}/issues/1"), "repository")
    first, second = capture(repo, get, partial, why), capture(repo, get, partial, why)
    if not partial:
        require(first == second, CHANGED)
    issue_fields = ("issues", "last", "gaps", "invalid_issues", "closed_pulls")
    if any(first.get(k) != second.get(k) for k in issue_fields):
        why.setdefault("issues", CAUSES[CHANGED])
        for key in issue_fields:
            first.pop(key, None)
    if any(first.get(k) != second.get(k) for k in ("base", "pulls", "invalid_pulls")):
        why.setdefault("pulls", CAUSES[CHANGED])
        first.pop("pulls", None)
    opened = first.pop("opened", None)
    if opened != second.get("opened"):
        why.setdefault("issues", CAUSES[CHANGED])
        first.pop("issues", None)
        first.pop("closed_pulls", None)
        opened = None
    if opened is not None and "pulls" in first:
        actual = {p["number"]: p.get("updated") for p in first["pulls"]}
        if opened.keys() != actual.keys() and not partial:
            raise ValueError("PR lists differ")
        first["missing_pulls"] = sorted(opened.keys() ^ actual.keys())
        for pr in first["pulls"]:
            if opened.get(pr["number"]) != pr.get("updated"):
                pr["mismatch"] = True
    return first


def label(value):
    return isinstance(value, str) and bool(value.strip())


def known_gap(proof):
    try:
        return bool(label(proof["by"]) and re.fullmatch(r"https://[^/\s]+/[^\s]+", proof["url"])
                    and instant(proof["at"]) > 0)
    except INVALID:
        return False


def not_older(when, before):
    """A saved time finer than a millisecond lies inside one, so only a later millisecond is surely not older.

    A saved time that cannot be read with certainty raises, and only its Issue is held."""
    at, finer = floor_instant(before)
    return when >= at + finer


def intake(snapshot, previous, known=None):
    repo, issues = snapshot["repo"], snapshot["issues"]
    require(previous.get("repo", repo) == repo, "another repository")
    old = previous.get("issues", {})
    invalid = set(snapshot.get("invalid_issues", []))
    disappeared = sorted({int(n) for n in old.keys() - issues.keys() if n.isdecimal()} - invalid)
    gaps = set(snapshot.get("gaps", [])) | set(disappeared)
    last = max(previous.get("last", 0), snapshot.get("last", 0))
    if "last" in snapshot:
        require(last - snapshot["last"] <= 100_000, "excessive gaps")
        gaps.update(range(snapshot["last"]+1, last+1))
    if "last" not in snapshot:  # Older saved snapshots omit the closed PR sequence.
        gaps.update(n for n in previous.get("gaps", []) if str(n) not in issues)
    unknown = sorted(n for n in gaps if not known_gap((known or {}).get(str(n))))
    detected, sources, good = [], [], {}
    for n, row in issues.items():
        if not re.fullmatch("[1-9][0-9]*", n):
            invalid.add(n)
            continue
        try:
            require(row["state"] in ("open", "closed")
                    and re.fullmatch("[0-9a-f]{64}", row["digest"])
                    and row["url"].casefold() == f"https://github.com/{repo}/issues/{n}".casefold(), "Issue")
            when, prior = exact_instant(row["updated"]), old.get(n)
            if prior:
                require(not_older(when, prior["updated"]), "older Issue")
        except INVALID:
            invalid.add(int(n))
            continue
        good[n] = row
        sources.append(row["url"])
        if prior != row:
            event = "new" if not prior else "updated"
            if prior and prior["state"] == "closed" and row["state"] == "open":
                event = "reopened"
            detected.append(dict(row, number=int(n), event=event))
    # Only a valid observation replaces the last accepted row, even across gaps.
    held = {n: row for n, row in old.items() if n.isdecimal() and n not in good}
    return dict(status=UNKNOWN if invalid or unknown else "ok", gaps=sorted(gaps), disappeared=disappeared,
                invalid_issues=sorted(invalid, key=str), unknown_gaps=unknown,
                detected=sorted(detected, key=lambda row: row["number"]),
                watch_args=[part for url in sources for part in ("--source", url)],
                checkpoint=dict(repo=repo, issues={**held, **good}, last=last, gaps=sorted(gaps)))


def ancestor(head, base):
    """False requires a complete local history. Never fetch missing objects."""
    def git(*args):
        return subprocess.run(["git", "--no-lazy-fetch", "--no-replace-objects", *args],
                              capture_output=True, timeout=20)
    if not SHA.fullmatch(head) or not SHA.fullmatch(base):
        return None
    result = git("merge-base", "--is-ancestor", head, base)
    if result.returncode == 0:
        return True
    if result.returncode == 1 and git("rev-parse", "--is-shallow-repository").stdout.strip() == b"false":
        return False
    return None


def route(pr, pulls, repo):
    start, seen = pr["number"], set()
    while pr["target"] != MAIN:
        if pr["number"] in seen:
            return "cycle" if pr["number"] == start else "blocked-by-cycle"
        seen.add(pr["number"])
        parents = [r for r in pulls.values() if r.get("branch") == pr["target"]
                   and str(r.get("owner")).casefold() == repo.casefold()]
        if len(parents) != 1:
            return "outside"
        pr = parents[0]
    return "child" if seen else "direct"


def review_head_matches(value, head):
    if value == head:
        return True
    require(isinstance(value, str) and re.fullmatch("[a-f0-9]{4,39}", value), "査読SHAの形式を確認")
    try:
        result = subprocess.run(["git", "--no-lazy-fetch", "--no-replace-objects", "rev-parse",
                                 "--disambiguate=" + value], capture_output=True, timeout=20)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError("査読SHAをGitで解決できない") from error
    matches = result.stdout.decode("ascii").splitlines()
    require(result.returncode == 0 and not result.stderr and len(matches) == 1,
            "査読SHAの解決不能または複数一致。完全SHAを照合")
    return matches[0] == head


def partition(items, field, errors):
    require(isinstance(items, list), field)
    out = {}
    for pos, item in enumerate(items):
        n = item.get(field) if isinstance(item, dict) else None
        if type(n) is not int or n < 1:
            errors.append(dict(field=field, position=pos))
        elif n in out:
            out[n] = {field: n, "duplicate": True}
        else:
            out[n] = item
    return out


def held_row(n, reason):
    return dict(number=n, kind=UNKNOWN, into=None, ready=False, checked=False, review=UNKNOWN, ci=UNKNOWN,
                next=[dict(who="進行役", resume=reason)])


def order(snapshot, policy, report, contains=ancestor):
    """Join the delivery inventory to an independent PR report. Only the latter can supply a positive gate."""
    base, repo = snapshot["base"], snapshot["repo"]
    require(SHA.fullmatch(base) and repo.casefold() == policy["repo"].casefold(), "repository or base")
    errors = list(snapshot.get("invalid_pulls", []))
    pulls = partition(snapshot["pulls"], "number", errors)
    rules = partition(policy["rules"], "number", errors)
    checked = partition(report.get("pulls", []), "pr", errors)
    active = {n for n, row in checked.items() if row.get("state") == "OPEN"}
    # A source can only feed a current candidate, never another source.
    candidates = {n for n, rule in rules.items() if n in pulls and rule.get("kind") == "candidate"
                  and rule.get("head") == pulls[n].get("head") and "into" not in rule}
    possible = {n for n, rule in rules.items() if n in pulls and rule.get("kind") == "source"}

    workflow_drift = []
    if report.get("base") == base and "workflow_drift" in report:
        raw_drift = report["workflow_drift"]
        if isinstance(raw_drift, list) and all(
                isinstance(item, dict) and label(item.get("path")) and label(item.get("reason"))
                and item.get("scope", "base") in ("base", "head", "merge")
                and (item.get("scope", "base") == "base" or (type(item.get("pr")) is int and item["pr"] > 0))
                for item in raw_drift):
            workflow_drift = list(raw_drift)
        else:
            workflow_drift = [dict(scope="base", path=".github/workflows", reason="ワークフロー照合の記録の形を確認")]

    def inspect(n, sources, unconfirmed=()):
        try:
            return describe(n, pulls[n], pulls, rules.get(n, {}), checked, active, base, repo, policy,
                            report, contains, candidates, sources, unconfirmed, workflow_drift)
        except INVALID as exc:
            reason = str(exc) if isinstance(exc, ValueError) and "SHA" in str(exc) else "このPRの入力と照合記録を確認"
            return held_row(n, reason)

    examined = {n: inspect(n, {}) for n in sorted(possible)}
    sources = {}
    for n, row in examined.items():
        if row["kind"] == "source":
            sources.setdefault(row["into"], {})[n] = row
    unconfirmed = pulls.keys() - candidates - {n for n, row in examined.items() if row["kind"] == "source"}
    rows = [examined[n] if n in examined else inspect(n, sources.get(n, {}), unconfirmed) for n in sorted(pulls)]
    out = dict(base=base, invalid_rows=errors, missing_pulls=snapshot.get("missing_pulls", []),
               counts=dict(Counter(row["kind"] for row in rows)), ready=sum(row["ready"] for row in rows),
               missing=sorted(pulls.keys() - active), extra=sorted(active - pulls.keys()),
               outdated=[row["number"] for row in rows if row["number"] in active and not row["checked"]],
               pulls=rows)
    if workflow_drift:
        out["workflow_drift"] = workflow_drift
    return out


def describe(n, pr, pulls, rule, checked, active, base, repo, policy, report, contains, candidates, sources, unconfirmed,
             workflow_drift=()):
    head = pr["head"]
    require(SHA.fullmatch(head) and type(pr["draft"]) is bool and not pr.get("mismatch")
            and all(label(pr[k]) and not re.search(r"[\s?*:~^]", pr[k]) for k in ("branch", "target"))
            and re.fullmatch(r"[\w.-]+/[\w.-]+", pr["owner"]), "PR version")
    instant(pr["updated"])
    path = route(pr, pulls, repo)
    record = checked.get(n, {})
    require(not any(x.get("duplicate") for x in (rule, record)), "duplicate")
    is_error_report = isinstance(report, dict) and report.get("status") == "error"
    current = (not is_error_report and report.get("taken_at") and instant(report["taken_at"]) >= instant(pr["updated"])
               and report.get("base") == base == record.get("base") and record.get("head") == head
               and n in active and record.get("draft") is pr["draft"])
    current = bool(current)
    if rule.get("head") != head:
        rule = {}
    kind = rule.get("kind", UNKNOWN)
    included = contains(head, base)
    waits = []
    seen_waits = set()

    def norm_text(value):
        return " ".join(value.split()) if isinstance(value, str) and value.strip() else None

    def add_wait(item):
        who = norm_text(item["who"])
        resume = norm_text(item["resume"])
        do = norm_text(item.get("do"))
        if do == resume:
            do = None
        key = (who, do, resume)
        if key in seen_waits:
            return
        seen_waits.add(key)
        waits.append(item)

    def wait(who, resume):
        add_wait(dict(who=who, resume=resume))

    if "into" in rule:
        require(kind == "source", "into")
    if kind == "source":
        dest = pulls.get(rule["into"])
        if (type(rule["into"]) is not int or rule["into"] not in candidates
                or contains(head, dest["head"]) is not True):
            kind = UNKNOWN
        else:
            wait("統合担当", f"#{dest['number']} 経由の取込みを本線で確認")
    elif kind == "proposal":
        require(label(rule["resume"]), "resume")
        wait("進行役", rule["resume"])
    elif kind != "candidate":
        kind = UNKNOWN
    if kind == UNKNOWN:
        wait("進行役", "現行版の区分を照合")
    require(isinstance(rule.get("before", {}), dict), "before")
    before = dict(rule.get("before", {}))
    require(all(re.fullmatch("[1-9][0-9]*", key) and int(key) != n for key in before), "dependency")
    for number in sources:
        if str(number) in before:
            wait("進行役", f"取込み元 #{number} と先行指定の矛盾を解消")
        if str(number) in policy.get("holds", {}):
            wait("進行役", f"保留中の元PR #{number} を再照合")
    if path == "child":
        parent, = [r for r in pulls.values() if r.get("branch") == pr["target"]
                   and str(r.get("owner")).casefold() == repo.casefold()]
        if parent["number"] not in sources:
            before.setdefault(str(parent["number"]), parent["head"])
    if current:
        require(isinstance(record.get("depends", []), list), "depends")
        for dependency in record.get("depends", []):
            parent = dependency["pr"]
            require(type(parent) is int and parent != n and parent in pulls, "dependency")
            require(dependency["state"] == "current" and dependency["included"] == pulls[parent]["head"],
                    "dependency version")
            if parent in sources:
                continue
            if parent in unconfirmed and contains(dependency["included"], base) is not True:
                wait("進行役", f"先行 #{parent} の区分・版・取込み先と検査記録を照合")
            before.setdefault(str(parent), pulls[parent]["head"])
    for key, sha in before.items():
        if not SHA.fullmatch(sha) or contains(sha, base) is not True or (
                int(key) in pulls and pulls[int(key)]["head"] != sha):
            wait("統合担当", f"先行 #{key} の現行版を本線に取り込み再照合")
    if path == "outside" and before and all(contains(sha, base) is True for sha in before.values()):
        path = "retarget"
    if path == "blocked-by-cycle":
        wait("統合担当", "上流の循環解消後に再照合")
    elif path != "direct":
        wait("作成側", "合流先を確認し本線へ付け替える")
    if included is not False:
        wait("統合担当", "取込済みの記録を確認" if included else "Git履歴を取得")
    review = record.get("review", {}) if current else {}
    decision = review.get("state", UNKNOWN)
    checks = record.get("checks", []) if current else []
    require(isinstance(checks, list), "checks")
    ci = dict(Counter(item["ci"]["state"] for item in checks if label(item["ci"]["state"]))) or UNKNOWN
    evidence = rule.get("evidence", {})
    review_head = record.get("head") if record.get("review") else None
    if "evidence" in rule:
        require(SHA.fullmatch(evidence["base"]) and ("ci" in evidence or "result" in evidence), "evidence")
        if "result" in evidence:
            require(evidence["result"] in ("reject", "rejected", "withdrawn"), "evidence verdict")
        if "ci" in evidence:
            require(isinstance(evidence["ci"], list) and all(map(label, evidence["ci"])), "ci")
            instant(evidence["updated"])
    if evidence.get("base") == base:
        # A separate negative verdict can block, never grant. CI observations are display only.
        if "result" in evidence:
            decision, review_head = ("withdrawn" if evidence["result"] == "withdrawn" else "reject"), head
        if ci == UNKNOWN and evidence.get("updated") == pr["updated"]:
            ci = evidence.get("ci", UNKNOWN)
    require(isinstance(review.get("records", []), list), "review records")
    independent = False
    rejected_record = False
    for verdict in review.get("records", []):
        if verdict["state"] == "valid":
            require(verdict["result"] in ("pass", "reject", "rejected"), "conflicting verdict")
            require(review_head_matches(verdict["head"], head), "査読SHAと対象SHAを照合")
            if verdict["result"] == "pass":
                independent = True
            else:
                rejected_record = True
    if rejected_record:
        decision = "reject"
    report_next = []
    if current and record.get("next"):
        require(isinstance(record["next"], list) and all(label(x["who"]) and label(x["resume"])
                                                        for x in record["next"]), "next")
        if record.get("ready") is False:
            report_next = record["next"]
    next_kinds = {x.get("kind") for x in report_next if isinstance(x.get("kind"), str)}
    unread = sum(verdict["state"] == "unreadable" for verdict in review.get("records", []))
    unresolved_list = review.get("unresolved") if isinstance(review.get("unresolved"), list) else []
    github_missing = sum(
        isinstance(item, dict) and item.get("text") == GITHUB_REVIEWS_UNAVAILABLE for item in unresolved_list
    )
    non_finding_unresolved = unread + github_missing
    open_findings = len(unresolved_list) > non_finding_unresolved
    only_non_finding = (
        non_finding_unresolved > 0
        and len(unresolved_list) >= non_finding_unresolved
        and not rejected_record
        and not (evidence.get("base") == base and evidence.get("result") in ("reject", "rejected"))
    )
    if (decision != "pass" or not independent or review.get("writers_complete") is not True
            or review.get("unresolved") != []):
        if decision == "pass":
            decision = UNKNOWN
        has_rejection = (decision in ("reject", "rejected") and not only_non_finding) or open_findings
        if has_rejection:
            if "reject" not in next_kinds:
                wait("作成側", "差戻し・未解決の指摘を解消し現行版で再査読に合格")
        elif (not is_error_report or decision == "withdrawn") and not (
                only_non_finding and independent and review.get("writers_complete") is True
                and decision in ("unavailable", "rejected", UNKNOWN)) and "review" not in next_kinds:
            wait("独立査読者", "現行版の独立査読を完了")
        if unread and "unreadable_record" not in next_kinds:
            wait("進行役", "読めない判定の記録を発行元で確認")
        if github_missing and "github_reviews" not in next_kinds:
            wait("進行役", "GitHubのレビューを再取得")

    def check_name(item):
        for field in ("name", "suite"):
            if label(item.get(field)):
                return item[field].strip()
        return None

    row_names = {name for item in checks if (name := check_name(item)) is not None}
    required_set = {"design", "regression"} if (row_names & {"design", "regression"}) else set()
    bad_required_checks = False
    if current and "required_checks" in record:
        req = record["required_checks"]
        if isinstance(req, list) and req and all(label(x) for x in req):
            required_set = {x.strip() for x in req}
        else:
            bad_required_checks = True
    partial_checks = (
        (bool(required_set) and not (required_set <= row_names))
        or (current and record.get("checks_complete") is False)
        or (current and bool(record.get("missing_checks")))
    )
    pr_drift = [d for d in workflow_drift if d.get("scope", "base") == "base" or d.get("pr") == n]
    if pr_drift and "workflow_drift" not in next_kinds:
        paths = "、".join(sorted({d["path"] for d in pr_drift}))
        wait("進行役", f"ワークフロー定義が照合済みの版と不一致（{paths}）。内容を確認し照合版を更新")
    if not is_error_report and (
            not current or not SHA.fullmatch(record.get("tree") or "")
            or not checks or partial_checks or any(item.get("state") != "passed" or item["ci"]["state"] not in
                ("passed", "not_in_workflow", "not_triggered", "wrong_environment") for item in checks)):
        if partial_checks or not ("checks" in next_kinds or ("workflow_drift" in next_kinds and bool(pr_drift))):
            wait("検査担当", "現行の基準・対象・予定ツリーで独立検査の判定を確認")
    if is_error_report:
        wait("進行役", f"共通の照合報告を再取得（{report['reason']}）" if label(report.get("reason")) else "共通の照合報告を再取得")
    if bad_required_checks:
        wait("進行役", "検査の記録の形を確認")
    for item in report_next:
        add_wait(item)
    if pr["draft"] and "draft" not in next_kinds:
        wait("作成側", "Draftを解除し再照合")
    require(isinstance(policy.get("holds", {}), dict), "holds")
    if str(n) in policy.get("holds", {}):
        wait("進行役", "操作別の保留記録を再照合")
    if current and record.get("ready") is not True and not waits:
        wait("進行役", "照合記録が合流可でない理由を確認")
    return dict(**pr, kind=kind, into=rule.get("into") if kind == "source" else None, before=before, route=path,
                     sources=[dict(number=k, review=v["review"]) for k, v in sources.items()],
                     hold=policy.get("holds", {}).get(str(n)),
                     in_main=included, checked=current, review=decision, review_head=review_head,
                     tree=record.get("tree") if current else None,
                     ci=ci, ready=not waits, next=waits or [dict(who="統合担当", resume="実行直前に権限と版を再照会")])


def check_timing(repo, record):
    """Validate both the archive and the current pointers before reusing either."""
    def stamp(value):
        return type(value) is int and value >= 0

    require(isinstance(record, dict) and record.get("repo") == repo and "status" not in record, "timing")
    last, high = record["observed_ms"], record["report_ms"]
    require(stamp(last) and stamp(high) and high <= last, "clock")
    history, current = record["history"], record["current"]
    require(isinstance(history, list) and isinstance(current, dict), "timing lists")

    def check(entry):
        version = entry["version"]
        require(stamp(entry["at"]) and 0 < entry["at"] <= last, "ready time")
        require(type(version["pr"]) is int and version["pr"] > 0 and
                all(SHA.fullmatch(version[k]) for k in ("base", "head", "tree")), "ready version")
        return str(version["pr"])

    latest = {}
    prior = 0
    for entry in history:
        latest[check(entry)] = entry
        require(prior <= entry["at"], "history order")
        prior = entry["at"]
    for key, entry in current.items():
        require(key == check(entry) and latest.get(key) == entry, "current observation")


def timing(repo, integration, report, previous, now):
    """Only publish a complete measurement. A failed read leaves the last good checkpoint intact."""
    rows = integration.get("pulls", [])
    for row in rows:
        row["ready_since_ms"] = "不明"
    try:
        if previous != {}:
            check_timing(repo, previous)
    except INVALID:
        return dict(status=UNKNOWN)
    if isinstance(report, dict) and report.get("status") == "error":
        integration["timing_status"] = UNKNOWN
        return previous
    try:
        result = measure_ready(repo, integration, report, previous, now)
        check_timing(repo, result)
        times = [result["current"].get(str(row["number"]), {}).get("at", "不明") for row in rows]
    except INVALID:
        integration["timing_status"] = UNKNOWN
        return previous or dict(status=UNKNOWN)
    for row, at in zip(rows, times):
        row["ready_since_ms"] = at
    return result


def measure_ready(repo, integration, report, previous, now):
    """First observed readiness in each uninterrupted series of live checks, in epoch ms."""
    history = list(previous.get("history", []))
    last = previous.get("observed_ms", 0)
    high = previous.get("report_ms", 0)
    result = dict(repo=repo, history=history, current={}, observed_ms=last, report_ms=high)
    # Snapshot replay is not a new observation. Do not timestamp a failed or reversed read.
    if now is None or now < last:
        return result
    result["observed_ms"] = now
    try:
        taken = instant(report["taken_at"])
    except INVALID:
        return result
    if not 0 < taken <= now or taken < high:
        return result
    if integration.get("invalid_rows") or integration.get("missing_pulls"):
        return result
    result["report_ms"] = taken
    for row in integration.get("pulls", []):
        if not row["ready"] or not isinstance(row["ci"], dict) or not row["ci"].get("passed"):
            continue
        key = str(row["number"])
        version = dict(pr=row["number"], base=integration["base"], head=row["head"], tree=row["tree"])
        old = previous.get("current", {}).get(key)
        if old and old["version"] == version:
            entry = old
        else:
            # Replaying the same report cannot start a new interval after a break.
            if taken <= high:
                continue
            entry = dict(version=version, at=now)
            history.append(entry)
        result["current"][key] = entry
    return result


def incomplete(result):
    """A run that exits 1. Its differences may never have been taken up, so its checkpoint is not a position."""
    return (result["status"] != "ok" or "pulls" not in result["integration"]
            or bool(result["integration"]["missing_pulls"] or result["integration"]["invalid_rows"]))


def receipt(checkpoint):
    return sha256(json.dumps(checkpoint, sort_keys=True).encode()).hexdigest()


class Position:
    """Keep the accepted position apart from an offered one, so an output lost before its use is offered again."""

    def __init__(self, path, repo):
        self.path, self.repo = path, repo

    def _rows(self, db):
        """Read without creating anything. A file of another kind is refused, never extended."""
        tables = [name for name, in db.execute("select name from sqlite_master where type='table'")]
        require(tables in ([], ["position"]), "not a saved position")
        rows = {}
        if not tables:  # Only an unmarked blank file may become a new position.
            marks = [db.execute(f"pragma {name}").fetchone()[0] for name in ("application_id", "user_version")]
            require(not any(marks) and not db.execute("select 1 from sqlite_master").fetchone(), "not a saved position")
            return rows
        for slot, mark, data in db.execute("select slot,receipt,data from position"):
            row = json.loads(data)
            require(slot in ("accepted", "offered") and slot not in rows, "saved position")
            require(receipt(row["checkpoint"]) == mark and row["checkpoint"]["repo"] == self.repo, "saved position")
            rows[slot] = mark, row
        return rows

    def _change(self, step, begin="begin immediate"):
        with closing(sqlite3.connect(self.path, timeout=30, isolation_level=None)) as db:
            db.execute(begin)
            with db:  # Commits, or rolls back on any error.
                return step(db, self._rows(db))

    def _read(self):
        """A write transaction would turn an empty file into a database, even when the scan then fails."""
        return self._change(lambda db, rows: rows, "begin") if self.path.exists() else {}

    def unused(self):
        """The receipt of the output not accepted yet. Read before a scan, it lets offer() notice a newer one."""
        return self._read().get("offered", (None,))[0]

    def load(self):
        """The accepted position, and the timing of the newest success even when that was never accepted."""
        rows = self._read()
        mark, row = rows.get("accepted", (None, None))
        newest = rows.get("offered", rows.get("accepted", (None, {})))[1]
        return mark, dict(row or {}, timing=newest.get("timing", {}))

    def offer(self, before, checkpoint, timing, accepted, seen=...):
        """Save a success compared with `before`. Another acceptance during the scan makes it stale.

        So does another output saved since `seen`, the unused() of the scan start, unless it says the same."""
        mark, data = receipt(checkpoint), json.dumps(dict(checkpoint=checkpoint, timing=timing))

        def step(db, rows):
            require(rows.get("accepted", (None,))[0] == before, "position changed during the scan")
            require(seen is ... or rows.get("offered", (seen,))[0] in (seen, mark),
                    "another output was saved during the scan; scan again")
            db.execute("create table if not exists position(slot text primary key check(slot in ('accepted','offered')),"
                       " receipt text not null, data text not null)")
            db.execute("delete from position where slot='offered'")
            db.execute("insert or replace into position values(?,?,?)",
                       ("accepted" if accepted else "offered", mark, data))
            return mark
        return self._change(step)

    def accept(self, mark):
        require(self.path.is_file(), "no saved position")
        require(mark is not None, "not the newest offered output")  # None is also how an empty slot reads.

        def step(db, rows):
            if rows.get("accepted", (None,))[0] == mark:
                return  # The reply to an earlier acceptance was lost.
            require(rows.get("offered", (None,))[0] == mark, "not the newest offered output")
            db.execute("delete from position where slot='accepted'")
            db.execute("update position set slot='accepted'")
        self._change(step)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("policy", type=Path, help="versioned classification and holds")
    parser.add_argument("--snapshot", type=Path, help="replay a previous snapshot without GitHub")
    parser.add_argument("--previous", type=Path, help="previous successful output")
    parser.add_argument("--report", type=Path, help="pr_check.py --json")
    parser.add_argument("--state", type=Path, help="file that keeps the accepted position, instead of --previous")
    parser.add_argument("--accept", metavar="RECEIPT", help="move the position of --state past a used output")
    args = parser.parse_args()
    if args.state and (args.previous or args.snapshot):
        parser.error("--state cannot be combined with --previous or --snapshot")
    if args.accept is not None:
        if not args.state or args.report:
            parser.error("--accept needs --state and no --report")
        try:
            Position(args.state, read(args.policy)["repo"]).accept(args.accept)
        except (*INVALID, sqlite3.Error) as error:
            print(json.dumps(dict(status=UNKNOWN, reason=str(error) or type(error).__name__), ensure_ascii=False))
            raise SystemExit(1)
        print(json.dumps(dict(status="ok", accepted=args.accept)))
        return
    calls = requests = 0
    position = seen = None
    why = {}

    def get(path, paginate):
        nonlocal calls, requests
        calls += 1
        options = ["--paginate", "--slurp"] if paginate else []
        try:
            raw = subprocess.run(["gh", "api", *options, path], capture_output=True, timeout=120, check=True).stdout
        except (OSError, subprocess.SubprocessError) as error:
            cause = gh_failure(error)
            if cause is None:
                raise
            raise ValueError(cause) from error
        try:
            data = json.loads(raw)
        except ValueError as error:
            raise ValueError("pages") from error
        requests += len(data) if paginate else 1
        return data

    try:
        policy = read(args.policy)
        if args.state:
            position = Position(args.state, policy["repo"])
            try:
                seen = position.unused()
            except (*INVALID, sqlite3.Error):
                pass  # load() reports it after the scan. Until then no unused output counts as seen.
        snapshot = read(args.snapshot)["snapshot"] if args.snapshot else collect(policy["repo"], get, True, why)
        result = dict(snapshot=snapshot)
    except INVALID as error:
        print(json.dumps(dict(status=UNKNOWN, reason=explain(error), gh_calls=calls), ensure_ascii=False))
        raise SystemExit(1)
    prior, report, before = {}, {}, None
    try:
        if position:
            before, prior = position.load()
        else:
            prior = read(args.previous) if args.previous else {}
        if args.previous and incomplete(prior):
            result.update(status=UNKNOWN, reason="previous output did not succeed")
        else:
            previous = prior["checkpoint"] if args.previous or before else {}
            result.update(intake(snapshot, previous, policy.get("known_gaps")))
    except (*INVALID, sqlite3.Error) as error:
        result.update(status=UNKNOWN, reason=why.get("issues") or explain(error))
    try:
        report = read(args.report) if args.report else {}
        result["integration"] = order(snapshot, policy, report)
    except INVALID as error:
        result["integration"] = dict(status=UNKNOWN, reason=why.get("pulls") or explain(error))
    try:
        now = None if args.snapshot or result["status"] != "ok" else time.time_ns() // 1_000_000
        result["timing"] = timing(snapshot["repo"], result["integration"], report, prior.get("timing") if args.previous or position else {}, now)
    except INVALID:
        result["timing"] = dict(status=UNKNOWN)
    if position and not incomplete(result):
        # Nothing to use up means nothing to lose. A broken measurement never replaces a readable one.
        kept = prior["timing"] if "status" in result["timing"] else result["timing"]
        try:
            result["receipt"] = position.offer(before, result["checkpoint"], kept, not result["detected"], seen)
        except (*INVALID, sqlite3.Error) as error:
            result.update(status=UNKNOWN, reason=str(error) or type(error).__name__)
    print(json.dumps(dict(result, gh_calls=calls, api_pages=requests), ensure_ascii=False, indent=2))
    if incomplete(result):
        raise SystemExit(1)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")  # --previous reads UTF-8, whatever the console uses.
    main()
