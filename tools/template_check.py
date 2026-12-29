"""Compare two logical input inventories without loading the original program."""
import argparse
import json
from pathlib import Path
import re
import sys


def unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def index(rows):
    if not isinstance(rows, list) or not rows:
        raise ValueError("empty or invalid inventory")
    data = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"key", "origin", "sha256"}:
            raise ValueError("invalid fields")
        key = row["key"]
        if not isinstance(key, str) or not key or key != key.strip() or not key.isprintable() or key in data:
            raise ValueError("invalid or duplicate logical key")
        if row["origin"] not in ("file", "builtin"):
            raise ValueError("invalid origin")
        if not isinstance(row["sha256"], str) or not re.fullmatch("[a-f0-9]{64}", row["sha256"]):
            raise ValueError("invalid digest")
        data[key] = row
    return data


def compare(before, after):
    left, right = index(before), index(after)
    common = left.keys() & right.keys()
    counts = {
        "missing": len(left.keys() - right.keys()),
        "added": len(right.keys() - left.keys()),
        "origin_changed": sum(left[k]["origin"] != right[k]["origin"] for k in common),
        "content_changed": sum(left[k]["sha256"] != right[k]["sha256"] for k in common),
    }
    return {"state": "different" if any(counts.values()) else "equal",
            "before": len(left), "after": len(right), **counts}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", required=True, type=Path)
    parser.add_argument("--after", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        result = compare(read(args.before), read(args.after))
    except (ValueError, OSError, RecursionError):
        print(json.dumps({"state": "invalid"}))
        return 2
    print(json.dumps(result, sort_keys=True))
    return int(result["state"] != "equal")


if __name__ == "__main__":
    sys.exit(main())
