"""Compare UT credits and the changed text files listed by an independent inventory.

python -B tools/credit_check.py --source ../source --pack ../expanded \
    --changed src/cli.ts --changed old/template.md=new/template.md

Place "Modified by UNHARNESS" in a //, # or HTML comment on the first line
(after any shebang). Unsupported formats require separate review. This checks
only the supplied pairs and root credits, never completeness or release status.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import stat

from snapshot import portable, require


# Pinned UT Apache-2.0 text after universal-newline conversion.
LICENSE_HASH = "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"
ROOT_FILES = ("LICENSE", "NOTICE", "README.md")
MARKERS = {
    "// Modified by UNHARNESS": {".ts", ".tsx", ".js", ".cjs", ".mjs", ".rs"},
    "# Modified by UNHARNESS": {".sh", ".bash", ".ps1", ".py", ".yaml", ".yml", ".toml"},
    "<!-- Modified by UNHARNESS -->": {".md", ".html"},
}


def linked(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def files(root):
    """Enumerate exact paths, including case and Unicode aliases on POSIX."""
    result = {}

    def visit(folder):
        names = set()
        for path in folder.iterdir():
            key = portable(path.name)
            require(key not in names and not linked(path), "alias-or-link")
            names.add(key)
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                visit(path)
            else:
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "not-independent-file")
                result[path.relative_to(root).as_posix()] = path

    visit(root)
    return result


def text(index, name):
    require(name in index, "missing-target")
    path = index[name]
    require(0 < path.stat().st_size <= 16 * 1024 * 1024, "empty-or-oversize")
    value = path.read_text(encoding="utf-8-sig")
    require(value.strip() and "\x00" not in value
            and not value.startswith("version https://git-lfs.github.com/spec/"), "invalid-text")
    return value


def exact_ref(block, name):
    return re.search(rf"(?<![\w./\\~:-])\./{re.escape(name)}(?![\w/\\~?#-]|\.(?!\s|$))", block) is not None


def compare(source, pack, changed):
    roots = [Path(source), Path(pack)]
    for root in roots:
        require(not any(linked(p) for p in (root, *root.parents)) and root.is_dir(), "bad-root")
    a, b = [r.resolve() for r in roots]
    require(a != b and a not in b.parents and b not in a.parents, "overlapping-inputs")
    before, after = files(a), files(b)
    require(changed, "no-changed-files")
    pairs = []
    seen_source, seen_pack = set(), set()
    for item in changed:
        old, sep, new = item.partition("=")
        new = new if sep else old
        require(old in before and new in after and "=" not in new, "unknown-pair")
        require(old not in seen_source and new not in seen_pack, "duplicate-target")
        require(old not in ROOT_FILES[:2] and new not in ROOT_FILES[:2], "reserved-credit")
        seen_source.add(old)
        seen_pack.add(new)
        pairs.append((old, new))

    source_license, notice, readme = [text(before, name) for name in ROOT_FILES]
    require(hashlib.sha256(source_license.encode()).hexdigest() == LICENSE_HASH, "unknown-license")
    owner = re.search(r"^Copyright [0-9]{4} EXAMPLE-PUBLISHER$", notice, re.M)
    require(owner and "Apache License, Version 2.0" in notice, "unknown-notice")
    start = "Apache License, Version 2.0.\n\n" + owner.group() + "\n\n"
    require(readme.count(start) == 1, "unknown-readme")
    block = start + readme.split(start)[1].split("\n\n", 1)[0].rstrip("\n")
    require(exact_ref(block, "LICENSE") and exact_ref(block, "NOTICE"), "incomplete-attribution")
    license_out, notice_out, readme_out = [text(after, name) for name in ROOT_FILES]
    require(license_out == source_license, "license-changed")
    for fragment, output in ((notice, notice_out), (block, readme_out)):
        require("\n" + fragment.rstrip("\n") + "\n" in "\n" + output + "\n", "credit-changed")

    for old, new in sorted(pairs):
        original, modified = text(before, old), text(after, new)
        require(original != modified, "unchanged-input")
        has_shebang = modified.startswith("#!")
        header = modified.partition("\n")[2] if has_shebang else modified
        line, _, body = header.partition("\n")
        suffix = Path(new).suffix.lower()
        if has_shebang and not suffix:
            suffix = ".sh"
        require(suffix in MARKERS.get(line, ()) and body.strip(), "missing-change-notice-or-body")
    digest = hashlib.sha256()
    for old, new in [(p, p) for p in ROOT_FILES] + sorted(pairs):
        for name, index in ((old, before), (new, after)):
            with index[name].open("rb") as stream:
                digest.update(name.encode() + b"\0" + hashlib.file_digest(stream, "sha256").digest())
    return {"modified_pairs": len(pairs), "checked_sha256": digest.hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--pack", type=Path, required=True)
    parser.add_argument("--changed", action="append", required=True, metavar="PATH[=PACK_PATH]")
    args = parser.parse_args()
    result = {"scope": "root-credits-and-declared-text-pairs", "state": "review"}
    try:
        result.update(compare(**vars(args)), state="credits-match")
    except (OSError, UnicodeError, RecursionError) as error:
        result["reason"] = type(error).__name__
    except ValueError as error:
        result["reason"] = str(error)
    print(json.dumps(result, sort_keys=True))
    return int(result["state"] != "credits-match")


if __name__ == "__main__":
    raise SystemExit(main())
