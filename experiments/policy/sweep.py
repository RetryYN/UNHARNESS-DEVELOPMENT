"""Break one field of a record at a time and ask pr_check.py and OPA about each broken copy.
The recorded cases only hold what the baseline's authors thought of. This looks between them.
"""
import argparse
from collections import Counter
from copy import deepcopy
import json
from pathlib import Path
from random import Random
import re
import sys
from tempfile import TemporaryDirectory

from compare import ROOT, evaluate, extract, remember
from facts import facts

ODD = (None, "", " ", "\x1c", "x", "1", 0, 1, 1.0, 1.5, -1, True, False, [], [None], {})
GONE = object()


def places(value, path=()):
    """Every field and list item below a record, and the record itself."""
    yield path
    for key, below in value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ():
        yield from places(below, (*path, key))


def put(record, path, value):
    """A copy in which one place is another value, or missing."""
    if not path:
        return value
    copy = deepcopy(record)
    target = copy
    for key in path[:-1]:
        target = target[key]
    if value is GONE:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return copy


def at(record, path):
    for key in path:
        record = record[key]
    return record


def variants(record):
    """(what was done, copy) for each place. Text is also written in ways that people and scripts vary."""
    for path in places(record):
        if not path:
            continue
        old = at(record, path)
        others = [GONE, *ODD]
        if isinstance(old, str):
            others += [old.upper(), f" {old} ", f"\x1c{old}", old.replace("ss", "ß")]
        if isinstance(old, (int, float)):
            others += [old + 1, old + 0.5, float(old), str(old)]
        for new in others:
            if new is GONE or json.dumps(new) != json.dumps(old):
                what = "gone" if new is GONE else "= " + json.dumps(new, ensure_ascii=False)
                yield ".".join(map(str, path)) + " " + what, put(record, path, new)


def beside(snapshot, row):
    """The same snapshot with another form of its first pull request."""
    return {"pulls": [row, *snapshot["pulls"][1:]]}


def situations(f, tests):
    """Pull requests that may merge, holding between them every kind of record. `f` is the baseline's fixture."""
    clock = lambda n: f"2026-12-28T00:00:{n:02}+00:00"
    head = f.branch(f.base, {"tools/a.py": "A = 2 - 1\n"})
    words = {"findings": [], "removals": []}
    finding = {"severity": "Medium", "text": "t", "state": "open"}
    reviews = [{"author": a, "state": s, "commit": c, "at": clock(n)} for n, (a, s, c) in enumerate(
        [("strasse", "CHANGES_REQUESTED", f.base), ("strasse", "APPROVED", None)])]

    def shared(head, gone="Core.test_gone"):
        return {"verdicts": [
            f.verdict(head, family="anthropic", result="reject", at=clock(1), findings=[finding], removals=[]),
            f.verdict(head, family="anthropic", at=clock(2), **words),
            f.verdict(head, at=clock(3), findings=[finding | {"severity": "Low"}], removals=[f"{tests.SUITE}::{gone}"])],
            "writers": {"1": {"families": ["openai", "strasse"], "complete": True}}}

    def pull(head, **extra):
        return f.pull(head=head, reviews={"open_threads": 0, "reviews": [
            r | {"commit": r["commit"] or head} for r in reviews]}, **extra)

    failed = f.run_row(events=[["Core.test_one", "pass"], ["Core.test_two", "fail"]], exit=1)
    local = f.snapshot(pulls=[pull(f.one)], runs=f.timed([failed, f.run_row(parents=[f.base])]), **shared(f.one))
    ci = f.hosted(head)
    ci["steps"]["design"] = {"conclusion": "success"}
    hosted = f.snapshot(pulls=[pull(head, checks=[ci | {"run": 0, "head": f.base}, ci])], runs=[], **shared(head))
    name = "tools/test_a.py"
    windows = hosted | {"environments": {name: ["Windows"]}, "runs": f.timed([f.run_row(head, name, ["A.test_a"])])}
    fewer = f.branch(f.base, {tests.SUITE: tests.CORE.partition("    def test_two")[0].rstrip() + "\n"})
    removed = f.snapshot(pulls=[pull(fewer)], runs=f.timed([f.run_row(fewer, ids=tests.IDS[:1])]),
                         **shared(fewer, tests.IDS[1]))
    # The test that #2 adds failed on what #1 changes, and then passed in the present plan with #3 in between.
    added, heads, _, _ = f.together()
    own, other, third = heads[2], heads[1], heads[3]

    def run(*members, **extra):
        # Commits that Git has. It would be asked again for a missing one in each of thousands of copies.
        commit = f.base
        for one in members:
            tree = f.repo.merge(commit, one)[0]
            below, commit = commit, f.repo.join(tree, commit, one)
        return f.run_row(f.base, added, ["Added.test_added"], commit=commit, tree=tree, parents=[below, one], **extra)
    together = f.snapshot(
        pulls=[pull(own), f.pull(2, other), f.pull(3, third)], order=[2, 3, 1],
        runs=f.timed([f.run_row(own), run(other, own, events=[["Added.test_added", "fail"]], exit=1),
                      run(other, third, own)]), **shared(own))
    return {"local": local, "hosted": hosted, "windows": windows, "removed": removed, "together": together}


def linked(f):
    """Pull requests that share a test with others: {name: (whether #1 may merge, snapshot)}.
    Where it may not, only a record that belongs to #1 alone stops it."""
    added, heads, given, _ = f.together()
    ids = ["Added.test_added"]
    older = f.branch(f.base, {"app/README.md": "# App\n\n## Notes\n\nolder\n"})
    base = f.branch(older, {"app/README.md": "# App\n\n## Notes\n\nnow\n"})

    def merged(commit, *numbers, **extra):
        for number in numbers:
            tree = f.repo.merge(commit, heads[number])[0]
            below, commit = commit, f.repo.join(tree, commit, heads[number])
        return f.run_row(heads[1], added, ids, commit=commit, tree=tree, parents=[below, heads[number]], **extra)
    red = {"events": [[ids[0], "fail"]], "exit": 1}
    own, old = f.run_row(heads[1], added, ids), merged(older, 1, **red)
    # The first content fails, and #2 answers for it. The second one passes.
    first, second = merged(base, 1, 2, **red), merged(base, 1, 3)
    torn = first | {"exit": "x"}
    runs = {"two lists": (True, [own, first, second]),
            "a failure in an earlier plan": (False, [own, first, second, old]),
            "a failure in an earlier plan, beside a broken record": (False, [own, torn, second, old]),
            "a broken record of its own": (False, [own, torn, second, own | {"tree": "x"}])}
    return {name: (ready, f.snapshot(**given, base=base, order=[1, 2, 3], runs=f.timed(rows)))
            for name, (ready, rows) in runs.items()}


def relinked(given):
    """Each record of the input pointing at each list that is not its own, under its own number and under that of each
    record the list holds. No such reference is true."""
    for i, suite in enumerate(given["suites"]):
        for kind in ("local", "unread"):
            for j, run in enumerate(suite[kind]):
                for new, mix in enumerate(given["together"]):
                    for record in {run["record"], *(r["record"] for r in mix["runs"] or [mix])}:
                        if (record, new) != (run["record"], run["together"]):
                            yield (f"suites.{i}.{kind}.{j}: record {run['record']} -> {record}, "
                                   f"together {json.dumps(run['together'])} -> {new}",
                                   put(given, ("suites", i, kind, j), run | {"record": record, "together": new}))


def broken(snapshot):
    """Copies with one broken field, and copies in which the broken record stands next to the good one."""
    row = snapshot["pulls"][0]
    lists = {"runs": lambda rows: {"runs": rows}, "verdicts": lambda rows: {"verdicts": rows},
             "checks": lambda rows: beside(snapshot, row | {"checks": rows}),
             "reviews": lambda rows: beside(snapshot, row | {"reviews": row["reviews"] | {"reviews": rows}})}
    given = {"runs": snapshot["runs"], "verdicts": snapshot["verdicts"], "checks": row["checks"],
             "reviews": row["reviews"]["reviews"]}
    for kind, wrap in lists.items():
        rows = given[kind]
        for i, record in enumerate(rows):
            for what, copy in variants(record):
                yield f"{kind}[{i}].{what}", snapshot | wrap([*rows[:i], copy, *rows[i + 1:]])
                yield f"{kind}[{i}].{what}, beside the good one", snapshot | wrap([*rows, copy])
            for odd in ODD:
                yield f"{kind}[{i}] = {json.dumps(odd)}", snapshot | wrap([*rows[:i], odd, *rows[i + 1:]])
    kept = {"open_threads": row["reviews"]["open_threads"]}
    for what, copy in variants(kept):
        yield f"reviews.{what}", snapshot | beside(snapshot, row | {"reviews": {"reviews": given["reviews"]} | copy})
    for odd in ODD:
        yield f"reviews.reviews = {json.dumps(odd)}", snapshot | lists["reviews"](odd)
        for key in ("verdicts", "environments"):
            yield f"{key} = {json.dumps(odd)}", snapshot | {key: odd}
    for key in ("writers", "environments"):
        for what, copy in variants(snapshot.get(key, {})):
            yield f"{key}.{what}", snapshot | {key: copy}
    for key in ("draft", "state", "parent", "reviews", "checks"):
        for odd in (*ODD, "MERGED", "CLOSED"):
            if key in row and json.dumps(row[key]) == json.dumps(odd):
                continue  # Not a change.
            yield f"pull.{key} = {json.dumps(odd)}", snapshot | beside(snapshot, row | {key: odd})


def pairs():
    """The exact cases by which independent reviews showed that earlier versions decided wrongly."""
    def cases(f, base):
        row, good = base["pulls"][0], base["verdicts"][-1]
        yield "same name in another script", base | {"writers": {"1": {"families": ["straße"], "complete": True}},
                                                     "verdicts": [good | {"family": "STRASSE"}]}
        if row["checks"]:
            ci = row["checks"][-1]
            other = ci | {"steps": ci["steps"] | {"design": {"conclusion": "failure"}}}
            yield "one attempt, two reports", base | beside(base, row | {"checks": [ci, other]})
            yield "one attempt, the same report twice", base | beside(base, row | {"checks": [ci, deepcopy(ci)]})
        yield "approval without a name", base | beside(base, row | {"reviews": row["reviews"] | {"reviews": [
            {k: v for k, v in row["reviews"]["reviews"][-1].items() if k != "author"}]}})
        nameless = [r | {"author": ""} for r in row["reviews"]["reviews"]]
        yield "nobody approved", base | beside(base, row | {"reviews": row["reviews"] | {"reviews": nameless}})
        if base["runs"]:
            run, late = base["runs"][-1], "3000-01-01T00:00:00.00000{}+00:00".format
            failed = run | {"events": [[i, "fail"] for i in run["selected"]], "exit": 1}
            early = failed | {"at": "2026-01-01T00:00:00+00:00", "ended": "2026-01-01T00:00:00+00:00"}
            yield "a failure, then a pass that ends a microsecond before it starts", base | {"runs": [
                early, run | {"at": late(1), "ended": late(0)}]}
            yield "a pass a microsecond after a failure", base | {"runs": [
                failed | {"at": late(0), "ended": late(0)}, run | {"at": late(1), "ended": late(1)}]}
        plain = {k: v for k, v in good.items() if k not in ("at", "removals")}
        yield "removals left out once", base | {"verdicts": [plain, plain | {"removals": []}]}
        yield "the same decision twice", base | {"verdicts": [plain, dict(plain)]}
    return cases


def two(base, count):
    """Copies with two broken fields, in different kinds of record. A fixed seed keeps the choice the same."""
    kinds = {}
    for what, copy in broken(base):
        kinds.setdefault(re.match("pull.[a-z]+|[a-z]+", what)[0].removeprefix("pull."), []).append((what, copy))
    changed = lambda copy, old: {k: v for k, v in copy.items() if k not in old or v is not old[k]}
    draw = Random(0)
    for _ in range(count):
        (one, first), (other, second) = (draw.choice(kinds[k]) for k in draw.sample(sorted(kinds), 2))
        row = base["pulls"][0]
        merged = row | changed(first["pulls"][0], row) | changed(second["pulls"][0], row)
        yield f"{one} / {other}", base | changed(first, base) | changed(second, base) | beside(base, merged)


def sweep(opa, reference):
    with TemporaryDirectory() as folder:
        sys.path.insert(0, str(extract(reference, folder)))
        import check_registry
        check_registry.ROOT = ROOT  # The copy has no Git data of its own.
        import pr_check
        import test_pr_check
        f = test_pr_check.Synthetic()
        f.setUp()
        try:
            cases, no_answer, unread, links = [], Counter(), [], []
            given = situations(f, test_pr_check)
            repo = remember(f.repo)
            for name, base in given.items():
                for kind, what, snapshot in [
                        ("unchanged", "unchanged", base), *(("reviewed", *c) for c in pairs()(f, base)),
                        *(("one", *c) for c in broken(base)), *(("two", *c) for c in two(base, 4000))]:
                    try:
                        report = pr_check.inspect(repo, snapshot)
                    except Exception as error:  # No decision at all, so nothing can be merged on it.
                        no_answer[type(error).__name__] += 1
                        continue
                    try:
                        found = facts(pr_check, repo, snapshot, report)[1]
                    except Exception as error:  # The baseline did decide, so this is a defect here.
                        unread.append(f"{name}: {what}: {error!r}")
                        continue
                    cases.append({"kind": kind, "case": f"{name}: {what}", "input": found,
                                  "reference": report["pulls"][0]["ready"]})
            for name, (ready, snapshot) in linked(f).items():
                report = pr_check.inspect(repo, snapshot)
                links.append((name, ready, report["pulls"][0]["ready"], facts(pr_check, repo, snapshot, report)[1]))
        finally:
            f.doCleanups()
    inputs = [case.pop("input") for case in cases]
    rows, _ = evaluate(opa, inputs)
    for case, row in zip(cases, rows):
        case |= {"opa": row["allow"], "rules": sorted({d["rule"] for d in row["deny"]})}
    # The rules also have to refuse facts that did not come from facts.py in one piece.
    whole = [i for i, c in enumerate(cases) if c["kind"] == "unchanged"]
    torn = [(f"{cases[i]['case']} {what}", copy) for i in whole for what, copy in torn_facts(inputs[i])]
    known, _ = evaluate(opa, [found for *_, found in links])
    starts = [(cases[i]["case"], inputs[i]) for i in whole] + [(name, found) for name, *_, found in links]
    moved = [(f"{name}: {what}", copy) for name, found in starts for what, copy in relinked(found)]
    refused, _ = evaluate(opa, [copy for _, copy in torn + moved])
    allowed = [name for (name, _), row in zip(torn + moved, refused) if row["allow"]]
    # A start that is not what it says, or that has nothing to point at, would make the refusals worthless.
    wrong = [name for (name, ready, reference, found), row in zip(links, known)
             if not ready == reference == row["allow"] or not any(relinked(found))]
    return {"cases": cases, "no_answer": no_answer, "unread": unread, "given": len(whole), "torn": len(torn),
            "relinked": len(moved), "allowed": allowed, "wrong_starts": wrong}


def torn_facts(given):
    """Each fact missing or of another type. null is a real value where nobody stated a time, a name or a number of tests."""
    for path in places(given):
        # No rule reads the text of a finding, the state of a Low one or of one closed by a later pass, or the number
        # of another version's run.
        if not path or "findings" in path and path[-1] in ("text", "state") or (
                "hosted" in path and path[-1] in ("run", "attempt", "integers") and not at(given, path[:-1])["same_head"]):
            continue
        old, where = at(given, path), ".".join(map(str, path))
        kind = (lambda v: "number" if type(v) in (int, float) else type(v))
        if not isinstance(path[-1], int):
            yield where + " gone", put(given, path, GONE)
        for new in (None, "", 1, True, [], {}):
            if kind(new) == kind(old) or new is None and path[-1] in ("at", "ended", "author", "tests", "skipped"):
                continue
            yield f"{where} = {json.dumps(new)}", put(given, path, new)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--opa", type=Path, required=True, help="OPA binary kept outside the repository")
    parser.add_argument("--reference", required=True, help="Version of pr_check.py that is the baseline")
    args = parser.parse_args()
    found = sweep(args.opa.resolve(), args.reference)
    cases = found["cases"]
    loose = [c for c in cases if c["opa"] and not c["reference"]]
    strict = [c for c in cases if c["reference"] and not c["opa"]]
    unchanged = [c for c in cases if c["kind"] == "unchanged" and c["reference"] and c["opa"]]
    sys.stdout.reconfigure(encoding="utf8")
    attempted = len(cases) + sum(found["no_answer"].values()) + len(found["unread"])
    print(json.dumps({"attempted": attempted, "cases": len(cases), "kinds": Counter(c["kind"] for c in cases),
                      "stricter_kinds": Counter(c["kind"] for c in strict), "allowed_by_reference": sum(c["reference"] for c in cases),
                      "reference_gives_no_answer": found["no_answer"],
                      "facts_fail_where_reference_answers": found["unread"], "opa_allows_what_reference_stops": loose,
                      "opa_stops_what_reference_allows": len(strict),
                      "why": Counter(" ".join(c["rules"]) for c in strict), "strict": strict,
                      "torn_facts": found["torn"], "relinked_facts": found["relinked"],
                      "torn_or_relinked_allowed": found["allowed"], "wrong_starts": found["wrong_starts"]}, ensure_ascii=False, indent=1))
    # Stopping more on a broken record is reported, not an error. The unbroken ones have to pass on both sides.
    sys.exit(bool(loose or found["allowed"] or found["no_answer"] or found["unread"] or found["wrong_starts"]
                  or len(unchanged) != found["given"]))
