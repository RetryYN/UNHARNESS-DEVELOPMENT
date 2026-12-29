"""Project feature and case references into the existing V-model tables."""
import re
from collections import defaultdict


# Document, column count, column containing the inverse references (one-based).
TABLES = {
    "R": ("L1-requirements.md", 5, 5),
    "SC": ("L2-screen-list.md", 5, 4),
    "IF": ("L3-functional-requirements.md", 5, 5),
    "FND": ("research.md", 6, 6),
    "ST": ("L9-system-test-design.md", 6, 6),
    "OT": ("L14-operational-test-design.md", 5, 5),
}
FIELDS = ("id", "source", "observation", "decision", "next")
BEGIN = "<!-- generated:feature-findings -->"
END = "<!-- /generated:feature-findings -->"


def validate_finding(entry):
    """Return the ID of a shared reference or an inline definition."""
    if isinstance(entry, dict):
        if entry.keys() != set(FIELDS):
            raise ValueError(f"expected finding fields {FIELDS}")
        for field, value in entry.items():
            if (not isinstance(value, str) or not value.strip() or value.splitlines() != [value]
                    or "|" in value or BEGIN in value or END in value):
                raise ValueError(f"{entry['id']} invalid finding {field}")
        if not re.search(r"\[[^\]]+\]\([^)]+\)", entry["source"]):
            raise ValueError(f"{entry['id']} missing source link")
        if entry["decision"] not in {"採用", "不採用", "保留"}:
            raise ValueError(f"{entry['id']} invalid disposition")
        entry = entry["id"]
    if not isinstance(entry, str) or not re.fullmatch(r"FND-\d{3,}", entry):
        raise ValueError(f"invalid finding {entry}")
    return entry


def _number(key):
    return int(key.split("-")[1]), key


def _research(text, definitions):
    # Only inline findings have generated bodies. Keep all hand-written tables.
    if BEGIN in text or END in text:
        if text.count(BEGIN) != 1 or text.count(END) != 1:
            raise ValueError("invalid research generation markers")
        before, _, block = text.partition("\n" + BEGIN + "\n")
        _, end, after = block.partition("\n" + END + "\n")
        if not end:
            raise ValueError("invalid research generation markers")
        text = before + after
    if definitions:
        lines = [BEGIN, "## 機能定義から生成した調査記録", "",
                 "| 発見ID | 出所と確認条件 | 観測事実と限界 | 判断 | 理由・次に確かめること | 関係する要件 |",
                 "| --- | --- | --- | --- | --- | --- |"]
        for key in sorted(definitions, key=_number):
            lines.append("| " + " | ".join(definitions[key][k] for k in FIELDS) + " |  |")
        text += "\n" + "\n".join([*lines, END, ""])
    return text


def _scope(key, current, targets, owners):
    """ST quality and OT business scopes are independent design decisions."""
    ordered = sorted(targets, key=_number)
    if key.startswith("ST-"):
        nf = re.findall(r"NF-\d+", current)
        features = sorted({owners[at]["id"] for at in ordered}, key=_number)
        return "、".join("・".join(group) for group in (features, nf, ordered) if group)
    if key.startswith("OT-"):
        needs = re.findall(r"(?<![A-Z])(?:R|NR)-\d+", current)
        for at in ordered:
            need = owners[at]["need"]
            if need not in needs:
                raise ValueError(f"{at} wrong operational scope {key} for {need}")
        return "、".join(needs + ordered)
    return "、".join(ordered)


def project_relations(features, docs):
    """Refresh reverse links from a complete, validated set of features."""
    refs = defaultdict(set)
    definitions = {}
    owners = {}
    for f in features:
        links = f["links"]
        refs[f["need"]].add(f["id"])
        for key in links["interfaces"] + links["screens"]:
            refs[key].add(f["id"])
        for entry in links["findings"]:
            key = validate_finding(entry)
            if isinstance(entry, dict):
                if key in definitions:
                    raise ValueError(f"duplicate {key}")
                definitions[key] = entry
            refs[key].add(f["id"])
        for case in f["cases"]:
            owners[case["id"]] = f
            for key in case["system"] + case["operations"]:
                refs[key].add(case["id"])

    updates = {}
    seen = set()
    for prefix, (name, width, column) in TABLES.items():
        text = _research(docs[name], definitions) if prefix == "FND" else docs[name]
        lines = text.split("\n")
        for i, line in enumerate(lines):
            if not line.startswith("| " + prefix + "-"):
                continue
            cells = line.split("|")
            key = cells[1].strip()
            if not re.fullmatch(prefix + r"-\d+", key):
                continue
            if len(cells) != width + 2 or cells[-1].strip():
                raise ValueError(f"{name} invalid row {key}")
            if prefix == "OT" and cells[2].strip() == "VALUE":
                continue
            if key in seen:
                raise ValueError(f"{name} duplicate {key}")
            if prefix == "FND" and key not in definitions:
                validate_finding(dict(zip(FIELDS, (s.strip() for s in cells[1:6]))))
            seen.add(key)
            scope = _scope(key, cells[column], refs.get(key, ()), owners)
            cells[column] = f" {scope or '—'} "
            lines[i] = "|".join(cells)
        updates[name] = "\n".join(lines)
    unknown = refs.keys() - seen
    if unknown:
        raise ValueError(f"unknown design references {sorted(unknown)}")
    docs.update(updates)


def check_references(features, directory, shared_findings):
    """Look up only the shared catalog rows used by this selection.

    Generated reverse links can be stale during editing. They do not establish
    dependencies, ownership or coverage for new cases.
    """
    wanted = set()
    inline = set()
    for f in features:
        links = f["links"]
        wanted.update([f["need"], *links["interfaces"], *links["screens"]])
        for tables in links["crud"].values():
            wanted.update(tables)
        for entry in links["findings"]:
            if isinstance(entry, dict):
                if entry["id"] in inline:
                    raise ValueError(f"duplicate {entry['id']}")
                inline.add(entry["id"])
            else:
                wanted.add(entry)
        for c in f["cases"]:
            wanted.update(c["system"] + c["operations"])

    rows = {}
    requested = wanted | inline
    for prefix, (name, width, _) in {**TABLES, "T": ("L4-function.md", 5, 0)}.items():
        if not any(key.startswith(prefix + "-") for key in requested):
            continue
        text = (directory / name).read_text(encoding="utf-8")
        if prefix == "FND":
            text = _research(text, {})
        for line in text.splitlines():
            if not line.startswith("| " + prefix + "-"):
                continue
            cells = [s.strip() for s in line.split("|")[1:-1]]
            if not cells or cells[0] not in requested:
                continue
            key = cells[0]
            if key in rows or key in inline or len(cells) != width:
                raise ValueError(f"duplicate or invalid {key}")
            if prefix == "FND":
                validate_finding(dict(zip(FIELDS, cells[:5])))
            rows[key] = cells
    unknown = wanted - rows.keys() - inline
    external = {k for k in unknown if k.startswith("FND-")}
    if external:
        unknown -= shared_findings(external)
    if unknown:
        raise ValueError(f"unknown design references {sorted(unknown)}")
    for f in features:
        for case in f["cases"]:
            for key in case["operations"]:
                if rows[key][1] != "OT":
                    raise ValueError(f"{key} is not an operational test")
                _scope(key, rows[key][-1], [case["id"]], {case["id"]: f})
            covered = {q for k in case["system"] for q in re.findall(r"NF-\d+", rows[k][-1])}
            if not set(case["quality"]) <= covered:
                raise ValueError(f"{case['id']} missing system link for quality")
