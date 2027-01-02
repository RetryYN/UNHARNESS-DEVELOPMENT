"""Hand one PR from required CI to receipt using the existing checks.

Reads GitHub only. `record` appends to the private journal. Nothing here merges,
publishes a status or writes to GitHub. Run from a trusted installation.
"""
import argparse
from dataclasses import asdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

import development_supervisor as supervisor
import merge_evidence as gate
import progress_sync as sync
import review_records as records
from design_views import ROOT, read, require

# Ledger names for journal families. FAMILIES stays as is, so old verdicts keep their meaning.
ALIASES = {"gemini": "antigravity", "gpt": "codex"}
UNREADABLE = (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError)
VERDICT = {"repository", "pr", "id", "kind", "source", "at", "verified", "independent", "mission", "result",
           "family", "base", "head", "tree", "writers", "writers_complete", "component", "composition",
           "expires", "findings"}
OPTIONAL = {"source_sha256", "started_at"}
OBJECTION = {"repository", "pr", "id", "kind", "source", "at", "verified", "independent", "result",
             "family", "base", "head", "tree"}  # Enough to record a rejection or a serious finding.


def series(name):
    key = records.family(name)
    return ALIASES.get(key, key)  # An unknown name stays unknown and never approves.


def reason(error):
    return str(error) if type(error) is ValueError else "missing or unreadable evidence"


def next_step(repo, number, base, head, directory, get=gate.github):
    """One next action for this exact version. Anything unconfirmed is a hold with its reason.

    When `verify` completes at least one PR read, no external read runs after `verify`;
    its final PR read is checked against `seen` (if `verify` raises `ValueError`—such as
    invalid JSON—before its first PR read completes, `before_merge` returns a hold/review
    step and falls back to re-reading the PR; other `UNREADABLE` errors such as HTTP
    errors or timeouts exit directly to `hold` without re-reading).
    Known limit: `merge_evidence` is a read-only snapshot (a PR head move during the final
    main read, a main advance after it, or a journal change after the final bytes read is
    unobserved), so actual merges still require `--match-head-commit`, a pre-merge base
    recheck, and GitHub branch protection.
    """
    version = dict(repository=repo, pr=number, base=base, head=head)
    verified_pulls = []

    def step(action, **details):
        return dict(version, action=action, **details)

    def pr_state(pr):
        require(sync.pull_matches(pr, repo, number) and pr["base"]["sha"] == base
                and pr["head"]["sha"] == head, "PR version differs from the requested one")
        return (pr["state"], pr["draft"], pr["merged"], pr["merge_commit_sha"])

    def current():
        pr = get(f"repos/{repo}/pulls/{number}")
        return pr, pr_state(pr)

    def observed(path):
        data = get(path)
        if path == f"repos/{repo}/pulls/{number}":
            verified_pulls.append(data)
        return data

    def before_merge():
        signal = supervisor.ci_route(repo, number, base, head, get)
        action = signal["action"]
        if action == "check_ci":
            return step("wait_ci")
        if action == "investigate":
            found = [supervisor.Incident(repo, number, base, head, name, job)
                     for name, job in signal["jobs"].items()]
            found += [supervisor.RunIncident(repo, number, base, head, name, run["id"], run["attempt"])
                      for name, run in signal["runs"].items()]
            return step("investigate", incidents=[asdict(row) for row in found])
        if action != "check_independent_review":
            return step("hold", reason={"draft": "PR is a draft", "refresh": "PR moved or is not open on main",
                                        "unavailable": "cannot confirm required CI"}[action])
        try:
            result = gate.verify(repo, number, directory, observed)
        except ValueError as error:
            missing = str(error) in ("no review journal", "no current independent integration review")
            return step("independent_review" if missing else "hold", reason=reason(error))
        require((result["base"], result["head"]) == (base, head), "PR version differs from the requested one")
        return step("merge_evidence", evidence=result)

    def after_merge(pr):
        main = get(f"repos/{repo}/git/ref/heads/main")["object"]["sha"]
        merge = sync.merged_commit(pr, repo, main, get)
        if merge is None:
            return step("hold", reason="PR closed without merge")
        action = sync.main_ci_action(repo, merge, get)
        return step({"check_main_ci": "wait_main_ci", "investigate_main_ci": "investigate_main_ci",
                     "receive": "receive"}[action], merge=merge)

    try:
        records.version(base, head, head)
        pr, seen = current()
        result = before_merge() if pr["state"] == "open" else after_merge(pr)
        final_state = pr_state(verified_pulls[-1]) if verified_pulls else current()[1]
        require(final_state == seen, "PR changed during observation")
        return result
    except UNREADABLE as error:
        return step("hold", reason=reason(error))


def record(directory, verdict):
    """Append one reviewer verdict, and its writers once confirmed. Everything given is copied unchanged.

    Re-sending the same `id` with a newly added or changed `started_at` fails with
    `conflicting id or unknown channel` and leaves the existing row untouched; `started_at` is
    optional and does not affect pass/fail, or it can be recorded under a new `id` with a later
    `at` (same `at` with a new `id` causes `ambiguous reviews` at merge verification).
    """
    allowed = VERDICT | OPTIONAL
    require(isinstance(verdict, dict) and OBJECTION <= set(verdict) <= allowed,
            "missing or unknown fields: " + ", ".join(sorted(OBJECTION - set(verdict) | set(verdict) - allowed)))
    require(verdict["kind"] in ("github", "external") and verdict["result"] in ("pass", "reject"),
            "only a reviewer's pass or reject: use review_records.py for the rest")
    require(isinstance(verdict["repository"], str) and verdict["repository"].strip(), "empty repository")
    pr, writers = verdict["pr"], verdict.get("writers")
    current = records.version(verdict["base"], verdict["head"], verdict["tree"])
    verdict_row = dict(verdict, family=series(verdict["family"]), revoked=False)
    if "started_at" in verdict:
        records.validate_started_at(verdict_row)
    rows = [records.encode(verdict_row)]

    def settled(lines):
        return records.reconcile(lines, pr, current, set(), as_of=datetime.now(timezone.utc), root=directory)[2]

    settled(rows)  # Refuse malformed verdict fields before inspecting findings or creating the journal.
    confirmed = (verdict["verified"] is True and verdict.get("writers_complete") is True
                 and records.named(writers) is not None)
    # The gate holds on these even when unverified. Never lose one over what only an approval needs.
    objection = records.is_objection(verdict_row)
    if not objection:
        require(VERDICT <= set(verdict) <= allowed, "missing fields: " + ", ".join(sorted(VERDICT - set(verdict))))
        require(confirmed, "confirm the original and every writer before recording a pass")
        require(all(isinstance(verdict[k], str) and verdict[k].strip()
                    for k in ("mission", "component", "composition", "expires")), "empty evidence")
        require(datetime.fromisoformat(verdict["expires"]).tzinfo is not None, "expiry needs a time zone")
    # Validate markdown integrity before locking or creating the journal.
    records.validate_markdown_row(verdict_row, root=directory, writing=True)
    if confirmed:  # An unconfirmed list would unsettle every other declaration for this head.
        writers_row = dict(
            pr=pr, id=f"{verdict['id']}:writers", kind="writers", head=verdict["head"], complete=True, verified=True,
            families=sorted({series(n) for n in writers}), at=verdict["at"], source=verdict["source"])
        records.validate_markdown_row(writers_row, root=directory, writing=True)
        rows.insert(0, records.encode(writers_row))
    # One lock covers the check and both lines. A bad line would make the whole journal unreadable.
    with records.journal(directory, pr) as stream:
        lines = stream.readlines()
        new = [line for line in rows if line not in lines]
        require(settled(lines + new) or objection or not settled(lines),
                "verdict would unsettle the recorded writers")
        stream.write(b"".join(new))
        stream.flush()
        os.fsync(stream.fileno())


def receipt(step, link, given, request):
    """The link with a receipt that progress_sync accepts. `given` is what the receiver confirmed.

    The original request and base go with it, so later policy or source revisions keep the receipt.
    """
    require(step["action"] == "receive", f"not ready for receipt: {step.get('reason', step['action'])}")
    require(isinstance(given, dict) and set(given) == {"ref", "recipient", "verified"}, "incomplete receipt")
    require((link["repo"], link["number"], link["head"]) == (step["repository"], step["pr"], step["head"]),
            "link does not match the observed PR")
    decision = dict({k: link[k] for k in ("repo", "number", "head", "run")}, **given,
                    request=request, base=step["base"], commit=step["merge"], kind="received", valid=True)
    result = dict(link, request=request, base=step["base"], decision=decision)
    sync.require_receipt(sync.checked_decision(result, step["base"]), result, step["base"], step["merge"])
    return result


def pages(path, paginate):
    if not paginate:
        return gate.github(path)
    data = subprocess.check_output(["gh", "api", "--hostname", "github.com", "--paginate", "--slurp", path],
                                   stderr=subprocess.PIPE, timeout=120)
    return json.loads(data, object_pairs_hook=records.unique)


def moved(host, link, task):
    """Why the PR is not the build that was received. Empty if the versions do not explain it."""
    order, live = host["orders"][task], host["live"][task]
    target, built = sync.dev.target(order, live), live.get("build_output")
    if link["head"] != target:
        if "accepted_head" not in live and isinstance(built, dict) and built.get("head") == link["head"]:
            return "the control file does not hold the received build, pass the output of worker_dispatch.py state"
        return f"the link names {link['head']}, the received build is {target}"
    if link["run"] != live["snapshot"]["run"]:
        return "the link belongs to another run"
    pr = pages(f"repos/{link['repo']}/pulls/{link['number']}", False)
    if pr["head"]["sha"] != target:
        return f"the PR moved to {pr['head']['sha']} after the build {target} was received"
    if pr["base"]["sha"] != order["base"]:
        return f"the PR base is {pr['base']['sha']}, the order used {order['base']}"
    return ""


def receive(host, links, task, given, previous=None):
    """Record a receipt only while progress_sync itself reports the task as waiting for one."""
    link = links[task]
    require(isinstance(link, dict), "no PR is bound to this task")

    def refreshed(rows, expected):
        report = sync.refresh(host, link["repo"], rows, pages, previous=previous)
        found = report["states"].get(task)
        why = ""
        if found == "refresh" != expected:
            try:
                why = moved(host, link, task)
            except UNREADABLE:
                pass  # The reason only helps. The state alone refuses.
        require(found == expected, f"task state is {found}, not {expected}" + (why and ": " + why))
        return report

    # A receipt can hide a changed run or replace a rejection, so look before adding it.
    refreshed(links, "receive")
    # That state also proves the link has the order's base. The journal is not read after a merge.
    order = host["orders"][task]
    step = next_step(link["repo"], link["number"], order["base"], link["head"], None,
                     lambda path: pages(path, False))
    links = dict(links, **{task: receipt(step, link, given, order["run"])})
    return dict(links=links, refresh=refreshed(links, "received"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True, dest="command")
    ask = commands.add_parser("next", help="show the next action")
    ask.add_argument("repository")
    ask.add_argument("pr", type=int)
    ask.add_argument("base")
    ask.add_argument("head")
    ask.add_argument("directory", type=Path, help="private journal outside the checkout")
    add = commands.add_parser("record", help="append a reviewer verdict read from stdin")
    add.add_argument("directory", type=Path)
    got = commands.add_parser("receive", help="read a receipt from stdin and recompute progress")
    got.add_argument("host", type=Path)
    got.add_argument("links", type=Path)
    got.add_argument("task")
    got.add_argument("--previous", type=Path, help="previous checkpoint")
    args = parser.parse_args()
    try:
        if args.command != "receive":
            require(not args.directory.resolve().is_relative_to(ROOT), "use a separate review directory")
        if args.command == "next":
            result = next_step(args.repository, args.pr, args.base, args.head, args.directory)
        else:
            given = json.load(sys.stdin.buffer, object_pairs_hook=records.unique)
            if args.command == "record":
                record(args.directory, given)
                result = dict(recorded=given["id"])
            else:
                previous = read(args.previous) if args.previous else None
                require(args.previous is None or previous is not None, "invalid previous checkpoint")
                result = receive(read(args.host), read(args.links), args.task, given, previous)
    except UNREADABLE as error:
        print("hold:", reason(error), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
