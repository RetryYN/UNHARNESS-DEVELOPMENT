"""Build a read-only issue_intake.py --report from production GitHub Actions and review records.

Never executes pull request code, approves changes, merges, or writes to GitHub or the journal.
Workflow files (.github/workflows/design.yml, pr-regression.yml, .github/ci.py) are pinned to
reviewed Git blob SHA-1 digests so any drift fails closed and emits an explicit warning instead
of silently returning unknown results.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

import merge_evidence as gate
import review_records as records
from design_views import ROOT, require

REPO_RE = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*")
SHA40_RE = re.compile(r"[0-9a-f]{40}")
TIMESTAMP_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z ")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
CHECKOUT_MERGE_RE = re.compile(r"^HEAD is now at [0-9a-f]{7,40} Merge ([0-9a-f]{40}) into ([0-9a-f]{40})\s*$")
RAN_TESTS_RE = re.compile(r"^Ran (\d+) tests? in [\d.]+s$")
NODE_METRIC_RE = re.compile(r"^(?:[^\w\n]|\u2139){0,4}(tests|pass|fail|skipped) (\d+)$")

REQUIRED_WORKFLOWS = dict(gate.WORKFLOWS)
PINNED_FILES = {
    ".github/workflows/design.yml": "c7a8aa4929c3f9bd8d17a9774884bdf729a5a205",
    ".github/workflows/pr-regression.yml": "1273a90e38ba21e71ba0ecf43224c7733f6b6713",
    ".github/ci.py": "af22b5f16ffda85e37cfb567e273d4d99dd6b465",
}
REQUIRED_STEPS = {
    "design": (
        "Inspect submitted identity and text for private data",
        "Check requirements, cases and operations without regeneration",
        "Test development tools and design projections",
        "Check isolated UNHARNESS components",
    ),
    "regression": (
        "Test the merged tree outside design.yml",
    ),
}
REQUIRED_RUNNERS = {"design": "ubuntu-24.04", "regression": "ubuntu-24.04"}
CHECKOUT_ACTION = "actions/checkout"
CHECKOUT_REF = "3d3c42e5aac5ba805825da76410c181273ba90b1"
CHECKOUT_GROUP = f"{CHECKOUT_ACTION}@{CHECKOUT_REF}"
DESIGN_LOG_GROUPS = {
    "check_public": "python3 -I -B tools/check_public.py --ci-tip",
    "docs": "python3 -B tools/check_vmodel_docs.py",
    "tools": "python3 -B tools/pr_regression.py --tools",
    "unharness": "node --test unharness/*.test.ts",
}
REGRESSION_LOG_GROUP = "git show -s --format='commit=%H tree=%T parents=%P' HEAD"
GITHUB_REVIEWS_UNAVAILABLE = "GitHubのレビューを取得できない"
UNREADABLE = (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError)
FAILURE_CONCLUSIONS = ("failure", "timed_out", "cancelled", "action_required", "startup_failure")
VALID_GH_REVIEW_STATES = ("APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED", "PENDING")


def github_json(path):
    return gate.github(path)


def github_text(path):
    data = subprocess.check_output(
        ["gh", "api", "--hostname", "github.com", path],
        stderr=subprocess.PIPE,
        timeout=60,
    )
    return data.decode("utf-8", "replace")


def github_graphql(query, variables):
    cmd = ["gh", "api", "--hostname", "github.com", "graphql", "-f", f"query={query}"]
    for key, value in variables.items():
        cmd.extend(["-f", f"{key}={value}"])
    data = subprocess.check_output(cmd, stderr=subprocess.PIPE, timeout=30)
    return json.loads(data, object_pairs_hook=records.unique)


def _positive(value):
    return type(value) is int and value > 0


def _count(value):
    return type(value) is int and value >= 0


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _parse_iso(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo else None


def _main_head(get):
    ref = get("git/ref/heads/main")
    require(isinstance(ref, dict), "cannot read main head")
    if "ref" in ref:
        require(ref["ref"] == "refs/heads/main", "cannot read main head")
    obj = ref.get("object")
    require(isinstance(obj, dict), "cannot read main head")
    if "type" in obj:
        require(obj["type"] == "commit", "cannot read main head")
    sha = obj.get("sha")
    require(isinstance(sha, str) and bool(SHA40_RE.fullmatch(sha)), "cannot read main head")
    return sha


def _list_rows(response, field):
    require(isinstance(response, dict), "incomplete Actions list")
    items = response.get(field)
    total = response.get("total_count")
    require(isinstance(items, list) and type(total) is int and len(items) == total, "incomplete Actions list")
    ids = [item.get("id") if isinstance(item, dict) else None for item in items]
    require(all(map(_positive, ids)) and len(ids) == len(set(ids)), "invalid Actions IDs")
    return items


def _drift_item(scope, path, expected, actual, reason, pr=None):
    item = dict(scope=scope, path=path, expected=expected, actual=actual, reason=reason)
    if pr is not None:
        item["pr"] = pr
    return item


def _tree_entries(get, tree_sha):
    resp = get(f"git/trees/{tree_sha}")
    require(isinstance(resp, dict) and resp.get("truncated") is False and isinstance(resp.get("tree"), list),
            "incomplete or unreadable Git tree")
    return resp["tree"]


def _unique_entry(entries, name):
    matches = [entry for entry in entries if isinstance(entry, dict) and entry.get("path") == name]
    if not matches:
        return None, "missing"
    if len(matches) != 1:
        return None, "duplicate"
    return matches[0], None


def _check_github_tree(get, github_sha):
    """Verify .github/ci.py and .github/workflows/{design,pr-regression}.yml inside a Git tree."""
    issues = []
    try:
        gh_entries = _tree_entries(get, github_sha)
    except UNREADABLE:
        return [(p, exp, None, "cannot read .github tree") for p, exp in PINNED_FILES.items()]

    ci_entry, err = _unique_entry(gh_entries, "ci.py")
    expected_ci = PINNED_FILES[".github/ci.py"]
    if err:
        issues.append((".github/ci.py", expected_ci, None, err))
    elif (ci_entry.get("type") != "blob" or ci_entry.get("mode") not in ("100644", "100755")
          or not isinstance(ci_entry.get("sha"), str) or not SHA40_RE.fullmatch(ci_entry["sha"])):
        issues.append((".github/ci.py", expected_ci, ci_entry.get("sha"), "not a regular blob"))
    elif ci_entry["sha"] != expected_ci:
        issues.append((".github/ci.py", expected_ci, ci_entry["sha"], "blob mismatch"))

    wf_entry, err = _unique_entry(gh_entries, "workflows")
    wf_paths = (".github/workflows/design.yml", ".github/workflows/pr-regression.yml")
    if err:
        for p in wf_paths:
            issues.append((p, PINNED_FILES[p], None, f"workflows dir {err}"))
        return issues
    if (wf_entry.get("type") != "tree" or wf_entry.get("mode") != "040000"
            or not isinstance(wf_entry.get("sha"), str) or not SHA40_RE.fullmatch(wf_entry["sha"])):
        for p in wf_paths:
            issues.append((p, PINNED_FILES[p], wf_entry.get("sha"), "workflows dir is not a tree"))
        return issues

    try:
        wf_entries = _tree_entries(get, wf_entry["sha"])
    except UNREADABLE:
        for p in wf_paths:
            issues.append((p, PINNED_FILES[p], None, "cannot read workflows tree"))
        return issues

    for p in wf_paths:
        name = p.rsplit("/", 1)[1]
        expected = PINNED_FILES[p]
        entry, err = _unique_entry(wf_entries, name)
        if err:
            issues.append((p, expected, None, err))
        elif (entry.get("type") != "blob" or entry.get("mode") not in ("100644", "100755")
              or not isinstance(entry.get("sha"), str) or not SHA40_RE.fullmatch(entry["sha"])):
            issues.append((p, expected, entry.get("sha"), "not a regular blob"))
        elif entry["sha"] != expected:
            issues.append((p, expected, entry["sha"], "blob mismatch"))
    return issues


def inspect_workflows(get, ref_sha, cache, *, scope, pr=None):
    """Compare pinned workflow/ci.py blobs at ref_sha. Never caches read errors."""
    if not isinstance(ref_sha, str) or not SHA40_RE.fullmatch(ref_sha):
        return [_drift_item(scope, p, exp, None, "invalid ref SHA", pr=pr) for p, exp in PINNED_FILES.items()]
    try:
        root_entries = _tree_entries(get, ref_sha)
    except UNREADABLE:
        return [_drift_item(scope, p, exp, None, "cannot read Git tree", pr=pr) for p, exp in PINNED_FILES.items()]
    gh_entry, err = _unique_entry(root_entries, ".github")
    if err:
        return [_drift_item(scope, p, exp, None, f".github {err}", pr=pr) for p, exp in PINNED_FILES.items()]
    if (gh_entry.get("type") != "tree" or gh_entry.get("mode") != "040000"
            or not isinstance(gh_entry.get("sha"), str) or not SHA40_RE.fullmatch(gh_entry["sha"])):
        return [_drift_item(scope, p, exp, gh_entry.get("sha"), ".github is not a tree", pr=pr)
                for p, exp in PINNED_FILES.items()]
    gh_sha = gh_entry["sha"]
    if gh_sha in cache:
        raw_issues = cache[gh_sha]
    else:
        raw_issues = _check_github_tree(get, gh_sha)
        if not any(reason.startswith("cannot read ") for _, _, _, reason in raw_issues):
            cache[gh_sha] = raw_issues
    return [_drift_item(scope, p, exp, actual, reason, pr=pr) for p, exp, actual, reason in raw_issues]


def fetch_github_reviews(repo, numbers, graphql=github_graphql):
    """Fetch reviews and unresolved thread counts for all target PRs in one GraphQL call."""
    if not numbers:
        return {}
    owner, name = repo.split("/", 1)
    aliases = " ".join(
        f"p{n}:pullRequest(number:{n}){{"
        "reviews(first:100){pageInfo{hasNextPage}nodes{state submittedAt author{login}commit{oid}}}"
        "reviewThreads(first:100){pageInfo{hasNextPage}nodes{isResolved}}}"
        for n in numbers
    )
    query = f"query($owner:String!,$name:String!){{repository(owner:$owner,name:$name){{{aliases}}}}}"
    try:
        resp = graphql(query, {"owner": owner, "name": name})
        repo_node = resp["data"]["repository"]
        require(isinstance(repo_node, dict), "missing repository")
    except UNREADABLE:
        return {n: {"error": "GitHubレビュー照会に失敗"} for n in numbers}
    out = {}
    for n in numbers:
        node = repo_node.get(f"p{n}")
        try:
            require(isinstance(node, dict), "missing PR node")
            reviews_conn = node["reviews"]
            threads_conn = node["reviewThreads"]
            if reviews_conn["pageInfo"]["hasNextPage"] or threads_conn["pageInfo"]["hasNextPage"]:
                out[n] = {"error": "100件を超える"}
                continue
            rows = []
            for r in reviews_conn["nodes"]:
                author = r.get("author")
                commit = r.get("commit")
                rows.append({
                    "author": author.get("login") if isinstance(author, dict) else None,
                    "state": r.get("state"),
                    "at": r.get("submittedAt"),
                    "commit": commit.get("oid") if isinstance(commit, dict) else None,
                })
            open_threads = 0
            for t in threads_conn["nodes"]:
                require(isinstance(t, dict) and type(t.get("isResolved")) is bool, "invalid review thread")
                open_threads += int(not t["isResolved"])
            out[n] = {"reviews": rows, "open_threads": open_threads}
        except UNREADABLE:
            out[n] = {"error": "GitHubレビュー応答が不正"}
    return out


def verify_job_log(name, text, base, head):
    """Verify checkout merge pair and step counters from a single GitHub Actions job log."""
    if not isinstance(text, str):
        return False, "unavailable", "ログを読めない"
    tracked = set(DESIGN_LOG_GROUPS.values()) if name == "design" else {REGRESSION_LOG_GROUP}
    seen_groups = {}
    stats = {cmd: {"completed": 0, "failed": 0, "ran_tests": 0,
                   "node": {k: [] for k in ("tests", "pass", "fail", "skipped")}}
             for cmd in tracked}
    checkouts = []
    current_cmd = None

    for raw in text.splitlines():
        body = ANSI_RE.sub("", TIMESTAMP_PREFIX_RE.sub("", raw))
        if body.startswith("##[group]Run "):
            current_cmd = body.removeprefix("##[group]Run ").strip()
            seen_groups[current_cmd] = seen_groups.get(current_cmd, 0) + 1
            continue
        if current_cmd == CHECKOUT_GROUP:
            if m := CHECKOUT_MERGE_RE.match(body):
                checkouts.append((m[1], m[2]))
        elif current_cmd in stats:
            bucket = stats[current_cmd]
            if body == "Step completed.":
                bucket["completed"] += 1
            elif body == "Step failed." or body.startswith("Step failed."):
                bucket["failed"] += 1
            elif m := RAN_TESTS_RE.match(body):
                bucket["ran_tests"] += int(m[1])
            elif m := NODE_METRIC_RE.match(body):
                bucket["node"][m[1]].append(int(m[2]))

    unique_checkouts = set(checkouts)
    if not unique_checkouts:
        return False, "unavailable", "ログに checkout の合流元情報がない"
    if len(unique_checkouts) != 1:
        return False, "unavailable", "ログの checkout 合流元が複数ある"
    log_head, log_base = next(iter(unique_checkouts))
    if log_head != head:
        return False, "old_version", "ログの checkout 対象 head が現在版と不一致"
    if log_base != base:
        return False, "stale", "ログの checkout 基準 base が現在の main と不一致"

    for cmd in tracked:
        if seen_groups.get(cmd, 0) != 1:
            return False, "unavailable", f"必須実行ログの回数異常: {cmd}"
        bucket = stats[cmd]
        if bucket["failed"] > 0:
            return False, "failed", f"実行段が失敗: {cmd}"
        if bucket["completed"] != 1:
            return False, "unavailable", f"完了記録が不足: {cmd}"

    if name == "design":
        if stats[DESIGN_LOG_GROUPS["tools"]]["ran_tests"] <= 0:
            return False, "unavailable", "tools の実行件数を確認できない"
        node = stats[DESIGN_LOG_GROUPS["unharness"]]["node"]
        if any(len(node[k]) != 1 for k in ("tests", "pass", "fail", "skipped")):
            return False, "unavailable", "unharness の件数記録が不足または重複"
        tests, passed, failed, skipped = (node[k][0] for k in ("tests", "pass", "fail", "skipped"))
        if failed > 0:
            return False, "failed", f"unharness で失敗 {failed}件"
        if skipped > 0:
            return False, "skipped", f"unharness で skip {skipped}件"
        if tests <= 0 or passed != tests:
            return False, "unavailable", "unharness の合格件数が総件数と不一致"
    else:
        bucket = stats[REGRESSION_LOG_GROUP]
        if bucket["ran_tests"] <= 0:
            return False, "unavailable", "regression の Python 実行件数を確認できない"
        node = bucket["node"]
        counts = [len(node[k]) for k in ("tests", "pass", "fail", "skipped")]
        if counts[0] < 1 or len(set(counts)) != 1:
            return False, "unavailable", "regression の Node 件数記録が不足または不揃い"
        total_fail = sum(node["fail"])
        total_skip = sum(node["skipped"])
        total_tests = sum(node["tests"])
        total_pass = sum(node["pass"])
        if total_fail > 0:
            return False, "failed", f"regression Node で失敗 {total_fail}件"
        if total_skip > 0:
            return False, "skipped", f"regression Node で skip {total_skip}件"
        if total_tests <= 0 or total_pass != total_tests:
            return False, "unavailable", "regression Node の合格件数が総件数と不一致"

    return True, "passed", None


def _check_entry(name, ci_state, why=None, extra=None):
    ci_row = {"state": ci_state}
    if why:
        ci_row["why"] = why
    if extra:
        ci_row.update(extra)
    overall = "passed" if ci_state == "passed" else "failed" if ci_state == "failed" else "missing"
    return {"name": name, "suite": name, "state": overall, "ci": ci_row}


def _map_conclusion(conclusion):
    if conclusion == "skipped":
        return "skipped"
    if conclusion in FAILURE_CONCLUSIONS:
        return "failed"
    return "unavailable"


def _run_identity(run, path, repo, number, base, head):
    require(
        isinstance(run, dict)
        and run.get("event") == "pull_request"
        and isinstance(run.get("repository"), dict)
        and run["repository"].get("full_name") == repo
        and run.get("path") == path
        and run.get("head_sha") == head
        and _positive(run.get("id"))
        and _positive(run.get("run_attempt"))
        and _positive(run.get("check_suite_id")),
        "wrong workflow or revision",
    )
    prs = [p for p in run.get("pull_requests", ()) if isinstance(p, dict) and p.get("number") == number]
    require(len(prs) == 1, "wrong PR binding")
    pr = prs[0]
    require(
        isinstance(pr.get("base"), dict) and pr["base"].get("sha") == base
        and isinstance(pr.get("head"), dict) and pr["head"].get("sha") == head,
        "wrong PR revision",
    )
    return run["id"], run["run_attempt"], run["check_suite_id"], run.get("status"), run.get("conclusion")


def evaluate_ci(get, get_text, repo, number, base, head, workflow_issues):
    """Evaluate required production workflows for one PR bound to (base, head)."""
    if workflow_issues:
        paths = "、".join(sorted({item["path"] for item in workflow_issues}))
        why = f"ワークフロー定義が照合済みの版と不一致: {paths}"
        return [_check_entry(name, "unavailable", why) for name in REQUIRED_WORKFLOWS]
    try:
        runs = _list_rows(get(f"actions/runs?event=pull_request&head_sha={head}&per_page=100"), "workflow_runs")
        check_runs = _list_rows(get(f"commits/{head}/check-runs?filter=latest&per_page=100"), "check_runs")
    except UNREADABLE:
        return [_check_entry(name, "unavailable", "Actions 一覧を取得できない") for name in REQUIRED_WORKFLOWS]

    results = []
    before = {}
    seen_jobs = set()
    for name, path in REQUIRED_WORKFLOWS.items():
        matched_runs = [r for r in runs if r.get("path") == path]
        if not matched_runs:
            results.append(_check_entry(name, "no_record", f"{name} の実行記録がない"))
            continue
        if len(matched_runs) != 1:
            results.append(_check_entry(name, "unavailable", f"{name} の実行が複数ある"))
            continue
        run = matched_runs[0]
        try:
            ident = _run_identity(run, path, repo, number, base, head)
        except UNREADABLE as exc:
            results.append(_check_entry(name, "unavailable", f"{name} の対象版不一致: {exc}"))
            continue
        run_id, attempt, suite_id, status, conclusion = ident
        try:
            fresh_run = get(f"actions/runs/{run_id}")
            if _run_identity(fresh_run, path, repo, number, base, head) != ident:
                results.append(_check_entry(name, "unavailable", f"{name} の実行が照会中に変化した"))
                continue
        except UNREADABLE:
            results.append(_check_entry(name, "unavailable", f"{name} の実行を再確認できない"))
            continue

        if status != "completed":
            results.append(_check_entry(name, "pending", f"{name} が実行中 ({status})",
                                        {"run": run_id, "attempt": attempt}))
            continue
        if conclusion != "success":
            mapped = _map_conclusion(conclusion)
            results.append(_check_entry(name, mapped, f"{name} の結果が {conclusion}",
                                        {"run": run_id, "attempt": attempt}))
            continue

        candidates = [
            c for c in check_runs
            if c.get("name") == name
            and isinstance(c.get("app"), dict)
            and c["app"].get("id") == gate.ACTIONS_APP
        ]
        if len(candidates) != 1:
            results.append(_check_entry(name, "unavailable", f"{name} の check-run が一意でない"))
            continue
        check = candidates[0]
        expected_url = f"https://github.com/{repo}/actions/runs/{run_id}/job/{check.get('id')}"
        if (not _positive(check.get("id"))
                or check.get("head_sha") != head
                or not isinstance(check.get("check_suite"), dict)
                or check["check_suite"].get("id") != suite_id
                or check.get("details_url") != expected_url):
            results.append(_check_entry(name, "unavailable", f"{name} の check-run が実行と不一致"))
            continue
        if check.get("status") != "completed" or check.get("conclusion") != "success":
            mapped = "pending" if check.get("status") != "completed" else _map_conclusion(check.get("conclusion"))
            results.append(_check_entry(name, mapped, f"{name} の check-run が {check.get('conclusion') or check.get('status')}"))
            continue

        try:
            jobs = _list_rows(get(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"), "jobs")
        except UNREADABLE:
            results.append(_check_entry(name, "unavailable", f"{name} のジョブ一覧を取得できない"))
            continue
        if len(jobs) != 1 or jobs[0].get("name") != name:
            results.append(_check_entry(name, "unavailable", f"{name} のジョブが単一でない"))
            continue
        job = jobs[0]
        if (job.get("id") != check["id"]
                or job.get("run_id") != run_id
                or job.get("run_attempt") != attempt
                or job.get("head_sha") != head
                or job.get("status") != "completed"
                or job.get("conclusion") != "success"):
            results.append(_check_entry(name, "unavailable", f"{name} のジョブが試行または版と不一致"))
            continue
        job_ids = {j["id"] for j in jobs}
        if not seen_jobs.isdisjoint(job_ids):
            results.append(_check_entry(name, "unavailable", f"{name} のジョブ ID が重複"))
            continue
        seen_jobs.update(job_ids)

        labels = job.get("labels")
        if not isinstance(labels, list) or REQUIRED_RUNNERS[name] not in labels:
            results.append(_check_entry(name, "unavailable", f"{name} の実行環境が {REQUIRED_RUNNERS[name]} でない"))
            continue

        steps = job.get("steps")
        if not isinstance(steps, list):
            results.append(_check_entry(name, "unavailable", f"{name} の段情報を読めない"))
            continue
        step_error = None
        for step_name in REQUIRED_STEPS[name]:
            found_steps = [s for s in steps if isinstance(s, dict) and s.get("name") == step_name]
            if len(found_steps) != 1:
                step_error = ("unavailable", f"必須段が見つからないまたは重複: {step_name}")
                break
            step = found_steps[0]
            if step.get("status") != "completed":
                step_error = ("pending", f"必須段が未完了: {step_name}")
                break
            if step.get("conclusion") != "success":
                step_error = (_map_conclusion(step.get("conclusion")),
                              f"必須段が {step.get('conclusion')}: {step_name}")
                break
        if step_error:
            results.append(_check_entry(name, step_error[0], step_error[1],
                                        {"run": run_id, "attempt": attempt, "job": job["id"]}))
            continue

        try:
            log_text = get_text(f"repos/{repo}/actions/jobs/{job['id']}/logs")
        except UNREADABLE:
            results.append(_check_entry(name, "unavailable", f"{name} のログを取得できない",
                                        {"run": run_id, "attempt": attempt, "job": job["id"]}))
            continue
        ok, log_state, log_why = verify_job_log(name, log_text, base, head)
        if not ok:
            results.append(_check_entry(name, log_state, f"{name}: {log_why}",
                                        {"run": run_id, "attempt": attempt, "job": job["id"]}))
            continue

        before[name] = (path, ident)
        results.append(_check_entry(
            name, "passed",
            extra={"run": run_id, "attempt": attempt, "job": job["id"],
                   "env": {"os": "Linux", "runner": ",".join(labels)}},
        ))

    if before:
        try:
            after_runs = _list_rows(get(f"actions/runs?event=pull_request&head_sha={head}&per_page=100"), "workflow_runs")
            for idx, row in enumerate(results):
                name = row["name"]
                if name not in before:
                    continue
                path, ident = before[name]
                matched = [r for r in after_runs if r.get("path") == path]
                if len(matched) != 1 or _run_identity(matched[0], path, repo, number, base, head) != ident:
                    results[idx] = _check_entry(name, "unavailable", f"{name} の実行が照会中に変化した")
        except UNREADABLE:
            for idx, row in enumerate(results):
                if row["name"] in before:
                    results[idx] = _check_entry(row["name"], "unavailable", "照会後の Actions 再確認に失敗")
    return results


def _valid_gh_reviews(record):
    if (not isinstance(record, dict) or "error" in record
            or not _count(record.get("open_threads"))
            or not isinstance(record.get("reviews"), list)):
        return False
    for r in record["reviews"]:
        if (not isinstance(r, dict)
                or r.get("state") not in VALID_GH_REVIEW_STATES
                or "author" not in r or not (r["author"] is None or _text(r["author"]))
                or "commit" not in r or not (r["commit"] is None or (isinstance(r["commit"], str) and SHA40_RE.fullmatch(r["commit"])))):
            return False
    return True


def _gh_review_findings(gh_reviews, head):
    if not _valid_gh_reviews(gh_reviews):
        return [{"severity": "High", "text": GITHUB_REVIEWS_UNAVAILABLE}], True, False
    findings = []
    reviews = gh_reviews["reviews"]

    def closed(request):
        req_at = _parse_iso(request.get("at"))
        author = request.get("author")
        if not author or req_at is None:
            return False
        for other in reviews:
            other_at = _parse_iso(other.get("at"))
            if (other.get("author") == author and other.get("state") == "APPROVED"
                    and other.get("commit") == head and other_at is not None and req_at < other_at):
                return True
        return False

    for r in reviews:
        if r["state"] == "CHANGES_REQUESTED" and not closed(r):
            findings.append({"severity": "High", "text": "GitHubの変更要求が残る", "head": r.get("commit")})
    if gh_reviews["open_threads"] > 0:
        findings.append({"severity": "Medium", "text": f"GitHubの未解決の会話 {gh_reviews['open_threads']}件"})
    return findings, False, bool(findings)


def evaluate_review(directory, repo, number, base, head, tree, gh_reviews, now):
    """Evaluate private review journal and GitHub reviews without modifying either."""
    gh_findings, gh_missing, gh_has_objection = _gh_review_findings(gh_reviews, head)
    journal = Path(directory) / f"{number}.jsonl"
    state = "missing"
    writers_complete = True
    review_records = []
    unresolved = list(gh_findings)
    next_items = []
    unreadable_count = 0

    def add_next(who, action, resume, kind):
        next_items.append({"who": who, "do": action, "resume": resume, "kind": kind})

    if not journal.is_file():
        writers_complete = True
        state = "missing"
    else:
        journal_before = None
        data = None
        try:
            journal_before = journal.read_bytes()
            if tree is not None:
                records.verify_journal_markdown(directory, number, current=(base, head, tree))
            data = records.evidence(directory, number, base, head, tree, as_of=now)
            if any(r == {"pr": number} for r in data["verdicts"]):
                state = "rejected"
                unreadable_count += 1
                review_records.append({"state": "unreadable"})
                unresolved.append({"severity": "High", "text": "判定の記録を読めない"})
            elif tree is None:
                writers_complete = bool(data["writers"][str(number)]["complete"])
                resolved_ids = {
                    ref for r in data.get("verdicts", ())
                    if r.get("verified") is True and r.get("result") == "resolved"
                    for ref in r.get("resolves", ())
                }
                for r in data["verdicts"]:
                    if r.get("result") == "reject" and r.get("id") in resolved_ids:
                        continue
                    if r.get("result") == "reject" or any(
                            f.get("state") != "resolved" and str(f.get("severity", "")).strip().lower() != "low"
                            for f in r.get("findings", ())):
                        rec_state = "valid" if r.get("head") == head else "old_version"
                        review_records.append({"state": rec_state, "head": r.get("head"), "result": "reject",
                                               "family": r.get("family")})
                        unresolved.append({"severity": "High", "text": f"未解決の指摘 ({r.get('family')})"})
                state = "rejected" if review_records else (
                    "missing" if writers_complete else "writers_unknown"
                )
            else:
                gate.check_review(data, repo, number, now, directory=directory, current=(base, head, tree))
                writers_complete = True
                state = "pass"
                for r in data["verdicts"]:
                    if (r.get("verified") is True and r.get("result") == "pass"
                            and r.get("mission") == "red-team" and r.get("revoked") is False
                            and all(isinstance(r.get(k), str) and r[k].strip()
                                    for k in ("component", "composition", "expires"))
                            and r["component"].strip() != r["composition"].strip()
                            and (exp := _parse_iso(r["expires"])) is not None and exp > now):
                        review_records.append({"state": "valid", "head": r["head"], "result": "pass",
                                               "family": r.get("family")})
            if not journal.is_file() or journal.read_bytes() != journal_before:
                raise ValueError("review journal changed during verification")
        except ValueError as exc:
            msg = str(exc)
            if msg == "no current independent integration review":
                state = "missing"
            elif msg == "incomplete writer history":
                state = "writers_unknown"
                writers_complete = False
            elif msg == "unresolved finding":
                state = "rejected"
                added = False
                verdicts = data.get("verdicts", ()) if isinstance(data, dict) else ()
                resolved_ids = {
                    ref for r in verdicts
                    if r.get("verified") is True and r.get("result") == "resolved"
                    for ref in r.get("resolves", ())
                }
                for r in verdicts:
                    if r.get("result") == "reject" and r.get("id") in resolved_ids:
                        continue
                    if r.get("result") == "reject":
                        rec_state = "valid" if r.get("head") == head else "old_version"
                        review_records.append({"state": rec_state, "head": r.get("head"), "result": "reject",
                                               "family": r.get("family")})
                        unresolved.append({"severity": "High", "text": f"差戻し ({r.get('family')})"})
                        added = True
                    else:
                        for f in r.get("findings", ()):
                            if f.get("state") != "resolved" and str(f.get("severity", "")).strip().lower() != "low":
                                unresolved.append({"severity": f["severity"], "text": f.get("text", "未解決の指摘")})
                                added = True
                if not added:
                    unresolved.append({"severity": "High", "text": "未解決の指摘"})
            else:
                state = "rejected"
                unreadable_count += 1
                review_records.append({"state": "unreadable"})
                unresolved.append({"severity": "High", "text": msg or "判定の記録を読めない"})
        except UNREADABLE:
            state = "rejected"
            unreadable_count += 1
            review_records.append({"state": "unreadable"})
            unresolved.append({"severity": "High", "text": "判定の記録を読めない"})

    if unreadable_count:
        add_next("進行役", f"読めない判定の記録 {unreadable_count}件を発行元で確認",
                 "対応するPRと必要な項目のそろった記録", "unreadable_record")
    if gh_missing:
        add_next("進行役", "GitHubのレビューを再取得", "取得できたGitHubのレビュー一覧と未解決会話数", "github_reviews")
    open_findings = len(unresolved) - unreadable_count - int(gh_missing)
    if open_findings > 0:
        add_next("作成側", f"未解決の指摘 {open_findings}件を修正または反証",
                 "指摘した側が現行版を再判定", "reject")
    if not writers_complete:
        add_next("進行役", "関与した系列を確定", "作成・共同・子作業・統合の一覧", "review")
    elif state != "pass":
        add_next("独立査読者", "現行版を独立に判定", "対象SHA付きの合格と未解決0件", "review")

    if (gh_missing or gh_has_objection) and state == "pass":
        state = "rejected"
    if unreadable_count and state == "pass":
        state = "rejected"
    if state == "pass" and (not writers_complete or unresolved or not review_records):
        state = "missing"

    return {
        "state": state,
        "writers_complete": writers_complete,
        "records": review_records,
        "unresolved": unresolved,
    }, next_items


def _list_open_pr_numbers(get):
    raw = get("pulls?state=open&sort=created&direction=asc&per_page=100")
    require(isinstance(raw, list), "cannot list open pull requests")
    require(len(raw) < 100, "100 or more open pull requests; paginate explicitly")
    numbers = []
    for row in raw:
        require(isinstance(row, dict) and _positive(row.get("number")), "invalid pull request row")
        numbers.append(row["number"])
    require(len(numbers) == len(set(numbers)), "duplicate pull request number")
    return sorted(numbers)


def _pr_snapshot(pr):
    return (
        pr.get("state"),
        pr.get("draft"),
        pr["base"]["sha"],
        pr["head"]["sha"],
        pr.get("merge_commit_sha"),
    )


def generate(repo, directory, *, numbers=None, read_json=github_json, read_text=github_text,
             graphql=github_graphql, clock=None):
    """Build a verified, read-only report JSON matching issue_intake.py --report."""
    require(isinstance(repo, str) and bool(REPO_RE.fullmatch(repo)), "invalid repository")
    if numbers is not None:
        numbers = list(numbers)
        targets = sorted({n for n in numbers})
        require(all(map(_positive, targets)) and len(targets) == len(numbers), "invalid PR numbers")
    now_fn = clock or (lambda: datetime.now(timezone.utc))

    def get(path):
        return read_json(f"repos/{repo}/{path}")

    base = _main_head(get)
    tree_cache = {}
    base_drift = inspect_workflows(get, base, tree_cache, scope="base")
    all_drift = list(base_drift)

    if numbers is None:
        targets = _list_open_pr_numbers(get)

    gh_reviews_map = fetch_github_reviews(repo, targets, graphql=graphql)
    pull_rows = []

    for number in targets:
        try:
            pr = get(f"pulls/{number}")
            require(
                isinstance(pr, dict)
                and type(pr.get("number")) is int and pr["number"] == number
                and pr.get("base", {}).get("repo", {}).get("full_name") == repo
                and pr.get("state") == "open"
                and pr.get("merged") is False
                and type(pr.get("draft")) is bool
                and isinstance(pr.get("base", {}).get("sha"), str) and SHA40_RE.fullmatch(pr["base"]["sha"])
                and isinstance(pr.get("head", {}).get("sha"), str) and SHA40_RE.fullmatch(pr["head"]["sha"]),
                "invalid PR payload",
            )
            seen = _pr_snapshot(pr)
        except UNREADABLE:
            pull_rows.append({
                "pr": number, "state": "OPEN", "draft": None, "base": base, "pr_base": None,
                "head": None, "tree": None, "ready": False,
                "required_checks": list(REQUIRED_WORKFLOWS), "checks_complete": False,
                "missing_checks": list(REQUIRED_WORKFLOWS),
                "checks": [_check_entry(n, "unavailable", "PR 情報を取得できない") for n in REQUIRED_WORKFLOWS],
                "review": {"state": "missing", "writers_complete": False, "records": [], "unresolved": []},
                "next": [{"who": "進行役", "do": "PR 情報を再取得", "resume": "取得できた PR 応答", "kind": "record"}],
            })
            continue

        pr_base = pr["base"]["sha"]
        head = pr["head"]["sha"]
        draft = pr["draft"]
        merge_sha = pr.get("merge_commit_sha")
        base_ref = pr["base"].get("ref")
        mergeable = pr.get("mergeable")
        next_items = []
        tree = None
        pr_drift = list(base_drift)

        def add_next(who, action, resume, kind):
            next_items.append({"who": who, "do": action, "resume": resume, "kind": kind})

        if base_ref != "main":
            add_next("作成側", f"合流先を確認し main へ付け替える（現在 {base_ref}）", "合流先が main", "branch")
        if pr_base != base:
            add_next("作成側", "最新の main を取り込み再照合", "PR 基準が最新の main と一致", "order")

        head_drift = inspect_workflows(get, head, tree_cache, scope="head", pr=number)
        pr_drift.extend(head_drift)
        all_drift.extend(head_drift)

        if base_ref == "main" and pr_base == base:
            if mergeable is False:
                add_next("統合担当", "基準との競合を解消", "競合なしの新しい版", "conflict")
            elif mergeable is not True or not isinstance(merge_sha, str) or not SHA40_RE.fullmatch(merge_sha):
                add_next("進行役", "GitHub の合流予定コミットを再確認", "mergeable が true かつ予定ツリーを取得可能", "checks")
            else:
                try:
                    merged = get(f"commits/{merge_sha}")
                    parents = [p["sha"] for p in merged["parents"]]
                    if parents != [base, head]:
                        add_next("進行役", "合流予定コミットの親が変わったため再照合", "親が [base, head] と一致", "order")
                    else:
                        candidate_tree = merged["commit"]["tree"]["sha"]
                        require(isinstance(candidate_tree, str) and SHA40_RE.fullmatch(candidate_tree), "invalid tree")
                        tree = candidate_tree
                        merge_drift = inspect_workflows(get, tree, tree_cache, scope="merge", pr=number)
                        pr_drift.extend(merge_drift)
                        all_drift.extend(merge_drift)
                except UNREADABLE:
                    add_next("進行役", "合流予定ツリーを取得し再照合", "合流予定ツリーを読める", "checks")

            try:
                behind = get(f"compare/{base}...{head}")["behind_by"]
                if type(behind) is not int or behind != 0:
                    add_next("作成側", "最新の main を取り込み再照合", "behind_by が 0", "order")
            except UNREADABLE:
                add_next("進行役", "main との遅れを再確認", "compare 応答を取得可能", "order")

        if pr_drift:
            paths = "、".join(sorted({item["path"] for item in pr_drift}))
            add_next("進行役", f"ワークフロー定義が照合済みの版と不一致（{paths}）",
                     "内容を確認し照合版を更新", "workflow_drift")

        if base_ref == "main" and pr_base == base:
            checks = evaluate_ci(get, read_text, repo, number, base, head, pr_drift)
        elif pr_drift:
            paths = "、".join(sorted({item["path"] for item in pr_drift}))
            checks = [_check_entry(n, "unavailable", f"ワークフロー定義が照合済みの版と不一致: {paths}")
                      for n in REQUIRED_WORKFLOWS]
        else:
            checks = [_check_entry(n, "stale", "PR 基準が最新の main と不一致") for n in REQUIRED_WORKFLOWS]

        review, rev_next = evaluate_review(directory, repo, number, base, head, tree,
                                           gh_reviews_map.get(number), now_fn().astimezone(timezone.utc))
        next_items.extend(rev_next)

        if not pr_drift:
            for row in checks:
                if row["ci"]["state"] == "failed":
                    add_next("作成側", f"失敗した {row['name']} を修正", "現行版で成功", "checks")
                elif row["ci"]["state"] in ("skipped", "pending", "no_record", "stale", "old_version", "unavailable"):
                    add_next("進行役", f"{row['name']} の状態を確認 ({row['ci']['state']})",
                             "現行版・現行基準で skip なし成功", "checks")

        if draft:
            add_next("作成側", "Draftを解除", "作成側が査読・合流へ進めると確認", "draft")

        try:
            again = get(f"pulls/{number}")
            if _pr_snapshot(again) != seen:
                tree = None
                checks = [_check_entry(n, "unavailable", "PR が照会中に変化した") for n in REQUIRED_WORKFLOWS]
                review = {"state": "missing", "writers_complete": False, "records": [], "unresolved": []}
                next_items = [{"who": "進行役", "do": "PR が照会中に変化したため再照合",
                               "resume": "安定した PR 応答", "kind": "record"}]
        except UNREADABLE:
            tree = None
            checks = [_check_entry(n, "unavailable", "PR の再確認に失敗") for n in REQUIRED_WORKFLOWS]
            next_items.append({"who": "進行役", "do": "PR 情報を再取得", "resume": "取得できた PR 応答", "kind": "record"})

        check_names = {row["name"] for row in checks}
        missing_checks = [name for name in REQUIRED_WORKFLOWS if name not in check_names]
        ready = (
            not next_items
            and draft is False
            and tree is not None
            and not pr_drift
            and not missing_checks
            and all(row["state"] == "passed" and row["ci"]["state"] == "passed" for row in checks)
            and review["state"] == "pass"
            and review["writers_complete"] is True
            and not review["unresolved"]
        )
        pull_rows.append({
            "pr": number,
            "state": "OPEN",
            "draft": draft,
            "base": base,
            "pr_base": pr_base,
            "head": head,
            "tree": tree,
            "ready": ready,
            "required_checks": list(REQUIRED_WORKFLOWS),
            "checks_complete": not missing_checks,
            "missing_checks": missing_checks,
            "checks": checks,
            "review": review,
            "next": next_items,
        })

    main_after = _main_head(get)
    require(main_after == base, "main moved during report")
    taken_at = now_fn().astimezone(timezone.utc).isoformat(timespec="seconds")

    return {
        "taken_at": taken_at,
        "repository": repo,
        "base": base,
        "pinned_workflows": dict(PINNED_FILES),
        "workflow_drift": all_drift,
        "pulls": pull_rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository")
    parser.add_argument("directory", type=Path, help="trusted review journal directory outside the checkout")
    parser.add_argument("--pr", type=int, action="append", help="limit report to specific PR number(s)")
    parser.add_argument("--out", type=Path, help="write UTF-8 JSON report to this path instead of stdout")
    args = parser.parse_args()
    try:
        require(not args.directory.resolve().is_relative_to(ROOT), "use a separate review directory")
        report = generate(args.repository, args.directory, numbers=args.pr)
    except UNREADABLE as exc:
        print("hold:", str(exc) if type(exc) is ValueError else "missing or unreadable evidence", file=sys.stderr)
        return 1
    if report["workflow_drift"]:
        paths = "、".join(sorted({item["path"] for item in report["workflow_drift"]}))
        print(f"warning: workflow drift detected ({paths})", file=sys.stderr)
    payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        args.out.write_text(payload, encoding="utf-8")
    else:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdout.write(payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())
