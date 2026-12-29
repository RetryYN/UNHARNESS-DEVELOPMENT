"""Scoped design leads from published engineering work. No external fetch or execution."""
import re

from design_views import DESIGN, read, require

CATALOG = DESIGN / "precedents.json"
PIN = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+/blob/[0-9a-f]{40}/[^\s]+")
FIELDS = {"id", "cases", "sources", "boundary", "action", "observe"}


def leads(features):
    # A shared dependency does not expand the research target or narrow its required checks.
    owners = {at: f for f, item in features.items() if item["scope"] == "requested"
              for at in item["acceptance"]}
    if not owners:
        return []
    rows = read(CATALOG)
    require(isinstance(rows, list) and rows, "precedents: expected a nonempty list")
    result, seen = [], set()
    for row in rows:
        require(isinstance(row, dict) and isinstance(row.get("cases"), list) and row["cases"]
                and all(isinstance(at, str) and re.fullmatch("AT-[0-9]{2,}", at) for at in row["cases"]),
                "precedents: invalid case list")
        matches = {at: owners[at] for at in row["cases"] if at in owners}
        if not matches:
            continue
        require(row.keys() == FIELDS and all(isinstance(row[k], str) and row[k].strip()
                and row[k].isprintable() for k in ("id", "boundary", "action", "observe"))
                and re.fullmatch("[a-z][a-z0-9-]*", row["id"]) and row["id"] not in seen
                and len(set(row["cases"])) == len(row["cases"]), "precedents: invalid or duplicate entry")
        seen.add(row["id"])
        sources = row["sources"]
        require(isinstance(sources, list) and sources and all(
            isinstance(url, str) and PIN.fullmatch(url) for url in sources)
            and len(set(sources)) == len(sources), "precedents: expected distinct pinned sources")
        result.append({**row, "cases": matches, "status": "unverified"})
    return result
