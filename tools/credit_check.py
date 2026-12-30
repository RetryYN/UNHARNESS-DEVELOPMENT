"""Compare UT credits and the changed text files listed by an independent inventory.

python -B tools/credit_check.py --source ../source --pack ../expanded \
    --changed src/cli.ts --changed old/template.md=new/template.md

Place "Modified by UNHARNESS" in a //, # or HTML comment on the first line
(after any shebang). Unsupported formats require separate review. This checks
only the supplied pairs and root credits, never completeness or release status.
"""
import argparse
import hashlib
from html import unescape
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
# Accept only the entire supported construct. Never rescan the remainder
# of a malformed link as prose, including its title or its display label.
LABEL = re.compile(r"\[[^\[\]`]*(?:`[^\[\]`]+`[^\[\]`]*)*\]")
LINK = re.compile(
    r"""\([ \t]*(?:<([^<>\r\n]+)>|([^\s()<>"']+))"""
    r"""(?:[ \t]+(?:"[^"\r\n]*"|'[^'\r\n]*'|\([^()\r\n]*\)))?[ \t]*\)"""
)
CODE = re.compile(r"`([^`\r\n]+)`")
# Image text and automatic URLs are never file references.
IMAGE = re.compile("!" + LABEL.pattern + LINK.pattern)
AUTOLINK = re.compile(r"<https?://[^<>\s\[\]\x60]+>", re.IGNORECASE)
BREAK = re.compile(r"<br[ \t]*/?>", re.IGNORECASE)
HTML_TAG = re.compile(r"<[A-Za-z/!?]")
PARTICLES = "はがをにへとやのもか"
TOKEN_SPLIT = re.compile(
    r"(?:[ \t\r\n|　：、。（）「」『』【】“”‘’]+"
    rf"|(?<=[^\x00-\x7f])[{PARTICLES}](?=\./)"
    r"|(?:(?<=\./LICENSE)|(?<=\./NOTICE))"
    r"(?:(?:および|及び|または|ならびに)(?=\s|\./)|(?:です|である|で)(?=[。！？\s]|$)"
    rf"|[{PARTICLES}](?=[^\x00-\x7f]|\s|\./|$)))"
)
# Keep punctuation bounded and require the complete token, so even a
# formatted prefix of a longer file name cannot establish a reference.
PLAIN_REF = re.compile(
    r"""(?:(?i:see):)?[(\["']{0,8}(<\./(?:LICENSE|NOTICE)>|\./(?:LICENSE|NOTICE))"""
    r"""(?:(?:\.{1,3}|[!?,;:]{1,2}|'s)|["')\]]){0,4}""",
    re.ASCII,
)


def unformat(text):
    """Strip only paired emphasis, including pairs spanning several words."""
    parts = []
    opened = {}
    pos = 0
    for mark in re.finditer(r"\*+|_+|~+|\||\n", text):
        tag = mark[0]
        if tag in ("|", "\n"):
            opened.clear()  # Only pair emphasis within one cell and physical line.
            continue
        if tag not in ("*", "**", "***", "_", "__", "~~"):
            continue
        left = text[mark.start() - 1] if mark.start() else " "
        right = text[mark.end()] if mark.end() < len(text) else " "
        parts.append(text[pos:mark.start()])
        pos = mark.end()
        # Underscores cannot delimit emphasis inside a Unicode word.
        left_word = left.isalnum() and (left.isascii() or tag.startswith("_"))
        right_word = right.isalnum() and (right.isascii() or tag.startswith("_"))
        if tag in opened and not left.isspace() and not right_word:
            parts[opened.pop(tag)] = ""
        else:
            if not left_word and not right.isspace():
                opened[tag] = len(parts)
            parts.append(tag)
    return "".join(parts) + text[pos:]


def hidden_cells(block):
    """GFM discards table cells past the width of the delimiter row."""
    width = None
    for line in block.split("\n"):
        row = line.lstrip(" \t>").rstrip(" \t")
        # A one-column delimiter may omit both outer pipes.
        cells = row.removeprefix("|").removesuffix("|").split("|")
        if width is not None and len(cells) > width:
            return True
        if all(re.fullmatch(r":?-+:?", cell.strip()) for cell in cells):
            width = len(cells)
    return False


# The supported README subset cannot prove visibility across arbitrary HTML.
# Allow simple closed metadata without embedded markup and explicit block
# boundaries. Never use a closing tag from an attribute, comment or code span.
METADATA = re.compile(r"<!--(?!-?>)[^<]*?-->|<\?[^<]*?\?>|<!\[CDATA\[[^<]*?\]\]>|<![A-Z][^<>]*>")
RAW_LINE = re.compile(
    r"""<(script|style|textarea|pre|template|title)(?:[ \t]+[\w:-]+(?:=(?:"[^"<>]*"|'[^'<>]*'))?)*>""",
    re.IGNORECASE | re.ASCII,
)


# Only skip complete top-level fences. Consume their contents before HTML
# recognition, so examples cannot close a real block or open a fake one.
PREFIX_TOKEN = re.compile(r"^ {0,3}(`{3,}|~{3,}|\$\$)[^\n]*|<[A-Za-z/!?]|`+", re.M)
PRESENTATION = re.compile(
    r"""<(?:/(?:p|a|details|summary|kbd)|(?:p|img|a|details|summary|kbd)"""
    r"""(?:[ \t]+(?:align|src|alt|width|height|name|href|id|title)=(?:"[^"<>\n]*"|'[^'<>\n]*'))*[ \t]*/?)>""",
    re.I | re.ASCII,
)
# Backticks may be literal inside an HTML block. Only skip inert bare
# examples and type syntax here. Unknown elements require manual review.
# A heredoc word is not a safe delimiter if a later line can finish a tag.
HIDDEN_MARKUP = re.compile(
    r"<(?=[a-z/!?])(?!(?:/?(?:div|span|b|i|em|strong|code|file|in|out|"
    r"string|number|int|float|bool|map|[a-z])>|"
    r"[a-z]\w*,|[a-z]\w*<|[a-z][ \t]+extends[ \t]+[a-z]>|"
    r"(?<=<<)[a-z_]\w*$(?![^<>]*>)))",
    re.I | re.ASCII | re.M,
)
NESTED_FENCE = re.compile(r"^[ \t]*(?:`{3,}|~{3,}|\$\$)", re.M)
EXAMPLE_TAG = re.compile(r"</?[a-z][\w-]*>", re.I | re.ASCII)
MAIL = re.compile(r"<[\w.+-]+@[\w.-]+>", re.ASCII)
COMMENT = re.compile(r"<!--(?!-?>)(?:(?!--|<!--)[^\n])*-->")


RAW_START = re.compile(r"^[ \t]*(?:>[ \t]*|(?:[-*+]|\d+[.)])[ \t]+)*</?[A-Za-z][\w-]*(?=[ \t/>])", re.M)


def ambiguous_html(prefix):
    # Raw HTML continues through the next blank line. Markdown backticks,
    # fences and autolinks have no escaping power in that context. Check
    # before consuming any Markdown tokens, including list continuations.
    # Metadata closes at its delimiter, but its line is still raw HTML.
    # Do not interpret anything following it as a Markdown shortcut.
    suffix = re.compile(r"[^\n<]*<")
    for token in re.finditer(r"<[!?]", prefix):
        meta = COMMENT.match(prefix, token.start()) or METADATA.match(prefix, token.start())
        if meta and suffix.match(prefix, meta.end()):
            return True
    for paragraph in re.split(r"\n[ \t]*\n", prefix):
        if not (RAW_START.search(paragraph) or PRESENTATION.search(paragraph) or BREAK.search(paragraph)):
            continue
        # A fence after a raw block opener can become literal until a blank
        # line. Its apparent closer would then start a new block.
        opening = RAW_START.search(paragraph)
        fence = NESTED_FENCE.search(paragraph)
        if opening and fence and opening.start() < fence.start():
            return True
        for angle in re.finditer("<", paragraph):
            if not (PRESENTATION.match(paragraph, angle.start())
                    or BREAK.match(paragraph, angle.start())
                    or EXAMPLE_TAG.match(paragraph, angle.start())
                    or RAW_LINE.match(paragraph, angle.start())):
                return True
    return False


def inside_raw_block(prefix):
    if ambiguous_html(prefix):
        return True
    pos = 0
    stack = []
    details = 0
    while marker := PREFIX_TOKEN.search(prefix, pos):
        start = marker.start()
        if not stack:
            if fence := marker[1]:
                if fence == "$$" or (fence[0] == "`" and "`" in marker[0].split(fence, 1)[1]):
                    return True
                closing = re.compile(r"^ {0,3}" + fence[0] + "{%d,}[ \t]*$" % len(fence), re.M)
                end = closing.search(prefix, marker.end())
                if not end:
                    return True
                body = prefix[marker.end():end.start()]
                indent = marker.start(1) - start
                # Crossing a list boundary can turn a closer into an opener.
                if (len(end[0]) - len(end[0].lstrip(" ")) != indent
                        or any(line.strip() and not line.startswith(" " * indent)
                               for line in body.splitlines())):
                    return True
                # Only a document-initial fence has no earlier list or raw
                # block capable of changing which delimiter opens the example.
                if ((prefix[:start].strip() or not end[0].startswith(fence))
                        and (HIDDEN_MARKUP.search(body) or NESTED_FENCE.search(body))):
                    return True
                pos = end.end()
                continue
            if marker[0].startswith("`"):
                code = CODE.match(prefix, start)
                if code and not HIDDEN_MARKUP.search(code[1]):
                    pos = code.end()
                else:
                    pos = marker.end()
                continue
            if prefix.startswith("    ", prefix.rfind("\n", 0, start) + 1):
                example = EXAMPLE_TAG.match(prefix, start)
                if example and not HIDDEN_MARKUP.match(example[0]):
                    pos = example.end()
                    continue
            inline = (BREAK.match(prefix, start) or AUTOLINK.match(prefix, start)
                      or PRESENTATION.match(prefix, start) or COMMENT.match(prefix, start)
                      or MAIL.match(prefix, start))
            if inline:
                tag = inline[0].lower()
                if tag.startswith("<!--") and HIDDEN_MARKUP.search(tag, 4):
                    return True
                # An open HTML anchor can carry its destination across a
                # paragraph break. Only accept simple, locally closed anchors.
                if re.match(r"<a\b", tag) and re.search(r"\shref=", tag):
                    if not re.match(r"[^<`\\\n]*</a>", prefix[inline.end():], re.I | re.ASCII):
                        return True
                if tag.startswith("<details"):
                    if details or (start and prefix[start - 1] != "\n"):
                        return True
                    details = inline.end()
                elif tag == "</details>":
                    if not details or re.search(r"[`\\\n]", prefix[details:start]):
                        return True
                    details = 0
                pos = inline.end()
                continue
        # Accept only flush-left metadata and contiguous empty raw blocks.
        # List continuations, indented code and fences can turn a delimiter
        # into escaped text even when it looks balanced in the source.
        if stack:
            if prefix[pos:start] not in ("", "\n"):
                return True
        elif start and prefix[start - 1] != "\n":
            return True
        meta = METADATA.match(prefix, start)
        if not stack and meta:
            if re.search(r"\n[ \t]*\n", meta[0]):
                return True
            pos = meta.end()
        elif stack and prefix[start:start + len(stack[-1])].lower() == stack[-1]:
            pos = start + len(stack.pop())
        else:
            opening = RAW_LINE.match(prefix, start)
            if not opening or (stack and stack[-1] != "</template>"):
                return True
            stack.append("</" + opening[1].lower() + ">")
            pos = opening.end()
        if pos < len(prefix) and prefix[pos] not in "\n<":
            return True
    return bool(stack or details)


def visible_label(label):
    text = unescape(BREAK.sub(" ", label[0][1:-1]))
    return any(c.isalnum() and c not in "\u115f\u1160\u3164\uffa0\U00013441\U00013442" for c in text)


def credit_refs(block, *documents):
    """Recognize simple attribution prose, code and inline link destinations."""
    # Fence info strings, hidden columns and commented-out credits cannot
    # establish that readers can see the required references.
    if "$" in block or "~~~" in block or "```" in block or hidden_cells(block):
        return set()
    for doc in documents:
        # Match the same complete lines used by compare, never an alias prefix.
        before, matched, _ = ("\n" + doc + "\n").partition("\n" + block + "\n")
        if not matched or inside_raw_block(before):
            return set()
    # Inspect the full paragraph before skipping labels, titles or images.
    # Only simple breaks and automatic URLs may occur inside angle brackets.
    if HTML_TAG.search(AUTOLINK.sub(" ", BREAK.sub(" ", block))):
        return set()
    if "\\" in block or "]:" in block or any(
        unicodedata.category(c) == "Cf" or (unicodedata.category(c) == "Cc" and c not in "\n\r\t")
        for c in block
    ):
        return set()
    # Shortcut labels may be resolved by definitions anywhere in either
    # README. Only treat bare brackets as prose if that is impossible.
    definitions = any("]:" in doc for doc in documents)
    plain, i = [], 0
    while i < len(block):
        if block[i] == "`":
            code = re.compile(r"``([^`\r\n]+)``").match(block, i) or CODE.match(block, i)
            if not code or block.startswith("`", code.end()):
                return set()
            target = code[1].strip()
            i = code.end()
        elif block[i] == "<" and HTML_TAG.match(block, i):
            if br := BREAK.match(block, i):
                plain.append(" ")
                i = br.end()
                continue
            url = AUTOLINK.match(block, i)
            if not url:
                return set()
            target, i = None, url.end()
        elif block.startswith("![", i) or block.startswith("[![", i):
            outer = block[i] == "["
            image = IMAGE.match(block, i + int(outer))
            if not image:
                return set()
            target, i = None, image.end()
            if outer:
                link = LINK.match(block, i + 1) if block.startswith("](", i) else None
                if not link:
                    return set()
                target, i = link[1] or link[2], link.end()
                if target in CREDIT_TARGETS and not visible_label(LABEL.match(image[0], 1)):
                    return set()
        elif block[i] == "[":
            label = LABEL.match(block, i)
            # Interior line breaks are supported. A dangling line break
            # immediately before the closing bracket remains ambiguous.
            if not label or label[0].endswith(("\n]", "\r]")):
                return set()
            i = label.end()
            if not block.startswith("(", i):
                if definitions or block.startswith("[", i):
                    return set()
                plain.append(label[0])
                continue
            link = LINK.match(block, i)
            if not link:
                return set()
            target = link[1] or link[2]
            if target in CREDIT_TARGETS and not visible_label(label):
                return set()
            # A slash can join two inline references, never two bare paths.
            if (len(plain) >= 2 and plain[-1] == "/" and
                    plain[-2] in CREDIT_TARGETS and target in CREDIT_TARGETS):
                plain[-1] = " "
            i = link.end()
        elif block[i] == "]":
            return set()
        else:
            plain.append(block[i])
            i += 1
            continue
        # A barrier keeps surrounding text in one token without counting
        # text inside an unrelated link or code span as a reference.
        plain.append(target if target in CREDIT_TARGETS else "\x01")
    found = set()
    prose = unformat("".join(plain)).translate(str.maketrans("“”‘’", "\"\"''"))
    for token in TOKEN_SPLIT.split(prose):
        match = PLAIN_REF.fullmatch(token)
        if match:
            found.add(match[1].strip("<>"))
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
    license_out, notice_out, readme_out = [text(after, name) for name in ROOT_FILES]
    require(credit_refs(block, readme, readme_out) == CREDIT_TARGETS, "incomplete-attribution")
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
