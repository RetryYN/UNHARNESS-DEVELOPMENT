"""Read-only comparison of GitHub Actions with the recorder's private, verified journal.

Run from a trusted installation outside the proposed change. No checkout,
script execution from the pull request, status publication or merge.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess
import sys

import review_records as records


WORKFLOWS = {"design": ".github/workflows/design.yml",
             "regression": ".github/workflows/pr-regression.yml"}
ACTIONS_APP = 15368


def require(condition, message):
    if not condition:
        raise ValueError(message)


def github(path):
    data = subprocess.check_output(["gh", "api", "--hostname", "github.com", path],
                                   stderr=subprocess.PIPE, timeout=30)
    return json.loads(data, object_pairs_hook=records.unique)


ABNORMAL = ("failure", "cancelled", "timed_out", "action_required", "startup_failure",
            "stale", "skipped", "neutral")


def _positive(value):
    return type(value) is int and value > 0


def actions_rows(get, url, field):
    response = get(url)
    require(isinstance(response, dict), "incomplete Actions list")
    items = response[field]
    require(isinstance(items, list) and type(response["total_count"]) is int
            and len(items) == response["total_count"], "incomplete Actions list")
    ids = [item["id"] for item in items]
    require(all(map(_positive, ids)) and len(ids) == len(set(ids)), "invalid Actions IDs")
    return items


def _run_identity(run, path, number, base, head, repository):
    require(run["event"] == "pull_request" and run["repository"]["full_name"] == repository
            and run["path"] == path and run["head_sha"] == head and _positive(run["id"])
            and _positive(run["run_attempt"]) and _positive(run["check_suite_id"]),
            "wrong workflow or revision")
    pr, = [p for p in run["pull_requests"] if _positive(p["number"]) and p["number"] == number]
    require(pr["base"]["sha"] == base and pr["head"]["sha"] == head, "wrong PR revision")
    return run["id"], run["run_attempt"], run["check_suite_id"], run["status"], run["conclusion"]


def workflow_runs(get, number, base, head, repository):
    runs = actions_rows(get, f"actions/runs?event=pull_request&head_sha={head}&per_page=100", "workflow_runs")
    result = {}
    for name, path in WORKFLOWS.items():
        run, = [r for r in runs if r["path"] == path]
        result[name] = _run_identity(run, path, number, base, head, repository)
    return result


def is_valid_approval(row, now):
    return (row.get("verified") is True and row.get("result") == "pass"
            and row.get("mission") == "red-team" and row.get("revoked") is False
            and all(isinstance(row.get(k), str) and row[k].strip()
                    for k in ("component", "composition", "expires"))
            and row["component"].strip() != row["composition"].strip()
            and datetime.fromisoformat(row["expires"]) > now)


def main_head(get):
    try:
        ref = get("git/ref/heads/main")
        require(isinstance(ref, dict), "cannot read main head")
        if "ref" in ref:
            require(ref["ref"] == "refs/heads/main", "cannot read main head")
        obj = ref.get("object")
        require(isinstance(obj, dict), "cannot read main head")
        if "type" in obj:
            require(obj["type"] == "commit", "cannot read main head")
        sha = obj.get("sha")
        require(isinstance(sha, str) and bool(re.fullmatch(r"[0-9a-f]{40}", sha)),
                "cannot read main head")
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        raise ValueError("cannot read main head") from None
    return sha


def observe_actions(get, number, base, head, repository=None):
    """A check can outlive its attempt. Bind even green checks to the current PR run."""
    if repository is None:
        repository = get(f"pulls/{number}")["base"]["repo"]["full_name"]
    before = workflow_runs(get, number, base, head, repository)
    checks = actions_rows(get, f"commits/{head}/check-runs?filter=latest&per_page=100", "check_runs")
    jobs = {}
    seen_jobs = set()
    for name, path in WORKFLOWS.items():
        run, attempt, suite, status, conclusion = before[name]
        require(_run_identity(get(f"actions/runs/{run}"), path, number, base, head, repository) == before[name],
                "workflow changed")
        candidates = [c for c in checks if c["name"] == name and c["app"]["id"] == ACTIONS_APP]
        if candidates:
            check, = candidates
            require(_positive(check["app"]["id"]) and check["head_sha"] == head
                    and _positive(check["check_suite"]["id"]) and check["check_suite"]["id"] == suite
                    and check["details_url"] == f"https://github.com/{repository}/actions/runs/{run}/job/{check['id']}",
                    "unbound check")

        def issued(n):
            return actions_rows(get, f"actions/runs/{run}/attempts/{n}/jobs?per_page=100", "jobs")

        current = issued(attempt)
        if current or candidates:
            # A stale check must match the most recent nonempty attempt. Never
            # skip a conflicting job or use history as evidence of current success.
            require(candidates, "missing check")
            n, history = attempt, current
            while not history and n > 1:
                n -= 1
                history = issued(n)
            job, = [j for j in history if j["name"] == name]
            require(_positive(job["run_id"]) and job["run_id"] == run and job["head_sha"] == head
                    and _positive(job["run_attempt"]) and job["run_attempt"] == n
                    and all(job[k] == check[k] for k in ("id", "status", "conclusion")), "wrong attempt")
            job_ids = {j["id"] for j in history}
            require(seen_jobs.isdisjoint(job_ids), "duplicate workflow job ID")
            seen_jobs.update(job_ids)
        if not current:
            incident = status == "completed" and conclusion in ABNORMAL
            require(incident or (status in ("queued", "in_progress", "waiting", "requested", "pending")
                                 and conclusion is None), "unconfirmed job absence")
            if incident:
                require(not issued(attempt), "job appeared during observation")
            jobs[name] = dict(outcome=None, conclusions=None,
                              incident=dict(id=run, attempt=attempt) if incident else None)
            continue
        completed = check["status"] == status == "completed"
        outcome = check["conclusion"] if completed and check["conclusion"] == conclusion else None
        jobs[name] = dict(id=check["id"], outcome=outcome,
                          conclusions=(check["conclusion"], conclusion) if completed else None)
    require(before == workflow_runs(get, number, base, head, repository), "PR CI changed during observation")
    return jobs


def check_actions(get, number, base, head, repository=None):
    jobs = observe_actions(get, number, base, head, repository)
    for name, job in jobs.items():
        require(job["outcome"] == "success", f"{name}: not successful on this head")
    return {name: job["id"] for name, job in jobs.items()}


def check_review(evidence, repo, number, now, directory=None, current=None):
    """Only the trusted recorder checks provenance and independence at collection time."""
    if directory is not None:
        records.verify_journal_markdown(directory, number, current=current)
    rows = evidence["verdicts"]
    revoked_ids = {
        row["withdraws"] for row in rows
        if row.get("result") == "withdrawn" and isinstance(row.get("withdraws"), str)
    }
    for row in rows:
        if row.get("result") not in ("pass", "resolved"):
            continue
        if row.get("id") in revoked_ids or row.get("revoked") is True:
            continue
        if current is not None and (row.get("base"), row.get("head"), row.get("tree")) != current:
            continue
        if (records.is_md_ref(row.get("source"))
                or records.is_md_ref(row.get("component"))
                or records.is_md_ref(row.get("composition"))):
            require("source_sha256" in row, "unhashed review markdown")
    require(evidence["writers"][str(number)]["complete"], "incomplete writer history")
    approved = []
    valid = []
    resolved = set()
    for row in rows:
        require(row["repository"] == repo, "wrong repository")
        if not row["verified"]:
            continue
        when = datetime.fromisoformat(row["at"])
        require(when <= now, "future review")
        if row["result"] == "resolved":
            resolved.update(row["resolves"])
        if row["result"] == "pass":
            approved.append(row)
            if is_valid_approval(row, now):
                valid.append(row)
    require(len({row["family"] for row in approved}) == len(approved), "ambiguous reviews")
    # A newer valid re-review settles only the same family's older objections.
    for row in rows:
        if row["result"] == "reject" and row["id"] in resolved:
            continue
        if any(r["family"] == row["family"] and datetime.fromisoformat(r["at"]) >
               datetime.fromisoformat(row["at"]) for r in valid):
            continue
        require(row["result"] != "reject" and not any(
            f.get("state") != "resolved" and f["severity"].strip().lower() != "low"
            for f in row.get("findings", [])), "unresolved finding")
    # Integration requires both individual and combined observations, not an ordinary approval.
    require(valid, "no current independent integration review")


def verify_journal(directory, repo, number, base, head, tree, now=None, *, expected_bytes=None):
    journal = Path(directory) / f"{number}.jsonl"
    require(journal.is_file(), "no review journal")
    journal_before = journal.read_bytes()
    if expected_bytes is not None:
        require(journal_before == expected_bytes, "review journal changed during verification")
    records.verify_journal_markdown(directory, number, current=(base, head, tree))
    data = records.evidence(directory, number, base, head, tree,
                            as_of=now if now is not None else datetime.now(timezone.utc))
    check_review(data, repo, number, now if now is not None else datetime.now(timezone.utc),
                 directory=directory, current=(base, head, tree))
    require(journal.is_file() and journal.read_bytes() == journal_before,
            "review journal changed during verification")


def verify(repo, number, directory, read=github):
    """Confirm PR, required CI, main head, and private review journal as of observation.

    Order: PR re-read -> main re-read (last external call) -> local journal check
    (snapshot raw journal bytes before verification and re-read after check_review).
    Known limit: a PR head move during the final main read, a main advance after it, or
    a journal change after the final bytes read is unobserved here; actual merges still
    require `--match-head-commit`, a pre-merge base recheck, and GitHub branch protection rules.
    """
    require(re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repo)
            and number > 0, "invalid target")

    def get(path):
        return read(f"repos/{repo}/{path}")

    def target():
        pr = get(f"pulls/{number}")
        require(type(pr["number"]) is int and pr["number"] == number
                and pr["base"]["repo"]["full_name"] == repo
                and pr["state"] == "open" and pr["draft"] is False and pr["merged"] is False
                and pr["base"]["ref"] == "main" and pr["mergeable"] is True, "PR is not ready")
        return records.version(pr["base"]["sha"], pr["head"]["sha"], pr["merge_commit_sha"])

    base, head, merge = target()
    main_before = main_head(get)
    require(main_before == base, "main differs from PR base; update the PR")
    merged = get(f"commits/{merge}")
    require([p["sha"] for p in merged["parents"]] == [base, head], "merge parents changed")
    tree = merged["commit"]["tree"]["sha"]
    records.version(base, head, tree)
    require(get(f"compare/{base}...{head}")["behind_by"] == 0, "branch behind main")
    jobs = check_actions(get, number, base, head, repo)
    require(target() == (base, head, merge), "PR moved during verification")
    main_after = main_head(get)
    require(main_after == main_before, "main moved during verification")
    verify_journal(directory, repo, number, base, head, tree)
    return dict(repository=repo, pr=number, base=base, head=head, tree=tree, jobs=jobs)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository")
    parser.add_argument("pr", type=int)
    parser.add_argument("directory", type=Path, help="trusted per-repository journal outside the checkout")
    args = parser.parse_args()
    try:
        root = Path(__file__).resolve().parents[1]
        require(not args.directory.resolve().is_relative_to(root), "use a separate review directory")
        result = verify(args.repository, args.pr, args.directory)
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError) as exc:
        print("hold:", str(exc) if type(exc) is ValueError else "missing or unreadable evidence", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
