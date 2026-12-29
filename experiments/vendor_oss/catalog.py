"""Recompute frozen public NVIDIA tables and profiles offline. Never load skills or agents."""
from collections import defaultdict
import hashlib
import json
import re
from pathlib import Path
import sys

# Exact bytes, not a moving default branch. See README for upstream versions.
CATALOG = "c2bf39e315718a8ebe0b7e8c7eea4b17022f3290f389721ee603acb7afbf9fcb"
FABRIC = "3b877b5170fa6561c2dc98593dcf2f35acb0a5061b67e2429a4021e05d1def8f"


def frozen(path, expected):
    data = Path(path).read_bytes()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("not the documented snapshot: " + str(path))
    return data.decode("utf-8")


def skills(doc):
    meta = {x["catalog_dir"]: x for x in doc["skills"]}
    if len(meta) != doc["skill_count"] or len(doc["results"]) != doc["result_row_count"]:
        raise ValueError("inconsistent totals")
    cells = defaultdict(dict)
    for row in doc["results"]:
        name, dim, agent = row["catalog_dir"], row["dimension"], row["agent"]
        cell = cells[dim, name]
        if name not in meta or agent in cell:
            raise ValueError("missing skill or duplicate agent")
        cell[agent] = row["uplift_pct"]
    both = {"claude-code", "codex"}
    seen = {k for d, k in cells}
    if seen != {name for name, row in meta.items() if row["has_results"]}:
        raise ValueError("coverage mismatch")
    summary = dict(catalog=len(meta), measured=len(seen), rows=len(doc["results"]))
    flips = set()
    for dim in sorted({d for d, k in cells}):
        paired = {k: c for (d, k), c in cells.items() if d == dim and c.keys() == both}
        numeric = {k: tuple(c.values()) for k, c in paired.items() if None not in c.values()}
        opposite = {k for k, (a, b) in numeric.items() if a * b < 0}
        flips.update(opposite)
        summary[dim] = dict(both=len(paired), numeric=len(numeric), opposite=len(opposite),
                            opposite_min_5pt=sum(min(map(abs, numeric[k])) >= 5 for k in opposite),
                            single_attempt_opposite=sum(meta[k]["attempts_per_task"] == 1 for k in opposite))
    summary["distinct_opposite"] = len(flips)
    summary["pass_with_opposite"] = sum(meta[k]["verdict"] == "PASS" for k in flips)
    summary["no_dataset_digest"] = sum(not meta[k]["dataset_digest"] for k in seen)
    repeated = {k for (dim, k), c in cells.items() if c.keys() == both
                and (meta[k]["attempts_per_task"] or 0) > 1 and meta[k]["dataset_digest"]}
    summary["multiple_attempts_and_digest"] = len(repeated)
    summary["opposite_multiple_attempts_and_digest"] = len(repeated & flips)
    return summary


def adapters(markdown):
    def columns(prefix):
        (row,) = [line for line in markdown.splitlines() if line.startswith("| " + prefix + " |")]
        return [cell.strip() for cell in row.strip("|").split("|")[1:]]
    names = columns("`FabricConfig` Field")
    def declared(key):
        return {name for name, value in zip(names, columns(key), strict=True) if value.startswith("Yes")}
    tools = declared("`tools.enabled`, `.blocked`")
    turns = declared("`runtime.max_turns`")
    return dict(adapters=len(names), tools=len(tools), turns=len(turns), both=sorted(tools & turns))


def profiles(root):
    # Inspect only named, static description rules. Never evaluate YAML expressions as code.
    variants = [
        ("claude-code", "1af4545dada201ff55f97cb9eac93778e6b3d07def58f275b66126300c185e0f",
         "CC-DESC-CUT", "claude_listing_codepoints"),
        ("codex", "b39619265a15616df29456f191c35e6780d3652cdf427edf215fa50559e916e7",
         "CX-DESC-CUT", "description_codepoints"),
        ("copilot-cli", "f33bd014c92bd5a74c4d947fd0c75afab6b31d5574a99bfe79b0d4195487e6de",
         "CP-DESC-LIMIT", "description_utf16_units"),
    ]
    out = {}
    for name, digest, key, unit in variants:
        data = frozen(Path(root) / (name + ".yaml"), digest)
        found = re.search(key + r', when: "' + unit + r' > ([0-9]+)", effect: (\w+)', data)
        if not found:
            raise ValueError(key)
        limit, effect = found.groups()
        row = {}
        for label, value in [("basic", "字" * 513), ("supplementary", "𠮷" * 513), ("long", "字" * 1025)]:
            n = len(value.encode("utf-16-le")) // 2 if unit.endswith("utf16_units") else len(value)
            row[label] = effect if n > int(limit) else "rule-not-triggered"
        out[name] = row
    return out


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("usage: catalog.py benchmarks.json fabric.md profiles-dir")
    print(json.dumps({"skills": skills(json.loads(frozen(sys.argv[1], CATALOG))),
                      "profiles": profiles(sys.argv[3]),
                      "fabric": adapters(frozen(sys.argv[2], FABRIC))}, indent=2))
