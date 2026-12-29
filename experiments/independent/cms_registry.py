"""Compare the checkout, named cases and totals of a synthetic CMS test run."""
from collections import Counter, defaultdict
import re

from check_registry import Batch, compare

CHECKOUT = "c" * 40
SELF = "scripts/run_cms_tests.test.mjs"
GROUPS = ("pipeline", "plugin", "installed")


def group_for(path):
    if path == SELF:
        return "runner"
    if path.startswith("pipeline/"):
        return "pipeline"
    if path in ("packages/example-addon/test/probe_panel.test.ts", "packages/example-addon/test/type_names.test.ts"):
        return "installed"
    return "plugin"


def log_rows(raw):
    rows, counts = defaultdict(list), defaultdict(dict)
    headers = {"##[group]Run npm test -- "+g: g for g in GROUPS}
    headers["##[group]Run node --test "+SELF] = "runner"
    lines = [line.partition(" ")[2] for line in raw.splitlines()]
    checkout = [lines[i+1] for i, line in enumerate(lines[:-1]) if line.endswith("git log -1 --format=%H")]
    if checkout != [CHECKOUT] or lines.count("node: v24.15.0") != 1:
        raise ValueError("wrong checkout or Node version")
    directories = [m[1] for line in lines if (m := re.fullmatch("Working directory is '(.+)'", line))]
    if len(directories) != 1:
        raise ValueError("unknown CI working directory")
    group, parents = None, []
    for line in lines:
        if line.startswith("##[group]Run "):
            group, parents = headers.get(line), []
        if not group:
            continue
        if m := re.fullmatch(r"( *)▶ (.+)", line):
            parents = parents[:len(m[1])//2]+[m[2]]
        elif m := re.fullmatch(r"( *)([✔﹣✖]) (.*) \([\d.]+ms\)(?: # .*)?", line):
            key = (*parents[:len(m[1])//2], m[3].replace(directories[0]+"/pipeline/demo/", "<root>/pipeline/demo/"))
            rows[group].append((key, {"✔": "pass", "﹣": "skip", "✖": "fail"}[m[2]]))
        elif m := re.fullmatch(r"ℹ (tests|pass|fail|skipped|todo|cancelled|suites) (\d+)", line):
            if m[1] in counts[group]:
                raise ValueError("duplicate summary")
            counts[group][m[1]] = int(m[2])
    return rows, counts


def compare_group(group, declared, selected, observed, summary):
    batch = Batch("d" * 40, "101/1/202", "cms", "24.15.0", group)
    expected = [tuple(item["names"]) for item in declared]
    suites = {tuple(item["names"]) for item in declared if item["suite"]}
    actual = Counter(key for key, _ in observed)
    counts = Counter(state for key, state in observed if key not in suites)
    if summary != {"tests": counts.total(), "pass": counts["pass"], "skipped": counts["skip"],
                   "fail": counts["fail"], "cancelled": 0, "todo": 0, "suites": len(suites)}:
        raise ValueError("job totals do not reconcile")
    events = [(batch, key, state) for key, state in observed]
    planned = [tuple(item["names"]) for path in selected for item in declared if item["path"] == path]
    status = compare(batch, expected, planned, events)
    distinct = {key: state for key, state in observed if actual[key] == 1}
    passed = sum(distinct.get(key) == "pass" for key, n in Counter(expected).items() if n == 1 and key not in suites)
    return dict(files=len(selected), tests=counts.total(), suites=len(suites), log_pass=counts["pass"],
                named_pass=passed, skipped=counts["skip"], missing=(Counter(expected)-actual).total(),
                unexpected=(actual-Counter(expected)).total(), status=status)
