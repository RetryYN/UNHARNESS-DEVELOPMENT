"""Verify UNHARNESS design references and compatibility tables, without running product tests."""
import argparse
import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import design_views as views

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "docs/vmodel"
TRACE = BASE / "traceability.yaml"
MIRRORS = ("REQUIREMENTS.md", "ACCEPTANCE.md")
REVISION = "fd85e5acb9083ab37733c3e1c0be5578997b91bf"
LAYERS = {0: 14, 1: 14, 2: 10, 3: 12, 4: 9, 9: 4, 10: 2, 11: 3, 12: 3, 14: 1}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def rows(text):
    for line in text.splitlines():
        if line.startswith("| ") and line.endswith("|"):
            yield [cell.strip() for cell in line.strip("|").split("|")]


def ids(text, prefix):
    return re.findall(r"(?<![A-Z])" + prefix + r"-\d+", text)


def collect(text, prefix, count=0, width=3, columns=None):
    result = {}
    for row in rows(text):
        if re.fullmatch(prefix + r"-\d+", row[0]) and (columns is None or len(row) == columns):
            require(row[0] not in result, f"duplicate {row[0]}")
            result[row[0]] = row
    expected = {f"{prefix}-{n:0{width}}" for n in range(1, count + 1)}
    require(result and result.keys() >= expected, f"{prefix} missing: {sorted(expected - result.keys())}")
    return result


def load_docs():
    docs = {}
    pairs = {}
    for path in sorted(BASE.glob("L*.md")):
        body = path.read_text(encoding="utf-8")
        front = body.split("---\n", 2)[1]
        layer = int(path.name.split("-")[0][1:])
        targets = re.findall(r"^pair_artifact:(.*)$", front, re.M)
        require(len(targets) == 1, f"{path.name} missing or repeated pair_artifact")
        pair = re.fullmatch(r"docs/vmodel/(L(\d+)-[\w-]+\.md)", targets[0].strip())
        require(pair and int(pair[2]) == LAYERS[layer] and (BASE / pair[1]).is_file(),
                f"{path.name} invalid pair_artifact")
        pairs[path.name] = pair[1]
        require(f"template_revision: {REVISION}\n" in front, f"{path.name} template revision")
        require(f"layer: L{layer}\n" in front, f"{path.name} layer mismatch")
        docs[path.name] = body
    # Validate the linked endpoints, not a prescribed number of document slots.
    for path, target in pairs.items():
        require(target in docs, f"{path} unknown pair {target}")
    # Both the block list in L9 and the inline list in L14 have multiple sources.
    for name in ("L9-system-test-design.md", views.OPERATE):
        front = docs[name].split("---\n", 2)[1]
        lists = re.findall(r"^paired_artifacts:([^\n]*(?:\n  - [^\n]+)*)", front, re.M)
        require(len(lists) == 1, f"{name} missing or repeated paired_artifacts")
        raw = lists[0].strip()
        paths = (raw[1:-1].split(",") if raw.startswith("[") and raw.endswith("]")
                 else [line.strip().removeprefix("- ") for line in raw.splitlines()])
        expected = [f"docs/vmodel/{src}" for src, dst in pairs.items() if dst == name]
        require(sorted(p.strip() for p in paths) == sorted(expected), f"{name} paired_artifacts mismatch")
    docs["research.md"] = (BASE / "research.md").read_text(encoding="utf-8")
    for name in MIRRORS:
        docs[name] = (ROOT / name).read_text(encoding="utf-8")
    return docs


def check_decision(fields):
    """Check record shape only. Existence of an approval is verified at use time."""
    decision = fields["記録 ID"]
    state = fields["状態"]
    approval = fields["承認"]
    if state == "proposed":
        require(not approval, f"{decision} proposed decision has approval")
        return
    require(state in {"approved", "superseded"}, f"{decision} unknown status")
    match = re.fullmatch(
        r"承認者[:：]\s*([^\s/<>]+)\s*/\s*承認日[:：]\s*(\d{4}-\d{2}-\d{2})\s*/\s*"
        r"承認対象 revision[:：]\s*([0-9a-f]{40}(?:[0-9a-f]{24})?)\s*/\s*承認根拠[:：]\s*(https://[^\s<>]+)",
        approval)
    require(match, f"{decision} incomplete approval record")
    person, day, revision, link = match.groups()
    require(person.casefold() not in {"-", "未定", "仮文字", "tbd", "unknown"} and revision.strip("0"),
            f"{decision} placeholder approval")
    try:
        date.fromisoformat(day)
    except ValueError as exc:
        raise ValueError(f"{decision} invalid approval date") from exc
    url = urlsplit(link)
    require(url.hostname and not url.username and url.path.strip("/"), f"{decision} invalid evidence URL")


def findings(features, text):
    evidence = collect(text, "FND")
    links = {key: {} for key in features}
    for number, row in evidence.items():
        require(len(row) == 6 and all(row) and "](" in row[1], f"{number} missing source or decision")
        require(row[3] in {"採用", "不採用", "保留"}, f"{number} missing disposition")
        targets = ids(row[5], "F")
        require(targets and set(targets) <= features, f"{number} unknown requirement")
        for target in targets:
            links[target][number] = row[3]
    for key, link in links.items():
        require(link, f"{key} no research record")
    return links


def connections(l2, l3, features, cases):
    screens = collect(l2, "SC", columns=5)
    boundaries = collect(l3, "SC", columns=5)
    interfaces = collect(l3, "IF", columns=5)
    require(screens.keys() == boundaries.keys(), "L2/L3 screen mismatch")
    transitions = [r for r in rows(l2) if r[0].isdigit() and len(r) == 4]
    require(transitions, "missing screen transitions")
    for step, origin, action, target in transitions:
        require(origin in screens and target in screens and action, f"transition {step} endpoint")

    for name, screen in screens.items():
        scope = set(ids(screen[3], "F"))
        via = set(ids(boundaries[name][2], "IF"))
        tests = set(ids(boundaries[name][4], "AT"))
        require(scope and scope <= features, f"{name} screen feature")
        require(via and via <= interfaces.keys(), f"{name} interface")
        require(tests and tests <= cases.keys(), f"{name} acceptance link")
        require(all(scope.intersection(ids(cases[k][-1], "F")) for k in tests), f"{name} wrong test")
    covered = set()
    for name, link in interfaces.items():
        targets = set(ids(link[-1], "F"))
        require(targets and targets <= features, f"{name} unknown feature")
        covered.update(targets)
    require(covered == features, f"missing interface for {features - covered}")
    return screens, interfaces


def matrix(docs=None):
    if docs is None:
        docs = load_docs()
    l1 = docs["L1-requirements.md"]
    l3 = docs["L3-functional-requirements.md"]
    l4 = docs["L4-function.md"]
    l11 = docs["L11-trace-uat.md"]
    l12 = docs["L12-acceptance-test-design.md"]

    requirements = collect(docs["REQUIREMENTS.md"], "UH", 30, 2)
    original = collect(docs["ACCEPTANCE.md"], "AT", 39, 2)
    cases = collect(l12, "AT", 39, 2, columns=6)
    observations = collect(l12, "AT", 39, 2, columns=3)
    require(original.keys() == cases.keys() == observations.keys(), "L12 observation coverage")
    for at, observation in observations.items():
        require(all(observation[1:]), f"{at} observation or next check missing")
    system = collect(docs["L9-system-test-design.md"], "ST", 12)
    collect(docs["L10-ux-validation.md"], "UX", 9, 2)
    collect(docs["L14-operational-test-design.md"], "OT", 18)
    crud = collect(l4, "F", 30, columns=5)
    collect(l4, "API", 12)
    tables = collect(l4, "T", 14)
    for key, row in crud.items():
        for cell in row[1:]:
            require(cell == "—" or all(t.strip() in tables for t in cell.split("、")),
                    f"{key} invalid CRUD table {cell}")
    features = collect(l3, "F", 30, columns=7).keys()
    require(crud.keys() == features, "CRUD coverage")
    research = findings(features, docs["research.md"])
    screens, interfaces = connections(docs["L2-screen-list.md"], l3, features, cases)
    require(not any(len(r) == 5 and r[0] in screens for r in rows(l4)), "screen copy in L4")
    for st, entry in system.items():
        linked_tests = ids(entry[-1], "AT")
        require(set(linked_tests) <= cases.keys(), f"{st} unknown test")
        # The same acceptance case can appear in several system tests. A second
        # valid reference must not hide a missing owner on this specific row.
        linked_features = set(ids(entry[-1], "F"))
        for at in linked_tests:
            for owner in ids(cases[at][-1], "F"):
                require(owner in linked_features, f"{owner} missing system link {st} / {at}")
    require(set(requirements) == {ids(r[-2], "UH")[0] for r in rows(l3)
                                  if len(r) == 7 and r[0] in features}, "UH coverage")
    checked = set()
    result = {}
    for prefix, count, group in [("F", 30, "functional"), ("NF", 8, "quality")]:
        functional = prefix == "F"
        parent_type = "R" if functional else "NR"
        parents = collect(l1, "R", 12) if functional else {}
        specs = collect(l3, prefix, count, columns=7 if functional else 6)
        design = collect(l4, prefix, count, columns=6 if functional else 5)
        require(specs.keys() == design.keys(), f"{prefix} L3/L4 coverage")
        for st, entry in system.items():
            require(set(ids(entry[-1], prefix)) <= specs.keys(), f"{st} unknown {prefix}")

        if functional:
            for r, entry in parents.items():
                links = {k for k, line in specs.items() if r in ids(line[-2], "R")}
                require(links and links == set(ids(entry[-1], "F")), f"{r} L1 scope")
        result[group] = []
        for key in sorted(specs):
            row = specs[key]
            parent, = ids(row[-2], parent_type)
            require(all(row), f"{key} missing condition")
            if functional:
                require(key in ids(parents[parent][-1], prefix), f"{key} L1 link")
            record = {"need": parent, "requirement": key}
            if functional:
                uh, = ids(row[-2], "UH")
                record["source"] = uh
                record["findings"] = research[key]
                record["screens"] = [n for n, r in screens.items() if key in ids(r[3], "F")]
                record["interfaces"] = [n for n, r in interfaces.items() if key in ids(r[-1], "F")]
                require(requirements[uh][2] == row[2].replace("](../../", "]("),
                        f"{key} text differs from {uh}")
                require(uh in design[key][-2], f"{key} UH link")
            ats = ids(row[-1], "AT")
            require(ats and len(set(ats)) == len(ats) and set(ats) <= cases.keys(), f"{key} AT")
            require(parent in design[key][-2], f"{key} upstream link")
            require(ats == ids(design[key][-1], "AT"), f"{key} L4 link")
            traces = [r for r in rows(l11) if key in ids(r[0].partition(" ")[0], prefix)]
            require(len(traces) == 1 and ids(traces[0][-1], "AT") == ats, f"{key} L11 link")
            if functional:
                require(ids(traces[0][0].partition(" ")[0], "UH") == [uh] and ats == ids(requirements[uh][-1], "AT"),
                        f"{key} UH / AT mismatch")
                for at in ats:
                    require(at not in checked, f"multiple owners of {at}")
                    require(cases[at][3:5] == original[at][2:4], f"{at} action or outcome changed")
                    require(ids(original[at][1], "UH") == [uh] and cases[at][-1] == f"{uh}・{key}",
                            f"{at} L12 link")
                    checked.add(at)
            st = [k for k, r in system.items() if key in ids(r[-1], prefix)]
            covered = {a for s in st for a in ids(system[s][-1], "AT")}
            require(set(ats) <= covered, f"{key} missing system link {set(ats) - covered}")
            record["design"] = [p for p, text in docs.items()
                                if p.startswith("L4-") and key in ids(text, prefix)]
            if functional:
                for name in ("L4-external-if.md", "L4-ui-standard.md", "L4-security.md"):
                    related = record["interfaces"] if name == "L4-external-if.md" else record["screens"]
                    if any(item in docs[name] for item in related) and name not in record["design"]:
                        record["design"].append(name)
                record["design"].sort()
            record["system"] = st
            record["acceptance"] = ats
            result[group].append(record)
    require(checked == cases.keys(), "orphan AT")
    decisions = re.split(r"^#### 9-\d+ ", l3, flags=re.M)[1:]
    topics = set()
    references = set()
    cited = {key for path, text in docs.items() if path.startswith("L4-")
             for key in re.findall(r"\[(DEC-\d+)(?=[ \]])", text)}
    for part in decisions:
        fields = views.unique((r[0], r[1]) for r in rows(part.split("\n## ", 1)[0]) if len(r) == 2)
        decision = fields["記録 ID"]
        require(ids(part.splitlines()[0], "DEC") == [decision], f"{decision} heading mismatch")
        require(decision not in references, f"duplicate {decision}")
        references.add(decision)
        topics.add(fields["論点"])
        adr = f"../adr/{decision}.md"
        require(fields.get("ADR 参照") == f"[{decision}]({adr})" and (BASE / adr).is_file(),
                f"{decision} invalid ADR reference")
        require(decision in cited, f"{decision} missing L4 reference")
        check_decision(fields)
    require(not cited - references, f"missing L3 decisions: {sorted(cited - references)}")
    require({"data-store", "tenant-isolation", "authn"} <= topics, "missing mandatory decision")
    return result


def render(result):
    lines = ["# Generated by tools/check_vmodel_docs.py --write. Design links only.",
             "schema: unharness/vmodel-links/v2",
             f"template_revision: {REVISION}"]
    for name, records in result.items():
        lines.append(f"{name}:")
        lines.extend("  - " + json.dumps(row, ensure_ascii=False) for row in records)
    return "\n".join(lines) + "\n"


def checked_design(data=None):
    if data is None:
        data = views.load()
    docs = load_docs()
    original = docs.copy()
    views.project(data, docs)
    result = matrix(docs)
    outputs = {ROOT / name: docs[name] for name in MIRRORS}
    for key, group in (("changes", "functional"), ("quality", "quality")):
        require({v["id"] for v in data[key]} == {v["requirement"] for v in result[group]},
                f"{key} source differs from projected inventory")
    require({c["id"] for f in data["changes"] for c in f["cases"]} ==
            {at for r in result["functional"] for at in r["acceptance"]}, "acceptance inventory mismatch")
    ops = views.operational_links(data, docs[views.OPERATE])
    outputs.update({BASE / name: body for name, body in docs.items()
                    if name not in MIRRORS and body != original[name]})
    outputs[views.COMPATIBILITY] = views.compatibility(data)
    outputs[TRACE] = render(result)
    outputs[views.INDEX] = views.index(data, result, ops)
    # Reuse the same L1 snapshot that matrix() checked before projecting a removal.
    purposes = collect(docs["L1-requirements.md"], "R", 12)
    return data, outputs, {**result, "purposes": purposes}, ops


def build():
    data, outputs, _, _ = checked_design()
    return data, outputs


def stale_files(outputs):
    return [path for path, body in outputs.items()
            if not path.exists() or path.read_text(encoding="utf-8") != body]


def removal_preview(data, trace, ops, targets, *, plan=None):
    """Compare a batch of omissions against the current, unmodified design.
    Shared tests are investigation leads, not proof of runtime dependencies.
    """
    parents = trace["purposes"]
    features = {r["requirement"]: r for r in trace["functional"]}
    selected = set(targets)
    unknown = selected - features.keys() - parents.keys()
    require(selected and not unknown, f"expected current R or F IDs, unknown: {sorted(unknown)}")
    removed = {f for f, row in features.items() if f in selected or row["need"] in selected}
    retained = features.keys() - removed
    cases = {at for f in removed for at in features[f]["acceptance"]}
    quality = {q["requirement"]: set(q["acceptance"]) for q in trace["quality"]}
    purposes = {}
    for need, entry in parents.items():
        require(len(entry) == 5 and entry[3], f"{need} missing scope")
        owned = set(ids(entry[4], "F"))
        if owned & removed:
            purposes[need] = {"scope": entry[3], "goal": entry[2],
                              "remaining_features": sorted(owned - removed)}

    def boundaries(row):
        tests = set(row["acceptance"])
        return set(row["system"]) | set(row["interfaces"]) | {
            q for q, checks in quality.items() if tests & checks}

    names = {f["id"]: f["title"] for f in data["changes"]}
    # A selected project supplies joint test candidates, never new prerequisites.
    selected_scope = set(plan["features"]) if plan else set()
    require(selected_scope <= features.keys(), "unknown feature in project")
    edges = {f: boundaries(row) for f, row in features.items()}
    impact = {}
    for f in sorted(removed):
        row = features[f]
        shared = {other: sorted(edges[f] & edges[other]) for other in sorted(retained)
                  if edges[f] & edges[other]}
        if f in selected_scope:
            for other in sorted(selected_scope & retained):
                shared.setdefault(other, []).append("project")
        impact[f] = {"title": names[f], "need": row["need"], "acceptance": row["acceptance"],
                     "boundaries": sorted(edges[f]), "check_with_retained": shared}
    peers = {other for row in impact.values() for other in row["check_with_retained"]}
    # Follow reverse dependency edges without removing additional features from the preview.
    affected = set(removed)
    successors = {}
    for f in data["changes"]:
        for parent in f["depends_on"]:
            successors.setdefault(parent, set()).add(f["id"])
    pending = list(removed)
    while pending:
        new = successors.get(pending.pop(), set()) - affected
        affected.update(new)
        pending.extend(new)
    blocked = affected - removed
    lost = sorted(n for n, v in purposes.items() if not v["remaining_features"])
    untested = sorted(q for q, t in quality.items() if t <= cases)
    if lost or untested:
        advice = "一括除外は保留。目的の見直し、または失う機能・品質試験の移管先を決める"
        if blocked:
            advice += "。依存先を失う機能の代替手段も確認する"
    elif blocked:
        advice = "依存先を失う機能があります。依存の解消か代替先を確認する"
    elif peers:
        advice = "共有部分を切り分け、残す機能への影響と代替手段を比較する"
    else:
        advice = "除外案を比較する。利用先・実行時の依存と受入条件を別途確認する"
    result = {
        "mode": "design-preview-only",
        "advice": advice,
        "purposes": purposes,
        "lost_purposes": lost,
        "affected_quality": {q: sorted(t & cases) for q, t in quality.items() if t & cases},
        "quality_without_tests": untested,
        "operations_and_value": sorted({item for at in cases for group in ops[at] for item in group}),
        "blocked_dependents": sorted(blocked),
        "retained_needs_to_check": sorted({features[f]["need"] for f in peers | blocked}),
        "impact": impact,
    }
    if plan:
        result["project"] = {
            "name": plan["project"],
            "omitted": sorted(selected_scope & removed),
            "check_together": {
                key: features[key]["acceptance"] for key in sorted(selected_scope & retained)
            } if selected_scope & removed else {},
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true", help="refresh generated tables and indexes")
    mode.add_argument("--feature", action="append", metavar="F",
                      help="check a feature and its declared prerequisites without generating shared views")
    mode.add_argument("--packet", metavar="AT", help="emit observer action and opaque trial ID only")
    mode.add_argument("--without", nargs="+", metavar="R-or-F",
                      help="preview combined removal impact on the current design, without editing it")
    parser.add_argument("--plan", type=Path, metavar="PROJECT.json",
                        help="include co-selected features from this project in --without")
    args = parser.parse_args()
    if args.plan and not args.without:
        parser.error("--plan requires --without")
    try:
        if args.feature:
            features = views.load_scoped(args.feature)
            print("OK: " + ", ".join(f["id"] for f in features) + " (scoped definitions only)")
            return
        if args.packet:
            print(json.dumps(views.scoped_packet(args.packet), ensure_ascii=False))
            return
        data, outputs, trace, ops = checked_design()
        stale = stale_files(outputs)
        if args.write:
            for path in stale:
                path.write_text(outputs[path], encoding="utf-8", newline="\n")
        else:
            require(not stale, "run --write to refresh " + ", ".join(str(p.relative_to(ROOT)) for p in stale))
        if args.without:
            plan = None
            if args.plan:
                from process_plan import compile_plan
                plan = compile_plan(views.read(args.plan))
                require(plan["features"], "project has no features")
            preview = removal_preview(data, trace, ops, args.without, plan=plan)
            print(json.dumps(preview, ensure_ascii=False, indent=2))
            return
    except (ValueError, KeyError, IndexError, OSError, TypeError) as exc:
        raise SystemExit(f"FAIL: {exc}") from exc
    print("OK: design, implementation checks, independent observations, operations. Documentation only.")


if __name__ == "__main__":
    main()
