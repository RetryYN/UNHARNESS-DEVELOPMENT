"""Recompute roadmap gaps and route verified CI signals. Never issue a grant or a verdict."""
import argparse
import json
from pathlib import Path
import re
import subprocess

import merge_evidence as evidence
import next_work
import requirement_order as roadmap
from design_views import ROOT, load, read, require


def plan(board, free, phase=2, *, roadmap_path=None, design_dir=None):
    """Keep explicit board priorities and assignments separate from missing work."""
    document = (ROOT / "ROADMAP.md" if roadmap_path is None else Path(roadmap_path)).read_text(encoding="utf-8")
    data = load() if design_dir is None else load(design_dir=design_dir)
    if design_dir is None:
        goals = roadmap.report(document, data, order="build", phase=phase)
        features = {row["id"]: row for row in roadmap.report(document, data, order="build")}
    else:
        goals = roadmap.report(document, data, order="build", phase=phase, design_dir=design_dir)
        features = {row["id"]: row for row in roadmap.report(document, data, order="build", design_dir=design_dir)}
    clean, faults = next_work.isolate(board)
    result = next_work.select(clean, free) if design_dir is None else next_work.select(clean, free, design_dir=design_dir)
    if clean["tasks"] is None:
        return dict(result, remaining=None, unplanned=None, proposals=[], faults=faults)
    states = {}
    for task in clean["tasks"]:
        states.setdefault(task.get("feature"), []).append(task["state"])
    missing, pending = {}, []
    seen = set()

    def visit(key):
        if key in seen:
            return
        seen.add(key)
        row = features[key]
        for parent in row["depends_on"]:
            visit(parent)
        if key not in states:
            missing[key] = dict(feature=key, title=row["title"], depends_on=row["depends_on"],
                                cases=[case["id"] for case in row["cases"]])
        if any(state != "done" for state in states.get(key, [None])):
            pending.append(key)

    for goal in goals:
        visit(goal["id"])
    return dict(result, remaining=pending, unplanned=list(missing), proposals=list(missing.values()),
                faults=faults)


def _incident(row):
    results = row["conclusions"]
    if not results:
        return False
    job, run = results
    # Require two terminal signals from the same verified attempt. A skipped
    # required job can leave the overall workflow green.
    abnormal = evidence.ABNORMAL
    return job in abnormal and (run in abnormal or (job in ("skipped", "neutral") and run == "success"))


def ci_route(repository, number, base, head, read_api=evidence.github):
    """Failures open investigation, never a write operation. Bind work to the exact CI attempt."""
    require(re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-][A-Za-z0-9_.-]*", repository)
            and type(number) is int and number > 0, "invalid target")
    evidence.records.version(base, head, head)

    def get(path):
        return read_api(f"repos/{repository}/{path}")

    def current():
        pr = get(f"pulls/{number}")
        if (pr["state"] == "open" and type(pr["draft"]) is bool and pr["base"]["ref"] == "main"
                and pr["base"]["sha"] == base and pr["head"]["sha"] == head):
            return "draft" if pr["draft"] else "ready"
        return None

    version = dict(repository=repository, pr=number, base=base, head=head)
    try:
        state = current()
        if not state:
            return dict(version, action="refresh", jobs={})
        try:
            jobs = evidence.observe_actions(get, number, base, head, repository)
        except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
            if current() != state:
                return dict(version, action="refresh", jobs={})
            raise
        if current() != state:
            return dict(version, action="refresh", jobs={})
    except (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError):
        return dict(version, action="unavailable", jobs={})
    failed = {name: row["id"] for name, row in jobs.items() if _incident(row)}
    runs = {name: row["incident"] for name, row in jobs.items() if row.get("incident")}
    if failed or runs:
        return dict(version, action="investigate", jobs=failed, runs=runs)
    if state == "draft":
        return dict(version, action="draft", jobs={})
    if all(row["outcome"] == "success" for row in jobs.values()):
        return dict(version, action="check_independent_review",
                    jobs={name: row["id"] for name, row in jobs.items()})
    return dict(version, action="check_ci", jobs={})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", type=Path, help="trusted host development file, read only")
    parser.add_argument("--phase", type=int, choices=roadmap.PHASES, default=2)
    parser.add_argument("--pr", nargs=4, action="append", metavar=("REPO", "NUMBER", "BASE", "HEAD"))
    args = parser.parse_args()
    try:
        host = read(args.host)
        preview = plan(host["board"], host["free"], args.phase)
        signals = [ci_route(repo, int(n), base, head) for repo, n, base, head in args.pr or []]
    except (OSError, KeyError, TypeError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(dict(mode="preview", plan=preview, ci=signals), ensure_ascii=False))


if __name__ == "__main__":
    main()
