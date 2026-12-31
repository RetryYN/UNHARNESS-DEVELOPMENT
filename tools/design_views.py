"""Read one change definition and project it into the existing UNHARNESS review tables."""
import json
import re
import uuid
from collections import deque
from graphlib import TopologicalSorter
from pathlib import Path

from design_relations import check_references, project_relations, validate_finding
from design_tables import project_tables

ROOT = Path(__file__).resolve().parents[1]
DESIGN = ROOT / "docs/design"
FEATURES = DESIGN / "features"
QUALITY = DESIGN / "quality.json"
COMPATIBILITY = DESIGN / "changes.json"
TEMPLATE = DESIGN / "change.template.json"
ACCEPTANCE_STAGES = DESIGN / "acceptance-stages.json"
INDEX = DESIGN / "index.md"
FEATURE = "L3-functional-requirements.md"
BOUNDARY = "L4-function.md"
ACCEPT = "L12-acceptance-test-design.md"
OPERATE = "L14-operational-test-design.md"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, f"duplicate key {key}")
        out[key] = value
    return out


def read(path):
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def record(row, keys, structured=(), optional=()):
    require(isinstance(row, dict) and row.keys() - set(optional) == set(keys),
            f"expected fields {list(keys)}")
    for k, v in row.items():
        if k not in structured:
            require(isinstance(v, str) and v.strip() and v.splitlines() == [v] and "|" not in v,
                    f"{row.get('id')} invalid {k}")


def references(items, prefix, *, required=False):
    require(isinstance(items, list) and (items or not required), f"invalid {prefix} list")
    keys = [validate_finding(item) for item in items] if prefix == "FND" else items
    for key in keys:
        require(isinstance(key, str) and re.fullmatch(prefix + r"-[0-9]{3,}", key),
                f"bad {prefix} identifier {key}")
    require(len(set(keys)) == len(keys), f"repeated {prefix} reference")


def check_acceptance_stages(changes, document=None, *, scoped=False, design_dir=None):
    """An acceptance stage belongs to the feature, not the development workflow."""
    stages_path = ACCEPTANCE_STAGES if design_dir is None else Path(design_dir) / "acceptance-stages.json"
    rules = read(stages_path)
    require(isinstance(rules, dict), "invalid acceptance stage definitions")
    areas = {f["area"] for f in changes}
    for area, rule in rules.items():
        if scoped and area not in areas:
            continue
        record(rule, ("section", "stage"), ("alternatives",), ("alternatives",))
        alts = rule.get("alternatives", [])
        require(isinstance(alts, list) and all(isinstance(v, str) and v and v == v.strip()
                for v in (rule["section"], rule["stage"], *alts)),
                f"{area} invalid acceptance stage or section")

    sections = {}
    for f in changes:
        require(f["area"] in rules, f"{f['id']} no acceptance stage for {f['area']}")
        rule = rules[f["area"]]
        expected = f["links"].get("stage", rule["stage"])
        require(expected == rule["stage"] or expected in rule.get("alternatives", []),
                f"{f['id']} invalid stage for area {f['area']}")
        for case in f["cases"]:
            require(case["stage"] == expected,
                    f"{case['id']} / {f['id']} expected acceptance stage {expected}, got {case['stage']}")
            sections[case["id"]] = rule["section"]
    if document is not None:
        section = ""
        for line in document.splitlines():
            if re.match(r"^#{1,6}\s", line):
                section = line[4:].strip() if line.startswith("### ") else ""
            if not line.startswith("| ") or line.count("|") != 7:
                continue
            at = line.split("|", 2)[1].strip()
            if at in sections:
                require(sections[at] == section,
                        f"{at} wrong L12 section {section}, expected {sections[at]}")
    return rules


def validate_features(changes, acceptance=None, *, scoped=False, design_dir=None):
    template_path = TEMPLATE if design_dir is None else Path(design_dir) / "change.template.json"
    template = read(template_path)
    used = set()
    graph = {}

    def claim(key, pattern):
        require(re.fullmatch(pattern, key), f"bad identifier {key}")
        require(key not in used, f"duplicate {key}")
        used.add(key)

    for f in changes:
        record(f, template, ("cases", "links", "depends_on"))
        claim(f["id"], r"F-[0-9]{3,}")
        claim(f["source"], r"UH-[0-9]{2,}")
        require(re.fullmatch(r"R-[0-9]{3,}", f["need"]), f"{f['id']} bad need")
        references(f["depends_on"], "F")
        graph[f["id"]] = f["depends_on"]
        links = f["links"]
        record(links, template["links"], template["links"], ("stage", "label"))
        references(links["findings"], "FND", required=True)
        references(links["interfaces"], "IF", required=True)
        references(links["screens"], "SC")
        record(links["verification"], template["links"]["verification"])
        record(links["crud"], "CRUD", "CRUD")
        for tables in links["crud"].values():
            references(tables, "T")
        require(isinstance(f["cases"], list) and f["cases"], f"{f['id']} missing cases")
        for c in f["cases"]:
            record(c, template["cases"][0].keys() - {"examples"},
                   ("system", "operations", "quality", "examples"), ("examples",))
            examples = c.get("examples", [])
            require(isinstance(examples, list), f"{c['id']} invalid examples")
            labels = set()
            for row in examples:
                record(row, ("model", "label", "facts", "expect"), ("facts",))
                require(re.fullmatch(r"[a-z][a-z0-9_-]*", row["model"]) and
                        row["expect"] in ("ready", "hold") and
                        isinstance(row["facts"], list) and all(
                            isinstance(pair, list) and len(pair) == 2 and all(
                                isinstance(k, str) and k.strip() and k.isprintable() for k in pair)
                            for pair in row["facts"]), f"{c['id']} invalid model example")
                key = (row["model"], row["label"])
                require(key not in labels, f"{c['id']} duplicate model example")
                labels.add(key)
            claim(c["id"], r"AT-[0-9]{2,}")
            require(c["expect"] not in c["action"], f"{c['id']} expected result in action")
            references(c["system"], "ST", required=True)
            references(c["operations"], "OT", required=True)
            references(c["quality"], "NF")
    for key, parents in graph.items():
        missing = set(parents) - graph.keys()
        require(not missing, f"{key} missing dependencies {sorted(missing)}")
    TopologicalSorter(graph).prepare()
    return check_acceptance_stages(changes, acceptance, scoped=scoped, design_dir=design_dir)


def read_feature(key, *, design_dir=None):
    # No unvalidated identifiers in paths, including transitive dependencies.
    require(isinstance(key, str) and re.fullmatch(r"F-[0-9]{3,}", key), f"bad feature ID {key}")
    features_dir = FEATURES if design_dir is None else Path(design_dir) / "features"
    try:
        feature = read(features_dir / f"{key}.json")
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError(f"{key}: {exc}") from exc
    require(isinstance(feature, dict) and feature.get("id") == key, f"{key} filename/ID mismatch")
    return feature


def load_scoped(ids, *, design_dir=None):
    """Validate requested features, their prerequisites and the shared records they cite."""
    base = DESIGN if design_dir is None else Path(design_dir)
    references(ids, "F", required=True)
    pending = deque(ids)
    selected = {}
    while pending:
        key = pending.popleft()
        if key in selected:
            continue
        f = selected[key] = read_feature(key) if design_dir is None else read_feature(key, design_dir=base)
        parents = f.get("depends_on")
        references(parents, "F")
        pending.extend(parents)
    changes = list(selected.values())
    if design_dir is None:
        validate_features(changes, scoped=True)
        check_references(changes, ROOT / "docs/vmodel", shared_findings)
    else:
        validate_features(changes, scoped=True, design_dir=base)
        check_references(changes, base.parent / "vmodel", lambda keys: shared_findings(keys, design_dir=base))
    quality = {q for f in changes for c in f["cases"] for q in c["quality"]}
    if quality:
        quality_path = QUALITY if design_dir is None else base / "quality.json"
        catalog = [q for q in read(quality_path) if isinstance(q, dict) and isinstance(q.get("id"), str)
                   and q["id"] in quality]
        check_quality(changes, catalog, scoped=True)
    return changes


def check_quality(changes, quality, *, scoped=False):
    cases = {}
    for f in changes:
        for c in f["cases"]:
            for name in c["quality"]:
                cases.setdefault(name, []).append(c["id"])
    seen = set()
    for q in quality:
        record(q, "id title intent criterion origin design verification".split(),
               ("cases", "verification"), ("cases",))
        record(q["verification"], ("method", "level", "technique"))
        key = q["id"]
        require(re.fullmatch(r"NF-[0-9]{3,}", key) and key not in seen, f"invalid or duplicate {key}")
        seen.add(key)
        require(re.fullmatch(r"NR-\d{3,}・P\d+", q["origin"]), f"{key} quality origin")
        if not scoped:
            require(key in cases, f"{key} missing cases")
            q["cases"] = sorted(cases[key], key=lambda at: int(at[3:]))
    for key in cases:
        require(key in seen, f"unknown {key}")


def load(design_dir=None):
    base = DESIGN if design_dir is None else Path(design_dir)
    paths = sorted((base / "features").glob("*.json"))
    changes = [read_feature(path.stem, design_dir=design_dir) for path in paths]
    changes.sort(key=lambda f: int(f["id"][2:]))
    quality = read(QUALITY if design_dir is None else base / "quality.json")
    require(isinstance(quality, list) and all(isinstance(q, dict) and "cases" not in q for q in quality),
            "quality.json must contain shared definitions only")
    return {"schema": "unharness/design/1", "changes": changes, "quality": quality}


def validate(data, acceptance=None, *, design_dir=None):
    require(isinstance(data, dict) and data.keys() == {"schema", "changes", "quality"}
            and data["schema"] == "unharness/design/1", "unknown design format")
    for group in ("changes", "quality"):
        require(isinstance(data[group], list) and data[group], f"empty {group}")
    rules = validate_features(data["changes"], acceptance, design_dir=design_dir)
    check_quality(data["changes"], data["quality"])
    return rules


def compatibility(data):
    """Keep the published v1 format without a second authoring location."""
    changes = []
    for f in data["changes"]:
        item = {k: v for k, v in f.items() if k not in {"links", "depends_on"}}
        item["cases"] = [{k: v for k, v in c.items() if k not in {"system", "operations", "quality", "examples"}}
                         for c in f["cases"]]
        changes.append(item)
    quality = [{k: v for k, v in q.items() if k != "verification"} for q in data["quality"]]
    return json.dumps({**data, "changes": changes, "quality": quality}, ensure_ascii=False, indent=2) + "\n"


def project(data, docs):
    rules = validate(data, docs[ACCEPT])
    project_tables(data["changes"], data["quality"], docs, rules)
    project_relations(data["changes"], docs)
    # The area label, not the order of features or the numeric part of FT, joins the tables.
    groups = {}
    for f in data["changes"]:
        groups.setdefault(f["area"], []).append(f)
    lines = docs[FEATURE].splitlines()
    seen = set()
    for i, line in enumerate(lines):
        if not line.startswith("| FT-"):
            continue
        key, area, _, _ = [v.strip() for v in line.strip("|").split("|")]
        require(re.fullmatch(r"FT-\d+", key) and key not in seen and area in groups,
                f"{key} duplicate or unknown feature group {area}")
        seen.add(key)
        items = groups.pop(area)
        features = "、".join(f["id"] for f in items)
        cases = "、".join(c["id"] for f in items for c in f["cases"])
        lines[i] = f"| {key} | {area} | {features} | {cases} |"
    require(not groups, f"missing FT for {sorted(groups)}")
    docs[FEATURE] = "\n".join(lines) + "\n"


def readable_definitions(design_dir=None):
    """Reverse lookup for AT and inline FND IDs. Never use a stale generated copy."""
    features_dir = FEATURES if design_dir is None else Path(design_dir) / "features"
    for path in features_dir.glob("F-*.json"):
        try:
            f = read(path)
        except (OSError, ValueError, RecursionError):
            # Malformed files cannot supply a record. The full check reports them.
            continue
        if isinstance(f, dict):
            yield path.stem, f


def shared_findings(keys, *, design_dir=None):
    """Reusing another feature's research does not depend on its implementation."""
    found = set()
    for owner, f in readable_definitions(design_dir=design_dir):
        links = f.get("links")
        entries = links.get("findings") if isinstance(links, dict) else None
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str) and entry["id"] in keys:
                require(f.get("id") == owner, f"{owner} filename/ID mismatch")
                key = validate_finding(entry)
                require(key not in found, f"duplicate {key}")
                found.add(key)
    return found


def scoped_packet(at):
    """Locate a unique owner, then validate only its dependency closure."""
    require(re.fullmatch(r"AT-[0-9]{2,}", at), f"bad case identifier {at}")
    owners = []
    for key, f in readable_definitions():
        cases = f.get("cases")
        if isinstance(cases, list) and any(isinstance(c, dict) and c.get("id") == at for c in cases):
            owners.append(key)
    require(owners, f"unknown case {at}")
    require(len(owners) == 1, f"multiple owners of {at}")
    return packet({"changes": load_scoped(owners)}, at)


def observation_packet(action):
    """No source names, expectations or trace IDs cross the observer boundary."""
    return {"trial": uuid.uuid4().hex, "action": action}


def packet(data, at):
    """For an isolated observer. No oracle, trace, case labels or operating instructions."""
    for f in data["changes"]:
        for c in f["cases"]:
            if c["id"] == at:
                return observation_packet(c["action"])
    raise ValueError(f"unknown case {at}")


def operational_links(data, doc):
    """Operation and user-value tests have distinct scopes."""
    groups = {}
    links = {}
    for line in doc.splitlines():
        if not line.startswith("| OT-"):
            continue
        cells = [v.strip() for v in line.strip("|").split("|")]
        require(len(cells) == 5 and all(cells), "invalid operational test")
        key, kind, _, _, scope = cells
        require(kind in {"OT", "VALUE"} and key not in groups, f"{key} duplicate or unknown kind")
        groups[key] = (kind, re.findall(r"(?<![A-Z])(?:AT|R|NR)-\d+", scope))
    known = {c["id"] for f in data["changes"] for c in f["cases"]}
    known.update(f["need"] for f in data["changes"])
    known.update(q["origin"].split("・")[0] for q in data["quality"])
    for key, (_, scope) in groups.items():
        require(scope and set(scope) <= known, f"{key} unknown operational scope")
    for f in data["changes"]:
        need = f["need"]
        values = [k for k, (kind, scope) in groups.items() if kind == "VALUE" and need in scope]
        require(values, f"{need} no value test")
        for c in f["cases"]:
            ops = [k for k, (kind, scope) in groups.items()
                   if kind == "OT" and c["id"] in scope and need in scope]
            require(ops, f"{c['id']} no operational test for {need}")
            links[c["id"]] = (ops, values)
    return links


def index(data, matrix, ops):
    rows = {r["requirement"]: r for r in matrix["functional"]}
    lines = ["# UNHARNESS　変更から運用までの対応表", "",
             "[編集方法](README.md) · [機能別の定義](features/) · [旧形式の一覧](changes.json) · [調査](../vmodel/research.md) · "
             "[システム試験](../vmodel/L9-system-test-design.md) · [受入条件](../vmodel/L12-acceptance-test-design.md) · "
             "[運用・価値](../vmodel/L14-operational-test-design.md)", "",
             "自動生成した設計案です。①の調査は採否を区別します。②は本実装の試験観点、③は独立判定の参照先、"
             "④は実際に起きたときの対応です。実施結果や承認を含みません。観測前にこの表を渡しません。", ""]
    stages = {}
    for f in data["changes"]:
        for c in f["cases"]:
            stages.setdefault(c["stage"], []).append(c["id"])
    count = sum(map(len, stages.values()))
    lines += ["## 受入区分ごとの一覧", "",
              f"機能 {len(rows)} 件、共通の品質条件 {len(data['quality'])} 件、受入条件 {count} 件です。", "",
              "| 区分 | 受入条件 |", "| --- | --- |"]
    lines.extend(f"| {stage} | {'、'.join(ats)} |" for stage, ats in stages.items())
    lines.append("")
    for f in data["changes"]:
        key = f["id"]
        r = rows[key]
        lines += [f"## {key}　{f['title']}", ""]
        source = f"[機能定義](features/{key}.json)"
        if f["depends_on"]:
            source += "　依存先　" + "、".join(f"[{k}](features/{k}.json)" for k in f["depends_on"])
        lines += [source, "",
                  f"1. **企画・設計**　{r['need']} → {r['source']}。{f['challenge']}。" +
                  "、".join(k+"（"+v+"）" for k, v in r["findings"].items()),
                  f"2. **実装・テスト**　{f['check']}。{'、'.join(r['system'])}"]
        tests, operations = [], []
        for at in r["acceptance"]:
            quality = [q["requirement"] for q in matrix["quality"] if at in q["acceptance"]]
            tests.append(at + ("（" + "、".join(quality) + "）" if quality else ""))
            operations.extend(ops[at][0] + ops[at][1])
        lines += ["3. **検証・計測**　" + "、".join(tests),
                  f"4. **運用・保守**　{f['signal']} → {f['respond']}。{'、'.join(dict.fromkeys(operations))}", ""]
    return "\n".join(lines)
