"""Turn one snapshot into the facts that merge.rego reads. The rules there decide what stops a merge.
This is more than a change of format: it matches versions, reads types and compares records before JSON can blur them.
Git results, the stacks and their order, the choice of affected tests, what counts as a trial merge, which pull
request a decision names and the reading of a run's form come from pr_check.py, so errors there reach both sides.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json


def facts(check, repo, snapshot, report):
    """One input per pull request. `report` supplies the merge order and stacks only."""
    rows = {row["number"]: row for row in snapshot["pulls"]}
    result, base = {}, repo.commit(snapshot["base"])
    pulls = {number: check.Pull(repo, row, base) for number, row in rows.items()}
    trees = {t for p in pulls.values() for t in (repo.tree(p.head), *(() if p.conflicts else (p.tree,)))}
    runs = [check._run(row) for row in snapshot.get("runs", [])]
    verdicts = snapshot.get("verdicts", [])
    if not isinstance(verdicts, (list, tuple)):
        verdicts = [None]  # Nobody knows whose decisions the broken list held.
    for pull in pulls.values():
        pull.heads, pull.listed = [p.head for p in pulls.values()], trees
    stages = [(pulls[step["pr"]], step["tree"]) for step in report["order"] if "tree" in step]
    together, places = _together(check, repo, base, stages, runs)
    for known in report["pulls"]:
        number = known["pr"]
        row = rows[number]
        pull = pulls[number]
        table = snapshot.get("writers")
        writers = table.get(str(number)) if isinstance(table, dict) else None
        writers = writers if isinstance(writers, dict) else {}
        families = writers.get("families")
        github = row.get("reviews")
        fetched = isinstance(github, dict) and "error" not in github
        result[number] = {
            "draft": bool(row.get("draft")), "merged": row.get("state") == "MERGED", "conflicts": bool(pull.conflicts),
            "planned_conflicts": bool((known["planned"] or {}).get("conflicts")),
            "waits_for_parent": _waits_for_parent(row),
            "stale_leads": [d["pr"] for d in known["depends"] if d["state"] == "stale"],
            "suites": [_suite(check, pull, path, snapshot, runs, places.get(number, {})) for path in sorted(pull.needed)],
            "together": together.get(number, []),
            # A decision that names no pull request may be meant for any of them.
            "verdicts": [_verdict(check, pull, v if isinstance(v, dict) else {}) for v in verdicts
                         if check._number(v) in (None, number)],
            "writers": {"complete": writers.get("complete") is True,
                        "families": [_family(f) for f in families] if isinstance(families, (list, tuple)) else []},
            "github": {"fetched": fetched, **({"open_threads": _whole(github.get("open_threads")), "reviews": [
                _review(check, pull, r if isinstance(r, dict) else {}) for r in github["reviews"]]
                if isinstance(github.get("reviews"), list) else None} if fetched else {})}}
    return result


def _waits_for_parent(row):
    """A missing parent is explicit absence. An invalid reference leaves the input incomplete."""
    parent = row.get("parent")
    if parent is None:
        return False
    return True if type(parent) is int and parent > 0 and parent != row["number"] else None


EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _at(row, key="at"):
    """Microseconds since 1970 as stated by the issuer, or None. A time without its offset proves nothing.
    Whole numbers, because seconds with a fraction can make two different times equal."""
    try:
        at = datetime.fromisoformat(row[key])
    except (KeyError, TypeError, ValueError):
        return None
    return (at - EPOCH) // timedelta(microseconds=1) if at.tzinfo else None


def _whole(value):
    """An integer as the issuer wrote it, or None. JSON makes 1.0 the same number as 1."""
    return value if type(value) is int else None


def _review(check, pull, row):
    """GitHub may state no author or no commit, but it always has the field. The rules refuse what is left out here."""
    commit = row.get("commit", "")
    return {**{k: row[k] for k in ("author", "state") if k in row}, "at": _at(row),
            "same_head": commit == pull.head if commit is None or check._sha(commit) else None}


def _family(name):
    """Upper and lower case are the same name in every script. The rules only compare the result."""
    return name.strip().casefold() if isinstance(name, str) else name


def _said(row):
    """Everything the issuer wrote apart from when and where. A field left out is not the same as an empty one."""
    words = {k: v for k, v in row.items() if k not in ("source", "at", "suite")} | {"family": _family(row.get("family"))}
    return hashlib.sha256(json.dumps(words, sort_keys=True).encode()).hexdigest()


def _verdict(check, pull, row):
    """A broken field is passed on as it is. The rules have to refuse it."""
    repo = pull.repo
    head, seen = (repo.known(row[k]) if check._text(row.get(k)) else None for k in ("head", "base"))
    tests, paths = pull.moved(seen) if seen else (set(), set())
    return {**{k: row.get(k) for k in ("head", "base", "source", "result")},
            "family": _family(row.get("family")), "said": _said(row), "integer_pr": type(row.get("pr")) is int,
            "verified": row.get("verified") is True, "at": _at(row), "same_head": head == pull.head,
            "moved": not seen or bool(tests & set(pull.needed) - {check.DOCS} or paths & set(pull.paths)),
            "findings": row.get("findings", []), "removals": row.get("removals", [])}


def _result(at, run):
    """What the runner reported, with the times it stated. Its place among the runs tells equal reports apart."""
    return {"record": at, "tree": run["tree"], "os": run["env"]["os"], "clean": run["clean"], "exit": run["exit"], "at": _at(run),
            "ended": _at(run, "ended"), "selected": run["selected"], "events": run["events"]}


def _together(check, repo, base, stages, runs):
    """Runs on the content of several pull requests, listed for each of those, and where each run is listed.
    Whether they failed, and whether that is over, is left to the rules."""
    plans = [tree for _, tree in stages]
    groups, contents, listed, places = {}, {}, {}, {}
    for at, run in enumerate(runs):
        torn = "unreadable" in run
        # The content of one pull request, alone or in its planned merge, is judged with that pull request.
        if (torn or run["clean"]) and not any(run["tree"] in pull.listed for pull, _ in stages):
            groups.setdefault((run["tree"], run["suite"], at if torn else run["env"]["os"]), []).append(at)
    for end, tree in enumerate(plans):
        contents.setdefault(tree, list(range(end + 1)))
    if any(tree not in contents for tree, *_ in groups):
        for i, (one, _) in enumerate(stages):
            top = repo.join(one.tree, base, one.head)
            for j in range(i + 1, len(stages)):
                tree, conflicts = repo.merge(top, stages[j][0].head)
                if not conflicts:
                    contents.setdefault(tree, [i, j])

    def stated(pull, run):
        """The parents show a merge of this version into something that is not the history of the base."""
        others = [repo.known(p) for p in check._parents(repo, run) if p != pull.head]
        return check._trial(pull, run) and not all(p and repo.contains(base, p) for p in others)

    def reaches(i, members, suite, plan):
        """Whether what this one adds to those below it can affect the test."""
        pull = stages[i][0]
        below = {pull.fork} | {repo.merge_base(stages[m][0].head, pull.head) for m in members if m < i}
        top = [one for one in below if not any(one != other and repo.contains(other, one) for other in below)]
        own = set.intersection(*(set(repo.changed(one, pull.head)) for one in top))
        return suite is None or suite in check.needed(repo, own, plan, pull.head)

    for (tree, suite, system), group in groups.items():
        rebuilt = tree in contents
        members = contents[tree] if rebuilt else [
            i for i, (pull, _) in enumerate(stages) if any(stated(pull, runs[at]) for at in group)]
        # The present plan that holds all of them and still has the test.
        plan = next((t for t in plans[members[-1]:] if suite is None or suite in repo.files(t)), None) if members else None
        if plan is None:
            continue
        last = next((i for i in reversed(members) if reaches(i, members, suite, plan)), None)
        torn, document = "unreadable" in runs[group[0]], suite == check.DOCS
        ids = lambda ref: [] if torn or document else repo.ids(suite, ref)[0]
        row = {"suite": suite, "document": document, "unreadable": torn, "rebuilt": rebuilt, "reached": last is not None,
               "os": None if torn else system, "record": group[0] if torn else None,
               "then": ids(tree if rebuilt else plan), "now": ids(plan),
               "runs": [] if torn else [_result(at, runs[at]) for at in group],
               "again": [] if torn else [_result(at, r) for at, r in enumerate(runs) if "unreadable" not in r
                                         and (r["tree"], r["suite"]) == (plan, suite)]}
        for i in members:
            number = stages[i][0].number
            rows = listed.setdefault(number, [])
            places.setdefault(number, {}).update(dict.fromkeys(group, len(rows)))
            rows.append(row | {"last": i == last})
    return listed, places


def _suite(check, pull, path, snapshot, runs, places):
    repo, document = pull.repo, path == check.DOCS
    group, checks = check.ci_group(path), pull.row.get("checks")
    fetched = isinstance(checks, list)
    environments = snapshot.get("environments", {})
    systems = environments.get(path, []) if isinstance(environments, dict) else None
    before, after = (repo.files(ref).get(path) for ref in (pull.fork, pull.head))
    removed = []
    if not document and before and before != after:
        old, new = (repo.ids(path, ref)[0] for ref in (pull.fork, pull.head))
        # A suite whose names cannot be read is still named itself when it disappears.
        removed = [i for i in old if i not in new] or ([] if after or old else [path])
    # The exact tested content: this version, or its planned merge into the current base.
    trees = {repo.git("rev-parse", pull.head + "^{tree}").strip(): pull.fork}
    if not pull.conflicts:
        trees[pull.tree] = pull.base
    covered = group is not None and group in check.ci.triggered(pull.paths)

    def names(run):
        declared, whole = pull.ids(path, run)
        return {"declared": [] if document else declared, "names_known": whole}

    # Distinguish the original records before extracting one step or converting counts.
    # list.index would collapse boolean, integer and floating-point values that compare equal.
    hosted, records = [], {}
    if fetched and covered:
        for index, run in enumerate(checks):
            record = records.setdefault(json.dumps(run, sort_keys=True), index)
            detail = _hosted(check, pull, path, group, run if isinstance(run, dict) else {})
            hosted.append(detail | {"record": record})

    return {
        "path": path, "document": document, "systems": systems if isinstance(systems, list) else None,
        "removed": removed, "deleted": path not in repo.files(pull.head if pull.conflicts else pull.tree),
        "hosted_fetched": fetched, "covered": covered,
        "workflow_known": all(repo.files(r).get(check.WORKFLOW) == check.ci.DESIGN_BLOB for r in (pull.base, pull.head)),
        "hosted": hosted,
        "local": [{**_result(at, run), "together": places.get(at), "own_tree": run["tree"] in trees,
                   "planned": not pull.conflicts and run["tree"] == pull.tree, "trial": check._trial(pull, run),
                   "affected": run["tree"] in trees and path in pull.moved(trees[run["tree"]])[0], **names(run)}
                  for at, run in enumerate(runs) if run["suite"] == path and "unreadable" not in run],
        "unread": [_unread(check, pull, run, trees) | {"record": at, "together": places.get(at)}
                   for at, run in enumerate(runs) if run["suite"] in (path, None) and "unreadable" in run]}


def _unread(check, pull, run, trees):
    """What is left of a broken record. The rules decide which pull requests it holds."""
    seen = pull.repo.known(run["commit"])
    return {"own_tree": run["tree"] in trees, "trial": check._trial(pull, run), "commit_known": bool(seen),
            "commit_own_tree": bool(seen) and pull.repo.tree(seen) in trees, "other_tree": run["tree"] in pull.listed,
            "legible": bool(run["tree"] and run["commit"] and not run["torn"]),
            "names_this": pull.head in run["parents"], "names_any": bool(set(pull.heads) & set(run["parents"]))}


def _part(row, key):
    """What a broken report holds below this key is unknown, as if it had been left out."""
    return row[key] if isinstance(row.get(key), dict) else {}


def _hosted(check, pull, path, group, run):
    step = _part(_part(run, "steps"), group)
    base = run.get("merged_into") and pull.repo.known(run["merged_into"])
    head = run.get("head")
    # Unreadable fields cannot prove success. Keep the fact types stable so an unrelated
    # run cannot invalidate another head's results. An unreadable head still gives null.
    system = _part(run, "env").get("os")
    result = step.get("conclusion") if not run.get("error") else None
    return {"run": run.get("run"), "attempt": run.get("attempt"),
            "integers": all(type(run.get(k)) is int for k in ("run", "attempt")),
            "same_head": head == pull.head if check._sha(head) else None,
            "os": system if check._text(system) else "unknown",
            "conclusion": result if check._text(result) else "unavailable",
            "base_known": bool(base), "affected": bool(base) and path in pull.moved(base)[0],
            "tests": _whole(step.get("tests")), "skipped": _whole(step.get("skipped", 0))}
