"""Cross-check the public selection tables and cross-feature examples against AT owners."""
from collections import Counter
import json
import re

from crosswalk import ROOT, refs


def section(text, heading):
    parts = re.split(r"^#{2,3} " + re.escape(heading) + r"$", text, flags=re.M)
    if len(parts) != 2:
        raise ValueError(heading)
    return re.split(r"^#{2,3} ", parts[1], maxsplit=1, flags=re.M)[0]


def identifiers(text, kind):
    for line in text.splitlines():
        if line.startswith("| "):
            keys = refs(line, kind)
            if keys:
                yield keys, line


def audit(requirements, acceptance, features, examples):
    owner = {}
    selected = set()
    for f in features:
        uh = int(f["source"].removeprefix("UH-"))
        for c in f["cases"]:
            at = int(c["id"].removeprefix("AT-"))
            if at in owner:
                raise ValueError(f"duplicate AT-{at:02}")
            owner[at] = uh
            if c["stage"] not in {"A", "B", "C", "D", "終了判断"}:
                selected.add(at)

    def optional_rows(text, kind):
        parts = re.split(r"^## 機能別の条件$", text, flags=re.M)
        if len(parts) != 2:
            raise ValueError("optional section missing or repeated")
        for line in re.split(r"^## ", parts[1], maxsplit=1, flags=re.M)[0].splitlines():
            cells = [cell.strip() for cell in line.split("|")[1:-1]]
            if cells and cells[0].startswith(kind + "-"):
                if len(cells) != 4 or not re.fullmatch(kind + r"-\d{2}", cells[0]):
                    raise ValueError("malformed selection row")
                yield cells

    accepted = Counter()
    for cells in optional_rows(acceptance, "AT"):
        case = int(cells[0][3:])
        if case not in selected or refs(cells[1], "UH") != {owner[case]}:
            raise ValueError(f"unexpected acceptance row: AT-{case:02}")
        accepted[case] += 1
    if accepted != Counter(selected):
        raise ValueError("missing or repeated acceptance row")

    listed = Counter()
    for cells in optional_rows(requirements, "UH"):
        uhs = refs(cells[0], "UH")
        expected = {a for a in selected if owner[a] in uhs}
        actual = refs(cells[-1], "AT")
        if expected != actual or {owner[a] for a in expected} != uhs:
            raise ValueError((cells[0], "UH", sorted(uhs), "AT difference", sorted(expected ^ actual)))
        listed.update(actual)
    if not selected or listed != Counter(selected):
        raise ValueError(("absent or repeated AT", sorted(a for a in selected if listed[a] != 1)))

    rules = section(examples, "複数の機能にまたがる照合")
    cases = section(examples, "機能をまたぐ反例")
    groups = Counter(frozenset(keys) for keys, _ in identifiers(rules, "UH"))
    observed = Counter()
    for ats, _ in identifiers(cases, "AT"):
        if not ats <= owner.keys():
            raise ValueError(("unknown AT", sorted(ats - owner.keys())))
        observed[frozenset(owner[a] for a in ats)] += 1
    if not groups or groups != observed:
        raise ValueError(("combinations", groups - observed, observed - groups))
    return len({owner[a] for a in selected}), len(selected), groups.total()


def check():
    files = (ROOT / "docs/design/features").glob("F-*.json")
    return audit(
        (ROOT / "REQUIREMENTS.md").read_text(encoding="utf-8"),
        (ROOT / "ACCEPTANCE.md").read_text(encoding="utf-8"),
        (json.loads(path.read_text(encoding="utf-8")) for path in files),
        (ROOT / "experiments/independent/coverage.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    print("optional UH / AT / examples", *check())
