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
import unicodedata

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


CREDIT_TARGETS = {"./LICENSE", "./NOTICE"}
LINK_TARGET = re.compile(
    r"""^(?:<([^<>\r\n]+)>|([^\s()<>]+))(?:\s+(?:"[^"\r\n]*"|'[^'\r\n]*'))?$"""
)
HTML_TAG = re.compile(r"<!--|<[A-Za-z/!?]")
REF_DEF = re.compile(r"^[ \t]{0,3}\[[^\]\r\n]+\]:")
PARTICLES = "はがをにへとやのもか"
TOKEN_SPLIT = re.compile(
    r"(?:[\s|、。（）「」『』【】]+"
    rf"|(?<=[^\x00-\x7f])[{PARTICLES}](?=\./)"
    rf"|(?<=\./LICENSE)[{PARTICLES}](?=[^\x00-\x7f]|\./|$)"
    rf"|(?<=\./NOTICE)[{PARTICLES}](?=[^\x00-\x7f]|\./|$))"
)
# Match the entire visible token, including optional surrounding punctuation.
# Bound the amount of formatting we interpret; unfamiliar markup needs review.
PLAIN_REF = re.compile(
    r"""(?:See:)?[(\["'*_~]{0,8}(<\./(?:LICENSE|NOTICE)>|\./(?:LICENSE|NOTICE))"""
    r"""(?:(?:\.{1,3}|[!?,;:]{1,2})|(?:\*{1,3}|_{1,2}|~~|["')\]])){0,4}""",
    re.ASCII,
)


def credit_refs(block):
    """Check the supported README forms without opening the referenced files.

    A recognized code span or link contributes its literal target to the
    surrounding token. A non-reference contributes a non-printing barrier,
    never a space that could turn a prefix into a separate file name.
    """
    if HTML_TAG.search(block) or any(
        unicodedata.category(c) == "Cf" or (unicodedata.category(c) == "Cc" and c not in "\n\r\t")
        for c in block
    ):
        return set()
    lines = block.splitlines()
    has_ref_def = any(REF_DEF.match(line) for line in lines)
    text = "\n".join(line for line in lines if not REF_DEF.match(line))
    plain, i, end = [], 0, len(text)
    next_ticks, last_by_len = {}, {}
    p = 0
    while p < end:
        if text[p] == "`":
            q = p
            while q < end and text[q] == "`":
                q += 1
            n = q - p
            if n in last_by_len:
                next_ticks[last_by_len[n]] = p
            last_by_len[n] = p
            p = q
        else:
            p += 1
    while i < end:
        ch = text[i]
        if ch == "`":
            j = i
            while j < end and text[j] == "`":
                j += 1
            close = next_ticks.get(i)
            if close is not None:
                span_end = close + (j - i)
                body = text[j:close].strip()
                plain.append(body if body in CREDIT_TARGETS else "\x01")
                i = span_end
            else:
                plain.append("\x01")
                i = j
            continue
        if ch == "[":
            depth, j, multiline = 1, i + 1, False
            while j < end and depth > 0:
                if text[j] == "[":
                    depth += 1
                elif text[j] == "]":
                    depth -= 1
                elif text[j] in "\r\n":
                    multiline = True
                j += 1
            if depth > 0:
                plain.append("\x01")
                i = end
                continue
            if j < end and text[j] == "(":
                k, quote = j + 1, None
                while k < end and text[k] not in "\r\n":
                    c = text[k]
                    if quote:
                        if c == quote:
                            quote = None
                        k += 1
                    elif c in ('"', "'"):
                        quote = c
                        k += 1
                    elif c == "<":
                        gt = k + 1
                        while gt < end and text[gt] not in ">\r\n":
                            gt += 1
                        k = gt + 1 if gt < end and text[gt] == ">" else gt
                    elif c == ")":
                        break
                    else:
                        k += 1
                if k < end and text[k] == ")" and quote is None:
                    target = None if multiline else LINK_TARGET.fullmatch(text[j + 1:k].strip())
                    dest = (target.group(1) or target.group(2)) if target else None
                    plain.append(dest if dest in CREDIT_TARGETS else "\x01")
                    i = k + 1
                else:
                    plain.append("\x01")
                    i = k
                continue
            if j < end and text[j] == "[":
                k = j + 1
                while k < end and text[k] not in "]\r\n":
                    k += 1
                plain.append("\x01")
                i = k + 1 if k < end and text[k] == "]" else k
                continue
            if not multiline and not has_ref_def and "[" not in text[i + 1:j - 1]:
                plain.append(text[i:j])
            else:
                plain.append("\x01")
            i = j
            continue
        plain.append(ch)
        i += 1
    found = set()
    for token in TOKEN_SPLIT.split("".join(plain)):
        match = PLAIN_REF.fullmatch(token)
        if match:
            found.add(match.group(1).strip("<>"))
    return found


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
    require(credit_refs(block) == CREDIT_TARGETS, "incomplete-attribution")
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
