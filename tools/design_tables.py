"""Project feature-owned table bodies without editing examples or neighbouring prose."""
import re


def _replace(lines, heading, column, rows):
    """Locate the table by section and header, even when it has no data rows."""
    matches = []
    section = ""
    for i, line in enumerate(lines):
        if line.startswith("#"):
            section = line.rstrip()
        elif section == heading and line.startswith(f"| {column} |"):
            matches.append(i)
    if len(matches) != 1:
        raise ValueError(f"{heading} expected one {column} table, got {len(matches)}")

    header = matches[0]
    width = lines[header].count("|") - 1
    if (header + 1 >= len(lines)
            or not re.fullmatch(r"\|" + r" *:?-+:? *\|" * width, lines[header + 1].rstrip())
            or any(len(row) != width for row in rows)):
        raise ValueError(f"{heading} invalid {column} table columns")
    start = end = header + 2
    while end < len(lines) and lines[end].startswith("|"):
        end += 1
    newline = "\r\n" if lines[header].endswith("\r\n") else "\n"
    lines[start:end] = ["| " + " | ".join(row) + " |" + newline for row in rows]


def project_tables(features, quality, docs, rules):
    """Rebuild complete feature and case rows from validated definitions, in source order."""
    requirements, design, crud, verification, observations = [], [], [], [], []
    cases = {area: [] for area in rules}
    uh = {area: [] for area in rules}
    at = {area: [] for area in rules}
    for f in features:
        key, src, need, area, title = (f[k] for k in ("id", "source", "need", "area", "title"))
        links = f["links"]
        check = links["verification"]
        ids = [c["id"] for c in f["cases"]]
        trace = src + "・" + key
        requirements.append((key, title, f["requirement"], f["challenge"], f["actor"],
                             need + "・" + src, "、".join(ids)))
        design.append((key, area, title, f["design"], src + "・" + need, "、".join(ids)))
        crud.append((key, *("、".join(links["crud"][op]) or "—" for op in "CRUD")))
        verification.append((trace + " " + title, check["method"], check["level"],
                             check["technique"], "・".join(ids)))

        anchor = rules[area]["section"].lower().replace(" ", "-")
        uh[area].append((src, links.get("label") or title,
                         f["requirement"].replace("](../../", "]("),
                         f"[{'・'.join(ids)}](ACCEPTANCE.md#{anchor})"))
        for c in f["cases"]:
            cases[area].append((c["id"], c["stage"], c["title"], c["action"], c["expect"], trace))
            observations.append((c["id"], c["observe"], c["diagnose"]))
            at[area].append((c["id"], f"[{src}](REQUIREMENTS.md#{anchor})", c["action"], c["expect"]))

    # Commit the in-memory changes together only after every destination was located.
    pending = {}

    def replace(name, heading, column, rows):
        if name not in pending:
            pending[name] = docs[name].splitlines(keepends=True)
        _replace(pending[name], heading, column, rows)

    replace("L3-functional-requirements.md", "#### 3-1 機能一覧", "機能ID", requirements)
    replace("L4-function.md", "## 第3章 機能一覧", "機能ID", design)
    replace("L4-function.md", "## 第7章 CRUDマトリクス", "機能", crud)
    replace("L11-trace-uat.md", "### 機能ごとの対応", "要件", verification)
    needs, policies, coverage = [], [], []
    for q in quality:
        key, title, origin = q["id"], q["title"], q["origin"]
        ids = "、".join(q["cases"])
        check = q["verification"]
        needs.append((key, title, q["intent"], q["criterion"], origin, ids))
        policies.append((key, title, q["design"], origin.split("・")[0], ids))
        coverage.append((key + " " + title, check["method"], check["level"],
                         check["technique"], "・".join(q["cases"])))
    replace("L3-functional-requirements.md", "### 第4章 非機能要件", "ID", needs)
    replace("L4-function.md", "### 10-2 非機能設計方針", "ID", policies)
    replace("L11-trace-uat.md", "### 非機能要件の対応", "要件", coverage)
    acceptance = "L12-acceptance-test-design.md"
    replace(acceptance, "### 独立観測との照合表", "テストID", observations)
    for area, rule in rules.items():
        heading = "### " + rule["section"]
        replace(acceptance, heading, "テストID", cases[area])
        replace("REQUIREMENTS.md", heading, "要件", uh[area])
        replace("ACCEPTANCE.md", heading, "試験", at[area])
    docs.update({name: "".join(lines) for name, lines in pending.items()})
