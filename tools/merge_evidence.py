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


def observe_actions(get, number, base, head):
    """Bind check runs to their workflow and actual PR revision, not just job names."""
    response = get(f"commits/{head}/check-runs?filter=latest&per_page=100")
    checks = response["check_runs"]
    require(len(checks) == response["total_count"], "incomplete check list")
    jobs = {}
    for name, path in WORKFLOWS.items():
        candidates = [c for c in checks if c["name"] == name and c["app"]["id"] == ACTIONS_APP]
        require(len(candidates) == 1, f"{name}: missing or ambiguous")
        check = candidates[0]
        require(check["head_sha"] == head, f"{name}: wrong head")
        match = re.fullmatch(r"https://github\.com/[^/]+/[^/]+/actions/runs/([0-9]+)/job/([0-9]+)",
                             check["details_url"])
        require(match and int(match[2]) == check["id"], f"{name}: unexpected job")
        run = get(f"actions/runs/{match[1]}")
        require(run["path"] == path and run["head_sha"] == head and run["event"] == "pull_request"
                and run["check_suite_id"] == check["check_suite"]["id"]
                and any(p["number"] == number and p["base"]["sha"] == base and p["head"]["sha"] == head
                        for p in run["pull_requests"]), f"{name}: wrong workflow or revision")
        completed = check["status"] == run["status"] == "completed"
        outcome = check["conclusion"] if completed and check["conclusion"] == run["conclusion"] else None
        # A timed-out job can belong to a failed run. Preserve the exact agreement
        # required for merge while exposing both completed results to the planner.
        jobs[name] = {"id": check["id"], "outcome": outcome,
                      "conclusions": (check["conclusion"], run["conclusion"]) if completed else None}
    return jobs


def check_actions(get, number, base, head):
    jobs = observe_actions(get, number, base, head)
    for name, job in jobs.items():
        require(job["outcome"] == "success", f"{name}: not successful on this head")
    return {name: job["id"] for name, job in jobs.items()}


def check_review(evidence, repo, number, now):
    """Only the trusted recorder checks provenance and independence at collection time."""
    require(evidence["writers"][str(number)]["complete"], "incomplete writer history")
    rows = evidence["verdicts"]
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
            if (row.get("mission") == "red-team" and row.get("revoked") is False
                    and all(isinstance(row.get(k), str) and row[k].strip()
                            for k in ("component", "composition", "expires"))
                    and row["component"].strip() != row["composition"].strip()
                    and datetime.fromisoformat(row["expires"]) > now):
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


def verify(repo, number, directory, read=github):
    require(re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repo)
            and number > 0, "invalid target")

    def get(path):
        return read(f"repos/{repo}/{path}")

    def target():
        pr = get(f"pulls/{number}")
        require(pr["state"] == "open" and pr["draft"] is False and pr["merged"] is False
                and pr["base"]["ref"] == "main" and pr["mergeable"] is True, "PR is not ready")
        return records.version(pr["base"]["sha"], pr["head"]["sha"], pr["merge_commit_sha"])

    base, head, merge = target()
    merged = get(f"commits/{merge}")
    require([p["sha"] for p in merged["parents"]] == [base, head], "merge parents changed")
    tree = merged["commit"]["tree"]["sha"]
    records.version(base, head, tree)
    require(get(f"compare/{base}...{head}")["behind_by"] == 0, "branch behind main")
    jobs = check_actions(get, number, base, head)
    require(target() == (base, head, merge), "PR moved during verification")
    require((directory / f"{number}.jsonl").is_file(), "no review journal")
    data = records.evidence(directory, number, base, head, tree, as_of=datetime.now(timezone.utc))
    check_review(data, repo, number, datetime.now(timezone.utc))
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
