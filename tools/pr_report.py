"""Build a read-only issue_intake.py --report from production GitHub Actions and review records.

Never executes pull request code, approves changes, merges, or writes to GitHub or the journal.
Actions run/check/job binding reuses merge_evidence.observe_actions() so the report matches the
merge gate, while workflow files (.github/workflows/design.yml, pr-regression.yml, .github/ci.py)
are pinned to reviewed Git blob SHA-1 digests so drift fails closed with an explicit warning.
"""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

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
UNREADABLE = (OSError, KeyError, IndexError, TypeError, ValueError, AttributeError, subprocess.SubprocessError)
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


def _check_blob(entries, name, path):
    expected = PINNED_FILES[path]
    entry, err = _unique_entry(entries, name)
    if err:
        return (path, expected, None, err)
    if (entry.get("type") != "blob" or entry.get("mode") not in ("100644", "100755")
            or not isinstance(entry.get("sha"), str) or not SHA40_RE.fullmatch(entry["sha"])):
        return (path, expected, entry.get("sha"), "not a regular blob")
    if entry["sha"] != expected:
        return (path, expected, entry["sha"], "blob mismatch")
    return None


def _check_github_tree(get, github_sha):
    """Return (drift_tuples, read_error_tuples) for pinned files inside a .github tree."""
    drift, errors = [], []
    try:
        gh_entries = _tree_entries(get, github_sha)
    except UNREADABLE:
        return [], [(p, exp, None, "cannot read .github tree") for p, exp in PINNED_FILES.items()]

    if issue := _check_blob(gh_entries, "ci.py", ".github/ci.py"):
        drift.append(issue)

    wf_entry, err = _unique_entry(gh_entries, "workflows")
    wf_paths = (".github/workflows/design.yml", ".github/workflows/pr-regression.yml")
    if err:
        drift.extend((p, PINNED_FILES[p], None, f"workflows dir {err}") for p in wf_paths)
        return drift, errors
    if (wf_entry.get("type") != "tree" or wf_entry.get("mode") != "040000"
            or not isinstance(wf_entry.get("sha"), str) or not SHA40_RE.fullmatch(wf_entry["sha"])):
        drift.extend((p, PINNED_FILES[p], wf_entry.get("sha"), "workflows dir is not a tree") for p in wf_paths)
        return drift, errors

    try:
        wf_entries = _tree_entries(get, wf_entry["sha"])
    except UNREADABLE:
        errors.extend((p, PINNED_FILES[p], None, "cannot read workflows tree") for p in wf_paths)
        return drift, errors

    for p in wf_paths:
        if issue := _check_blob(wf_entries, p.rsplit("/", 1)[1], p):
            drift.append(issue)
    return drift, errors


def inspect_workflows(get, ref_sha, cache, *, scope, pr=None):
    """Compare pinned workflow/ci.py blobs at ref_sha. Separate confirmed drift from read errors."""
    if not isinstance(ref_sha, str) or not SHA40_RE.fullmatch(ref_sha):
        return [], [_drift_item(scope, p, exp, None, "invalid ref SHA", pr=pr) for p, exp in PINNED_FILES.items()]
    try:
        root_entries = _tree_entries(get, ref_sha)
    except UNREADABLE:
        return [], [_drift_item(scope, p, exp, None, "cannot read Git tree", pr=pr) for p, exp in PINNED_FILES.items()]
    gh_entry, err = _unique_entry(root_entries, ".github")
    if err:
        return [_drift_item(scope, p, exp, None, f".github {err}", pr=pr) for p, exp in PINNED_FILES.items()], []
    if (gh_entry.get("type") != "tree" or gh_entry.get("mode") != "040000"
            or not isinstance(gh_entry.get("sha"), str) or not SHA40_RE.fullmatch(gh_entry["sha"])):
        return [_drift_item(scope, p, exp, gh_entry.get("sha"), ".github is not a tree", pr=pr)
                for p, exp in PINNED_FILES.items()], []
    gh_sha = gh_entry["sha"]
    if gh_sha in cache:
        raw_drift, raw_errors = cache[gh_sha], []
    else:
        raw_drift, raw_errors = _check_github_tree(get, gh_sha)
        if not raw_errors:
            cache[gh_sha] = raw_drift
    return (
        [_drift_item(scope, p, exp, actual, reason, pr=pr) for p, exp, actual, reason in raw_drift],
        [_drift_item(scope, p, exp, actual, reason, pr=pr) for p, exp, actual, reason in raw_errors],
    )


def fetch_pr_github_reviews(repo, number, graphql=github_graphql):
    """Fetch reviews and unresolved thread count for one PR so a fault never affects siblings."""
    owner, name = repo.split("/", 1)
    query = (
        "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){"
        f"pullRequest(number:{number}){{"
        "reviews(first:100){pageInfo{hasNextPage}nodes{state submittedAt author{login}commit{oid}}}"
        "reviewThreads(first:100){pageInfo{hasNextPage}nodes{isResolved}}}}}"
    )
    try:
        resp = graphql(query, {"owner": owner, "name": name})
        require(isinstance(resp, dict), "invalid GraphQL response")
        if resp.get("errors"):
            return {"error": "GitHubレビュー照会に失敗"}
        repo_node = resp["data"]["repository"]
        require(isinstance(repo_node, dict), "missing repository")
        node = repo_node.get("pullRequest")
        require(isinstance(node, dict), "missing PR node")
        reviews_conn = node["reviews"]
        threads_conn = node["reviewThreads"]
        require(isinstance(reviews_conn, dict) and isinstance(threads_conn, dict), "invalid review connection")
        r_page = reviews_conn["pageInfo"]
        t_page = threads_conn["pageInfo"]
        require(isinstance(r_page, dict) and type(r_page.get("hasNextPage")) is bool
                and isinstance(t_page, dict) and type(t_page.get("hasNextPage")) is bool, "invalid pageInfo")
        if r_page["hasNextPage"] or t_page["hasNextPage"]:
            return {"error": "100件を超える"}
        r_nodes = reviews_conn["nodes"]
        t_nodes = threads_conn["nodes"]
        require(isinstance(r_nodes, list) and isinstance(t_nodes, list), "invalid nodes")
        rows = []
        for r in r_nodes:
            require(isinstance(r, dict), "invalid review node")
            author = r.get("author")
            commit = r.get("commit")
            require(author is None or isinstance(author, dict), "invalid review author")
            require(commit is None or isinstance(commit, dict), "invalid review commit")
            rows.append({
                "author": author.get("login") if isinstance(author, dict) else None,
                "state": r.get("state"),
                "at": r.get("submittedAt"),
                "commit": commit.get("oid") if isinstance(commit, dict) else None,
            })
        open_threads = 0
        for t in t_nodes:
            require(isinstance(t, dict) and type(t.get("isResolved")) is bool, "invalid review thread")
            open_threads += int(not t["isResolved"])
        return {"reviews": rows, "open_threads": open_threads}
    except UNREADABLE:
        return {"error": "GitHubレビュー照会に失敗"}


def verify_job_log(name, text, base, head):
    """Verify checkout merge pair and step counters from a single GitHub Actions job log."""
    if not isinstance(text, str):
        return False, "unavailable", "ログを読めない"
    tracked = set(DESIGN_LOG_GROUPS.values()) if name == "design" else {REGRESSION_LOG_GROUP}
    seen_groups = {}
    stats = {cmd: {"completed": 0, "failed": 0, "ran_tests": 0, "node": [], "cur_node": {}}
             for cmd in tracked}
    checkouts = []
    current_cmd = None
    unbalanced = False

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
                key, val = m[1], int(m[2])
                if key in bucket["cur_node"]:
                    unbalanced = True
                else:
                    bucket["cur_node"][key] = val
                    if len(bucket["cur_node"]) == 4:
                        bucket["node"].append(bucket["cur_node"])
                        bucket["cur_node"] = {}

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
        bucket = stats[DESIGN_LOG_GROUPS["unharness"]]
        if unbalanced or bucket["cur_node"] or len(bucket["node"]) != 1:
            return False, "unavailable", "unharness の件数記録が不足または重複"
        blocks = bucket["node"]
    else:
        bucket = stats[REGRESSION_LOG_GROUP]
        if bucket["ran_tests"] <= 0:
            return False, "unavailable", "regression の Python 実行件数を確認できない"
        if unbalanced or bucket["cur_node"] or not bucket["node"]:
            return False, "unavailable", "regression の Node 件数記録が不足または不揃い"
        blocks = bucket["node"]

    for blk in blocks:
        if blk["fail"] > 0:
            return False, "failed", f"{name} Node で失敗 {blk['fail']}件"
        if blk["skipped"] > 0:
            return False, "skipped", f"{name} Node で skip {blk['skipped']}件"
        if blk["tests"] <= 0 or blk["pass"] != blk["tests"]:
            return False, "unavailable", f"{name} Node の合格件数が総件数と不一致"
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


def _workflow_check_rows(pr_drift, pr_read_errors):
    if pr_drift:
        paths = "、".join(sorted({item["path"] for item in pr_drift}))
        return [_check_entry(n, "unavailable", f"ワークフロー定義が照合済みの版と不一致: {paths}")
                for n in REQUIRED_WORKFLOWS]
    if pr_read_errors:
        paths = "、".join(sorted({item["path"] for item in pr_read_errors}))
        return [_check_entry(n, "unavailable", f"ワークフロー定義のツリーを取得できない: {paths}")
                for n in REQUIRED_WORKFLOWS]
    return None


def evaluate_ci(get, get_text, repo, number, base, head, workflow_issues, tree_errors=()):
    """Verify production Actions via merge_evidence.observe_actions plus runner, steps, and job logs."""
    if blocked := _workflow_check_rows(workflow_issues, tree_errors):
        return blocked, {}

    runs_path = f"actions/runs?event=pull_request&head_sha={head}&per_page=100"
    captured = {}

    def rec_get(path):
        data = get(path)
        captured[path] = data
        return data

    try:
        obs = gate.observe_actions(rec_get, number, base, head, repo)
        fp = gate.workflow_runs(captured.__getitem__, number, base, head, repo)
    except UNREADABLE:
        try:
            runs = gate.actions_rows(captured.__getitem__, runs_path, "workflow_runs")
            present = {r.get("path") for r in runs if isinstance(r, dict)}
            return [
                _check_entry(name, "no_record", f"{name} の実行記録がない")
                if path not in present
                else _check_entry(name, "unavailable", f"{name} の Actions 照合に失敗")
                for name, path in REQUIRED_WORKFLOWS.items()
            ], {}
        except UNREADABLE:
            return [_check_entry(name, "unavailable", "Actions 一覧を取得できない")
                    for name in REQUIRED_WORKFLOWS], {}

    results = []
    for name in REQUIRED_WORKFLOWS:
        job_obs = obs[name]
        run_id, attempt, _, status, conclusion = fp[name]
        if job_obs["outcome"] != "success":
            if job_obs.get("incident") is not None:
                mapped = _map_conclusion(conclusion)
            elif job_obs["outcome"] is None:
                mapped = "pending" if job_obs["conclusions"] is None else "unavailable"
            else:
                mapped = _map_conclusion(job_obs["outcome"])
            results.append(_check_entry(name, mapped, f"{name} の結果が {job_obs['outcome'] or status}",
                                        {"run": run_id, "attempt": attempt}))
            continue

        jobs_path = f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100"
        try:
            jobs = captured[jobs_path]["jobs"]
            require(isinstance(jobs, list) and len(jobs) == 1 and isinstance(jobs[0], dict),
                    "single job required")
            job = jobs[0]
            require(job.get("name") == name and job.get("id") == job_obs["id"], "job mismatch")
        except UNREADABLE:
            results.append(_check_entry(name, "unavailable", f"{name} のジョブが単一でない"))
            continue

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

        results.append(_check_entry(
            name, "passed",
            extra={"run": run_id, "attempt": attempt, "job": job["id"],
                   "env": {"os": "Linux", "runner": ",".join(labels)}},
        ))
    return results, fp


def _valid_gh_reviews(record):
    if (not isinstance(record, dict) or "error" in record
            or not _count(record.get("open_threads"))
            or not isinstance(record.get("reviews"), list)):
        return False
    for r in record["reviews"]:
        if (not isinstance(r, dict)
                or r.get("state") not in VALID_GH_REVIEW_STATES
                or "author" not in r or not (r["author"] is None or _text(r["author"]))
                or "commit" not in r
                or not (r["commit"] is None or (isinstance(r["commit"], str) and SHA40_RE.fullmatch(r["commit"])))):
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


def _collect_rejections(verdicts, head):
    """Collect unresolved rejections and non-low findings without clearing unverified resolutions."""
    resolved_ids = {
        ref for r in verdicts
        if r.get("verified") is True and r.get("result") == "resolved"
        for ref in r.get("resolves", ())
    }
    rec_rows, found = [], []
    for r in verdicts:
        if r.get("result") == "reject" and r.get("id") in resolved_ids:
            continue
        if r.get("result") == "reject":
            rec_state = "valid" if r.get("head") == head else "old_version"
            rec_rows.append({"state": rec_state, "head": r.get("head"), "result": "reject", "family": r.get("family")})
            found.append({"severity": "High", "text": f"差戻し ({r.get('family')})"})
        else:
            for f in r.get("findings", ()):
                if f.get("state") != "resolved" and str(f.get("severity", "")).strip().lower() != "low":
                    found.append({"severity": f["severity"], "text": f.get("text", "未解決の指摘")})
    return rec_rows, found


def evaluate_review(directory, repo, number, base, head, tree, gh_reviews, now):
    """Evaluate private review journal and GitHub reviews. Return (review, next_items, journal_before)."""
    gh_findings, gh_missing, gh_has_objection = _gh_review_findings(gh_reviews, head)
    journal = Path(directory) / f"{number}.jsonl"
    state = "missing"
    writers_complete = True
    review_records = []
    unresolved = list(gh_findings)
    next_items = []
    unreadable_count = 0
    journal_before = None

    def add_next(who, action, resume, kind):
        next_items.append({"who": who, "do": action, "resume": resume, "kind": kind})

    if journal.is_file():
        data = None
        try:
            journal_before = journal.read_bytes()
            data = records.evidence(directory, number, base, head, tree, as_of=now)
            if any(r == {"pr": number} for r in data["verdicts"]):
                state = "rejected"
                unreadable_count += 1
                review_records.append({"state": "unreadable"})
                unresolved.append({"severity": "High", "text": "判定の記録を読めない"})
            elif tree is None:
                writers_complete = bool(data["writers"][str(number)]["complete"])
                review_records, rej = _collect_rejections(data["verdicts"], head)
                unresolved.extend(rej)
                state = "rejected" if rej else ("missing" if writers_complete else "writers_unknown")
            else:
                gate.check_review(data, repo, number, now, directory=directory, current=(base, head, tree))
                state = "pass"
                for r in data["verdicts"]:
                    if gate.is_valid_approval(r, now):
                        review_records.append({"state": "valid", "head": r.get("head"), "result": "pass",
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
                verdicts = data.get("verdicts", ()) if isinstance(data, dict) else ()
                rej_recs, rej = _collect_rejections(verdicts, head)
                review_records.extend(rej_recs)
                unresolved.extend(rej or [{"severity": "High", "text": "未解決の指摘"}])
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

    if (gh_has_objection or unreadable_count) and state == "pass":
        state = "rejected"
    elif gh_missing and state == "pass":
        state = "unavailable"
    if state == "pass" and (not writers_complete or unresolved or not review_records):
        state = "missing"

    return {
        "state": state,
        "writers_complete": writers_complete,
        "records": review_records,
        "unresolved": unresolved,
    }, next_items, journal_before


def _list_open_pr_numbers(get):
    try:
        raw = get("pulls?state=open&sort=created&direction=asc&per_page=100")
    except UNREADABLE:
        raise ValueError("cannot list open pull requests") from None
    require(isinstance(raw, list), "cannot list open pull requests")
    require(len(raw) < 100, "100 or more open pull requests; paginate explicitly")
    numbers = []
    for row in raw:
        require(isinstance(row, dict) and _positive(row.get("number")), "invalid pull request row")
        numbers.append(row["number"])
    require(len(numbers) == len(set(numbers)), "duplicate pull request number")
    return sorted(numbers)


def _pr_snapshot(pr):
    require(isinstance(pr, dict), "invalid PR payload")
    base_obj = pr.get("base")
    head_obj = pr.get("head")
    repo_obj = base_obj.get("repo") if isinstance(base_obj, dict) else None
    require(isinstance(base_obj, dict) and isinstance(head_obj, dict) and isinstance(repo_obj, dict),
            "invalid PR payload")
    return (
        pr.get("number"),
        repo_obj.get("full_name"),
        pr.get("state"),
        pr.get("draft"),
        pr.get("merged"),
        base_obj.get("ref"),
        base_obj.get("sha"),
        head_obj.get("sha"),
        pr.get("mergeable"),
        pr.get("merge_commit_sha"),
    )


def _hold_row(number, base, reason, kind="record", head=None, draft=None, pr_base=None):
    return {
        "pr": number, "state": "OPEN", "draft": draft, "base": base, "pr_base": pr_base,
        "head": head, "tree": None, "ready": False,
        "required_checks": list(REQUIRED_WORKFLOWS), "checks_complete": False,
        "missing_checks": list(REQUIRED_WORKFLOWS),
        "checks": [_check_entry(n, "unavailable", reason) for n in REQUIRED_WORKFLOWS],
        "review": {"state": "missing", "writers_complete": False, "records": [], "unresolved": []},
        "next": [{"who": "進行役", "do": reason, "resume": "安定した応答で再照合", "kind": kind}],
    }


def _flip_not_ready(row, *, who, action, resume, kind, clear_tree=False, ci_reason=None, review_state=None):
    row["ready"] = False
    if clear_tree:
        row["tree"] = None
    if ci_reason:
        row["checks"] = [_check_entry(n, "unavailable", ci_reason) for n in REQUIRED_WORKFLOWS]
        row["checks_complete"] = False
        row["missing_checks"] = list(REQUIRED_WORKFLOWS)
    if review_state == "missing":
        row["review"] = {"state": "missing", "writers_complete": False, "records": [], "unresolved": []}
    elif review_state == "rejected_unreadable":
        row["review"] = {
            "state": "rejected", "writers_complete": row["review"]["writers_complete"],
            "records": [{"state": "unreadable"}],
            "unresolved": [{"severity": "High", "text": action}],
        }
    row["next"].append({"who": who, "do": action, "resume": resume, "kind": kind})


def _validate_inputs(repo, directory, numbers=None):
    require(isinstance(repo, str) and bool(REPO_RE.fullmatch(repo)), "invalid repository")
    journal_dir = Path(directory)
    require(journal_dir.is_dir(), "review directory does not exist or is not a directory")
    targets = None
    if numbers is not None:
        numbers = list(numbers)
        targets = sorted({n for n in numbers})
        require(all(map(_positive, targets)) and len(targets) == len(numbers), "invalid PR numbers")
    return journal_dir, targets


def generate(repo, directory, *, numbers=None, read_json=github_json, read_text=github_text,
             graphql=github_graphql, clock=None):
    """Build a verified, read-only report JSON matching issue_intake.py --report.

    `main()` validates repository, journal directory, PR numbers, and `--out` before writing
    anything or starting external reads, so invalid arguments leave any existing `--out` intact.
    When `--out` is given and writable, `main()` atomically writes an explicit
    `{"status": "error", "reason": "report collection in progress or interrupted", "pulls": []}`
    marker before calling `generate()` (this marker is also visible while collection is actively
    running; callers must judge completion by exit code 0). Once collection starts in a single
    serialized run, common-read failure (`main` head twice, open PR list, or `main` workflow
    tree), mid-run kill, error-report rewrite failure, or final write failure leaves
    `{"status": "error", ...}` on `--out` instead of a stale `ready` report. Sharing the same
    `--out` path across concurrent `pr_report.py` processes is unsupported (an independent
    concurrent run completing can overwrite the marker or a newer report; use distinct `--out`
    paths or serialize runs). Unavoidable exceptions where a prior `--out` file can remain are
    invalid arguments/directory, any failure before the initial marker save completes (read-only,
    locked, permission denied, or disk full during temp-file creation, `fsync`, or `os.replace`,
    all exiting 1 with zero external fetches), and abnormal process termination before the initial
    `os.replace` completes (which may also leave `.pr-report-*.tmp`); callers must only pass
    output from exit code 0 (or use a fresh `--out` path). Per-PR failures hold only that PR. Phase 2 re-verifies every ready
    PR's GitHub reviews, Actions identities, and PR snapshot, re-reads `main` as the last external
    call, then re-runs `merge_evidence.verify_journal()` offline. Changes after a PR's final read,
    after `main_after`, or after final journal bytes read are outside this snapshot, and timestamps
    already stored in `timing.history` are not retroactively rewritten.
    """
    journal_dir, targets = _validate_inputs(repo, directory, numbers=numbers)
    now_fn = clock or (lambda: datetime.now(timezone.utc))

    def get(path):
        return read_json(f"repos/{repo}/{path}")

    base = gate.main_head(get)
    tree_cache = {}
    base_drift, base_read_errors = inspect_workflows(get, base, tree_cache, scope="base")
    if base_read_errors:
        paths = "、".join(sorted({item["path"] for item in base_read_errors}))
        raise ValueError(f"cannot read main workflow tree: {paths}")
    all_drift = list(base_drift)

    if numbers is None:
        targets = _list_open_pr_numbers(get)

    pull_rows = []
    ready_ctx = {}

    for number in targets:
        try:
            pr = get(f"pulls/{number}")
            seen = _pr_snapshot(pr)
            p_num, actual_repo, p_state, draft, merged, base_ref, pr_base, head, mergeable, merge_sha = seen
            if (isinstance(actual_repo, str) and actual_repo != repo
                    and actual_repo.casefold() == repo.casefold()):
                pull_rows.append(_hold_row(
                    number, base,
                    f"リポジトリ名の大文字・小文字を確認（指定: {repo}, 応答: {actual_repo}）",
                    kind="record",
                ))
                continue
            require(
                type(p_num) is int and p_num == number
                and actual_repo == repo
                and p_state == "open"
                and merged is False
                and type(draft) is bool
                and isinstance(pr_base, str) and SHA40_RE.fullmatch(pr_base)
                and isinstance(head, str) and SHA40_RE.fullmatch(head),
                "invalid PR payload",
            )
        except UNREADABLE:
            pull_rows.append(_hold_row(number, base, "PR 情報を再取得"))
            continue

        try:
            next_items = []
            tree = None
            pr_drift = list(base_drift)
            pr_read_errors = list(base_read_errors)

            def add_next(who, action, resume, kind):
                next_items.append({"who": who, "do": action, "resume": resume, "kind": kind})

            if base_ref != "main":
                add_next("作成側", f"合流先を確認し main へ付け替える（現在 {base_ref}）", "合流先が main", "branch")
            if pr_base != base:
                add_next("作成側", "最新の main を取り込み再照合", "PR 基準が最新の main と一致", "order")

            head_drift, head_errors = inspect_workflows(get, head, tree_cache, scope="head", pr=number)
            pr_drift.extend(head_drift)
            pr_read_errors.extend(head_errors)
            all_drift.extend(head_drift)

            if base_ref == "main" and pr_base == base:
                if mergeable is False:
                    add_next("統合担当", "基準との競合を解消", "競合なしの新しい版", "conflict")
                elif mergeable is not True or not isinstance(merge_sha, str) or not SHA40_RE.fullmatch(merge_sha):
                    add_next("進行役", "GitHub の合流予定コミットを再確認", "mergeable が true かつ予定ツリーを取得可能", "checks")
                else:
                    try:
                        merged_commit = get(f"commits/{merge_sha}")
                        parents = [p["sha"] for p in merged_commit["parents"]]
                        if parents != [base, head]:
                            add_next("進行役", "合流予定コミットの親が変わったため再照合", "親が [base, head] と一致", "order")
                        else:
                            candidate_tree = merged_commit["commit"]["tree"]["sha"]
                            require(isinstance(candidate_tree, str) and SHA40_RE.fullmatch(candidate_tree), "invalid tree")
                            tree = candidate_tree
                            merge_drift, merge_errors = inspect_workflows(get, tree, tree_cache, scope="merge", pr=number)
                            pr_drift.extend(merge_drift)
                            pr_read_errors.extend(merge_errors)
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
            if pr_read_errors:
                paths = "、".join(sorted({item["path"] for item in pr_read_errors}))
                add_next("進行役", f"ワークフロー定義のツリーを再取得（{paths}）",
                         "Git tree を取得できる", "checks")

            if base_ref == "main" and pr_base == base:
                checks, ci_fp = evaluate_ci(get, read_text, repo, number, base, head, pr_drift, pr_read_errors)
            else:
                checks = (_workflow_check_rows(pr_drift, pr_read_errors)
                          or [_check_entry(n, "stale", "PR 基準が最新の main と不一致") for n in REQUIRED_WORKFLOWS])
                ci_fp = {}

            gh_reviews = fetch_pr_github_reviews(repo, number, graphql=graphql)
            review, rev_next, journal_before = evaluate_review(
                journal_dir, repo, number, base, head, tree, gh_reviews, now_fn().astimezone(timezone.utc),
            )
            next_items.extend(rev_next)

            if not pr_drift and not pr_read_errors:
                for row in checks:
                    if row["ci"]["state"] == "failed":
                        add_next("作成側", f"失敗した {row['name']} を修正", "現行版で成功", "checks")
                    elif row["ci"]["state"] in ("skipped", "pending", "no_record", "stale", "old_version", "unavailable"):
                        add_next("進行役", f"{row['name']} の状態を確認 ({row['ci']['state']})",
                                 "現行版・現行基準で skip なし成功", "checks")

            if draft:
                add_next("作成側", "Draftを解除", "作成側が査読・合流へ進めると確認", "draft")

            check_names = {row["name"] for row in checks}
            missing_checks = [name for name in REQUIRED_WORKFLOWS if name not in check_names]
            ready = (
                not next_items
                and draft is False
                and tree is not None
                and not pr_drift
                and not pr_read_errors
                and not missing_checks
                and all(row["state"] == "passed" and row["ci"]["state"] == "passed" for row in checks)
                and review["state"] == "pass"
                and review["writers_complete"] is True
                and not review["unresolved"]
            )
            row_obj = {
                "pr": number, "state": "OPEN", "draft": draft, "base": base, "pr_base": pr_base,
                "head": head, "tree": tree, "ready": ready,
                "required_checks": list(REQUIRED_WORKFLOWS),
                "checks_complete": not missing_checks,
                "missing_checks": missing_checks,
                "checks": checks, "review": review, "next": next_items,
            }
            pull_rows.append(row_obj)
            if ready:
                ready_ctx[number] = (row_obj, seen, ci_fp, gh_reviews, journal_before)
        except UNREADABLE:
            pull_rows.append(_hold_row(number, base, "PR の照合中に不正な応答", head=head, draft=draft, pr_base=pr_base))

    # Phase 2 external checks: confirm every ready PR's GitHub reviews, Actions identities, and PR snapshot.
    still_ready = {}
    for number, ctx in ready_ctx.items():
        row_obj, seen, ci_fp, gh_reviews, journal_before = ctx
        head = seen[7]
        try:
            fresh_gh = fetch_pr_github_reviews(repo, number, graphql=graphql)
            if fresh_gh != gh_reviews:
                fresh_findings, fresh_missing, fresh_has_objection = _gh_review_findings(fresh_gh, head)
                row_obj["ready"] = False
                if fresh_has_objection:
                    row_obj["review"]["state"] = "rejected"
                    row_obj["review"]["unresolved"].extend(fresh_findings)
                    row_obj["next"].append({
                        "who": "作成側", "do": f"未解決の指摘 {len(fresh_findings)}件を修正または反証",
                        "resume": "指摘した側が現行版を再判定", "kind": "reject",
                    })
                elif fresh_missing:
                    row_obj["review"]["state"] = "unavailable"
                    row_obj["review"]["unresolved"].append({"severity": "High", "text": GITHUB_REVIEWS_UNAVAILABLE})
                    row_obj["next"].append({
                        "who": "進行役", "do": "GitHubのレビューを再取得",
                        "resume": "取得できたGitHubのレビュー一覧と未解決会話数", "kind": "github_reviews",
                    })
                else:
                    row_obj["next"].append({
                        "who": "進行役", "do": "照会中に GitHub のレビューが変化したため再照合",
                        "resume": "安定した GitHub レビュー応答", "kind": "github_reviews",
                    })
                continue
            if gate.workflow_runs(get, number, base, head, repo) != ci_fp:
                _flip_not_ready(
                    row_obj, who="進行役", action="照会中に Actions 実行が変化したため再照合",
                    resume="安定した Actions 実行", kind="checks", ci_reason="照会中に Actions 実行が変化した",
                )
                continue
            again = get(f"pulls/{number}")
            if _pr_snapshot(again) != seen:
                _flip_not_ready(
                    row_obj, who="進行役", action="PR が照会中に変化したため再照合",
                    resume="安定した PR 応答", kind="record", clear_tree=True,
                    ci_reason="PR が照会中に変化した", review_state="missing",
                )
                continue
            still_ready[number] = (row_obj, seen, journal_before)
        except UNREADABLE:
            _flip_not_ready(
                row_obj, who="進行役", action="PR の再確認に失敗したため再照合",
                resume="安定した応答で再照合", kind="record", clear_tree=True,
                ci_reason="PR の再確認に失敗", review_state="missing",
            )

    # Last external call.
    main_after = gate.main_head(get)
    require(main_after == base, "main moved during report")

    # Pure local journal barrier: no external calls run after main_after.
    for number, (row_obj, seen, journal_before) in still_ready.items():
        head = seen[7]
        tree = row_obj["tree"]
        try:
            require(journal_before is not None, "review journal changed during verification")
            gate.verify_journal(
                journal_dir, repo, number, base, head, tree,
                now_fn().astimezone(timezone.utc), expected_bytes=journal_before,
            )
        except UNREADABLE:
            _flip_not_ready(
                row_obj, who="進行役", action="台帳が照会中に変化したため再照合",
                resume="安定した台帳で再照合", kind="unreadable_record", review_state="rejected_unreadable",
            )

    taken_at = now_fn().astimezone(timezone.utc).isoformat(timespec="seconds")
    return {
        "taken_at": taken_at,
        "repository": repo,
        "base": base,
        "pinned_workflows": dict(PINNED_FILES),
        "workflow_drift": all_drift,
        "pulls": pull_rows,
    }


def _path_within(child, parent):
    if child == parent or child.is_relative_to(parent):
        return True
    for cand in (child, *child.parents):
        try:
            if os.path.samefile(cand, parent):
                return True
        except OSError:
            continue
    return False


def _write_atomic(out_real, payload):
    data = payload.encode("utf-8")
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb", dir=out_real.parent,
            prefix=".pr-report-", suffix=".tmp", delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, out_real)
    except (OSError, UnicodeError):
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository")
    parser.add_argument("directory", type=Path, help="trusted review journal directory outside the checkout")
    parser.add_argument("--pr", type=int, action="append", help="limit report to specific PR number(s)")
    parser.add_argument("--out", type=Path, help="write UTF-8 JSON report to this path instead of stdout")
    args = parser.parse_args()
    try:
        dir_real = args.directory.resolve()
        require(not _path_within(dir_real, ROOT), "use a separate review directory")
        _validate_inputs(args.repository, dir_real, numbers=args.pr)
        out_real = None
        if args.out is not None:
            out_real = args.out.resolve()
            require(not _path_within(out_real, ROOT), "output path must be outside the repository")
            require(not (_path_within(out_real, dir_real) or _path_within(dir_real, out_real)),
                    "output path must be outside the review directory")
            require(out_real.parent.is_dir() and not out_real.is_dir(), "cannot write report")
    except UNREADABLE as exc:
        print("hold:", str(exc) if type(exc) is ValueError else "missing or unreadable evidence", file=sys.stderr)
        return 1

    def _error_payload(reason):
        return json.dumps(
            {"status": "error", "repository": args.repository, "reason": reason, "pulls": []},
            ensure_ascii=False, indent=2,
        ) + "\n"

    if out_real is not None:
        try:
            _write_atomic(out_real, _error_payload("report collection in progress or interrupted"))
        except (OSError, UnicodeError) as write_exc:
            print(f"hold: cannot write report ({type(write_exc).__name__})", file=sys.stderr)
            return 1
    try:
        report = generate(args.repository, dir_real, numbers=args.pr)
    except UNREADABLE as exc:
        msg = str(exc) if type(exc) is ValueError else "missing or unreadable evidence"
        print("hold:", msg, file=sys.stderr)
        if out_real is not None:
            try:
                _write_atomic(out_real, _error_payload(msg))
            except (OSError, UnicodeError) as write_exc:
                print(f"hold: cannot write report ({type(write_exc).__name__})", file=sys.stderr)
        return 1
    if report["workflow_drift"]:
        paths = "、".join(sorted({item["path"] for item in report["workflow_drift"]}))
        print(f"warning: workflow drift detected ({paths})", file=sys.stderr)
    payload = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    try:
        if out_real is not None:
            _write_atomic(out_real, payload)
        else:
            data = payload.encode("utf-8")
            if hasattr(sys.stdout, "buffer"):
                sys.stdout.buffer.write(data)
                sys.stdout.buffer.flush()
            else:
                sys.stdout.write(payload)
    except (OSError, UnicodeError) as exc:
        print(f"hold: cannot write report ({type(exc).__name__})", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
