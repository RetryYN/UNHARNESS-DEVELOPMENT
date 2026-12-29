"""Optional PR replay. Inspect Git data without running code from the target revision."""
import argparse
from collections import Counter
from dataclasses import asdict
import json
from pathlib import Path, PurePosixPath
from subprocess import CalledProcessError
import sys

if __package__:
    from .check_registry import Batch, compare, declarations, git
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from check_registry import Batch, compare, declarations, git
    sys.path.pop(0)


# Placeholders for the offline tests. No real revision or selector matches them, so a replay is
# refused until its own reviewed values are put here.
GUI_REV, RUNTIME_REV = "1" * 40, "2" * 40
FIXTURES = {GUI_REV: ("gui_regression",), RUNTIME_REV: ("python_runtime",)}
LOCAL_BLOB, RECORDED_BLOB, REGRESSION_BLOB, ALL_GROUPS_BLOB, SNAPSHOT_BLOB = (c * 40 for c in "abcde")
# Git blob of fixtures/design_workflow.yml, a synthetic workflow. With any other workflow, including this
# repository's own, no hosted result is accepted and no old paths are projected onto it.
DESIGN_BLOB = "7a427056b88e2f213a3f4808362cfc3810757f2a"
DESIGN = ("design", "tools", "unharness")
LOCAL = ("design", "cli", "python_runtime", "gui_regression")
REGRESSIONS = {"python_runtime": ("unharness", "test_*.py"),
               "gui_regression": ("experiments/independent/", "test_gui_*.py")}


def triggered(paths, *, regression=False):
    """Planned check groups only. The opt-in local route runs independently of PR paths."""
    if regression:
        return LOCAL
    for path in paths:
        if (path.startswith(("docs/", "tools/", "unharness/", "experiments/pyramid/"))
                or ("/" not in path and path.endswith(".md"))
                or path == ".github/workflows/design.yml"):
            return DESIGN
    return ()


def assess(batch, required, scheduled, events, code=0):
    """Compare independently frozen IDs with selections and actual (Batch, ID, state) events."""
    required, scheduled, events = list(required), list(scheduled), list(events)
    status = compare(batch, required, scheduled, events, code)
    observed = [(key, state) for run, key, state in events if run == batch]
    wanted, plan = Counter(required), Counter(scheduled)
    seen = Counter(key for key, _ in observed)
    differences = dict(
        missing_selection=list((wanted - plan).elements()),
        unexpected_selection=list((plan - wanted).elements()),
        missing_events=list((wanted - seen).elements()),
        unexpected_events=list((seen - wanted).elements()),
        wrong_run=[key for run, key, _ in events if run != batch],
        failed=[key for key, state in observed if state == "fail"],
        unverified=[key for key, state in observed if state not in ("pass", "fail")],
    )
    reasons = [name for name, ids in differences.items() if ids]
    if status == "no_source":
        reasons.append(status)
    if code:
        reasons.append("nonzero_exit")
    return dict(batch=asdict(batch), status=status, required=required, scheduled=scheduled,
                observed=observed, reasons=reasons, **differences)


def git_test_ids(base, revision):
    """Freeze tracked test declarations before looking at the report. Never import PR code."""
    groups = {name: set() for name in REGRESSIONS}
    cache = {}
    try:
        for tree in dict.fromkeys((base, revision)):
            paths = git("ls-tree", "-rz", tree, "--", "unharness", "experiments/independent")
            for record in paths.decode("utf-8").split("\0")[:-1]:
                meta, path = record.split("\t", 1)
                mode, kind, oid = meta.split()
                path = PurePosixPath(path)
                for name, (directory, pattern) in REGRESSIONS.items():
                    if path.parent != PurePosixPath(directory) or not path.match(pattern):
                        continue
                    if name not in groups:
                        continue
                    try:
                        if kind != "blob" or mode not in ("100644", "100755"):
                            raise ValueError("not a regular file")
                        if oid not in cache:
                            text = git("cat-file", "blob", oid).decode("utf-8-sig")
                            cache[oid] = declarations(path, text)
                        groups[name].update(f"{path.stem}.{case}" for case in cache[oid])
                    except (ValueError, SyntaxError, OSError, CalledProcessError):
                        # A partial set is unsafe. Other groups can still be evaluated.
                        del groups[name]
    except (ValueError, OSError, CalledProcessError):
        return {}
    # Keep the baseline when a PR removes a test, and include newly declared tests.
    return {name: sorted(ids) for name, ids in groups.items() if ids}


def _same_ids(expected, reported):
    return (isinstance(expected, (list, tuple)) and bool(expected) and isinstance(reported, list)
            and all(isinstance(key, str) and key.strip() for key in (*expected, *reported))
            and len(set(expected)) == len(expected) and Counter(expected) == Counter(reported))


def _confirmed(name, row, expected):
    def exact(key, count):
        return type(row.get(key)) is int and row[key] == count

    if not exact("exit_code", 0) or ("skipped" in row and not exact("skipped", 0)):
        return False
    if row.get("failures") or row.get("omissions"):
        return False
    if "tests" in row and (type(row["tests"]) is not int or row["tests"] < 1):
        return False
    if name == "design":
        return True
    if name == "cli":
        return exact("requests", 3) and exact("launches", 1)
    return ((row.get("directory"), row.get("pattern")) == REGRESSIONS[name]
            and exact("skipped", 0) and _same_ids(expected.get(name), row.get("test_ids"))
            and exact("tests", len(row["test_ids"])))


def local_events(report, revision, expected=None):
    """Count a group only with a clean matching checkout and evidence for that check."""
    checks = report["checks"]
    checkout = checks["checkout"]
    if (checkout.get("state") != "passed" or checkout.get("worktree_changes") is not False
            or checkout.get("head") != revision):
        raise ValueError("local report is not for this clean checkout")
    end = checks.get("checkout_end")
    if checkout.get("snapshot") != revision or not isinstance(end, dict) or end.get("state") != "passed":
        raise ValueError("unbound local report")
    observed = {}
    for name in LOCAL:
        if name not in checks:
            continue
        row = checks[name]
        state = row.get("state") if isinstance(row, dict) else None
        if state == "passed" and not _confirmed(name, row, expected or {}):
            state = "unverified"
        observed[name] = {"passed": "pass", "failed": "fail"}.get(state, "unknown")
    return observed


def inspect_revision(ref, required=None, report=None):
    """Use first-parent changed paths. Required IDs come from the observer, not the PR."""
    rev = git("rev-parse", "--verify", "--end-of-options", ref+"^{commit}").decode().strip()
    parent = git("rev-parse", rev+"^1").decode().strip()
    launchers = [sha + ":" + path for sha in (parent, rev)
                 for path in (".github/workflows/design.yml", "experiments/local.py")]
    blobs = git("rev-parse", *launchers).decode().splitlines()
    if (len(blobs) != 4 or blobs[::2] != [DESIGN_BLOB] * 2
            or not set(blobs[1::2]) <= {LOCAL_BLOB, RECORDED_BLOB, REGRESSION_BLOB, ALL_GROUPS_BLOB, SNAPSHOT_BLOB}):
        raise ValueError("workflow or local selector outside the fixture")
    paths = git("diff", "--no-renames", "--name-only", "-z", parent, rev).decode().split("\0")[:-1]
    required = list(FIXTURES.get(rev, ()) if required is None else required)
    if not required or any(name not in DESIGN + LOCAL for name in required) or len(set(required)) != len(required):
        raise ValueError("supply distinct check groups fixed before the replay")
    design = triggered(paths)
    local = triggered(paths, regression=True)
    observed = local_events(report, rev, git_test_ids(parent, rev)) if report is not None else {}
    return dict(revision=rev, base=parent, paths=paths, required=required,
                design=dict(planned=design, observed=None,
                            missing={name: ("path_not_triggered" if not design else
                                            "not_in_workflow" if name not in design else "no_record")
                                     for name in required}),
                regression=dict(planned=local, observed=observed if report is not None else None,
                                missing={name: "not_in_regression" if name not in local else
                                         observed.get(name, "no_record")
                                         for name in required if observed.get(name) != "pass"}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--require", action="append", help="Check group in this trial's independent list")
    parser.add_argument("--local-report", type=Path, help="JSON from a clean same-SHA --regression run")
    args = parser.parse_args()
    report = json.loads(args.local_report.read_text("utf-8-sig")) if args.local_report else None
    try:
        print(json.dumps(inspect_revision(args.ref, args.require, report), indent=2))
    except ValueError as error:
        parser.error(str(error))
