"""Trace candidate rows to AT owners. This reports references, never a product verdict."""
from collections import defaultdict
import json
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[2]
INDEXES = ("industry-oss", "nvidia-agents", "nvidia-compute", "nvidia-evaluation")


def refs(row, prefix):
    out = set()
    for block in re.findall(rf"(?<![A-Za-z0-9]){prefix}-(\d+(?:[・〜]\d+)*)", row):
        for code in block.split("・"):
            limits = list(map(int, code.split("〜")))
            if len(limits) > 2 or limits[-1] < limits[0]:
                raise ValueError(code)
            out.update(range(limits[0], limits[-1] + 1))
    return out


def rows(path):
    for n, line in enumerate((ROOT / path).read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith("| "):
            plain = re.sub(r"\]\([^)]+\)", "]", line)
            yield n, [x.strip() for x in plain.split("|")[1:-1]]


def owners():
    owner = {}
    for path in sorted((ROOT / "docs/design/features").glob("F-*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data["id"] != path.stem or not data["cases"]:
            raise ValueError(path)
        for case in data["cases"]:
            k = int(case["id"].removeprefix("AT-"))
            if k in owner:
                raise ValueError(f"repeated AT-{k:02d}")
            owner[k] = int(path.stem[2:])
    if not owner:
        raise ValueError("missing definitions")
    return owner


def reuse(owner):
    inventory = {}
    for _, cells in rows("docs/design/reuse.md"):
        if not re.fullmatch(r"F-\d{3}", cells[0]):
            continue
        f = int(cells[0][2:5])
        for a in refs("AT-" + cells[1], "AT"):
            if a in inventory:
                raise ValueError(f"ambiguous reuse AT-{a:02d}")
            inventory[a] = f
    if owner != inventory:
        raise ValueError(sorted(set(owner.items()) ^ set(inventory.items())))


def named_owner(fs, ats, owner):
    # Match via each AT's owner. Never take the Cartesian product or zip by row order.
    if {owner.get(k) for k in ats} != fs:
        raise ValueError((fs, ats))


def indexed_sources():
    """Reconcile the independent reading lists against the source links of each precedent."""
    sources = defaultdict(set)
    locations = defaultdict(list)
    for index in INDEXES:
        path = f"docs/design/{index}.md"
        key = None
        seen = set()
        for n, line in enumerate((ROOT / path).read_text(encoding="utf-8").splitlines(), 1):
            if line.startswith("## "):
                key = line[3:].strip()
                if not key or key in seen:
                    raise ValueError(f"duplicate or missing key in {path}")
                seen.add(key)
                locations[key].append(f"{path}:{n} {key}")
            elif key is not None:
                sources[key].update(re.findall(r"\]\((https://[^)]+)\)", line))
        if not seen:
            raise ValueError(f"empty index {path}")
    return sources, locations


def comparisons(owner):
    sources, locations = indexed_sources()
    records = json.loads((ROOT / "docs/design/precedents.json").read_text(encoding="utf-8"))
    links = defaultdict(list)
    seen = set()
    for record in records:
        key = record["id"]
        if key in seen or not record["sources"] or sources.get(key) != set(record["sources"]):
            raise ValueError(f"ambiguous comparison or source mismatch: {key}")
        seen.add(key)
        cases = record["cases"]
        if not cases or len(set(cases)) != len(cases):
            raise ValueError(f"ambiguous comparison cases: {key}")
        for identifier in cases:
            if not re.fullmatch(r"AT-\d{2}", identifier) or int(identifier[3:]) not in owner:
                raise ValueError(f"unknown acceptance case: {identifier}")
            links[int(identifier[3:])].extend(locations[key])
    if not seen or set(locations) != seen:
        raise ValueError("unmatched comparison index")
    return links


def trace():
    owner = owners()
    reuse(owner)
    links = comparisons(owner)
    print("reuse F/AT", len(set(owner.values())), len(owner))
    print("precedents F/AT", len({owner[a] for a in links}), len(links))
    supplemental = set()
    for _, cells in rows("experiments/independent/coverage.md"):
        if cells[0].startswith("F-"):
            for pair in cells[0].split("、"):
                ats = refs(pair, "AT")
                named_owner(refs(pair, "F"), ats, owner)
                if supplemental & ats:
                    raise ValueError("duplicate supplemental AT")
                supplemental.update(ats)
    if supplemental != owner.keys() - links.keys():
        raise ValueError(("update supplemental rows", sorted(supplemental ^ (owner.keys() - links.keys()))))
    print("supplemental comparisons (not results)", len(supplemental))
    return owner, dict(links)


if __name__ == "__main__":
    owner, links = trace()
    if "--detail" in sys.argv:
        for a in sorted(owner):
            print(f"F-{owner[a]:03d} AT-{a:02d}", *links.get(a, ["—"]), sep="  ")
