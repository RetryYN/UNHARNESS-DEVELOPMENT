"""Append per-PR verdicts and prepare pr_check.py --evidence. No network access."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys


MD_DETECT = re.compile(r"\.md(?=$|[^A-Za-z0-9_-])", re.I)
SAFE_MD_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.md")
SHA256_RE = re.compile(r"[0-9a-f]{64}")

_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})")
_INDENTED_RE = re.compile(r"^(?: {4}| {0,3}\t)")
_CODE_SPAN_RE = re.compile(r"(?<!`)(`+)(?!`).*?(?<!`)\1(?!`)")
_ESCAPED_RE = re.compile(r"\\[`<]")
# A line that starts an HTML block: a comment, a block-level tag, or one tag alone.
_HTML_BLOCK_RE = re.compile(
    r"^ {0,3}(?:<[!?]"
    r"|</?(?:address|article|aside|blockquote|body|caption|center|col|colgroup|dd|details|dialog|dir|div|dl|dt"
    r"|fieldset|figcaption|figure|footer|form|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|nav|ol"
    r"|optgroup|option|p|pre|script|section|source|style|summary|table|tbody|td|textarea|tfoot|th|thead|tr|track|ul)"
    r"(?=[ \t/>]|$)"
    r"|</?[A-Za-z][A-Za-z0-9-]*(?:[ \t][^<>]*)?/?>[ \t]*$)",
    re.I,
)
_HTML_ANCHOR_RE = re.compile(r"""<a\s+(?:id|name)=["']([^"']+)["']""", re.I)
_HTML_ANCHOR_ONLY_RE = re.compile(r"""^(?:\s*<a\s+[^>]*>(?:\s*</a>)?\s*)+$""", re.I)
_HR_RE = re.compile(r"^\s*(?:(?:\*\s*){3,}|(?:-\s*){3,}|(?:_\s*){3,})$")
_HEADING_RE = re.compile(r"^\s*(#{1,6})\s+(.+?)\s*#*$")
_H1_RE = re.compile(r"^\s*#\s+(.+?)\s*#*$")
_H2_RE = re.compile(r"^\s*##(?:\s|$)")
_PREV_PREFIX_RE = re.compile(
    r"^\s*(?:[-*]\s*)?\*{0,2}(?:前版|前回|以前|(?:previous|old|prior)\b)",
    re.I,
)

_EXPLICIT_PR_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?\*{0,2}(?:対象\s*)?PR\*{0,2}\s*[:：]\s*(.+)$",
    re.I,
)
_PR_NUMBER_RE = re.compile(r"\bPR\s*#?([1-9][0-9]*)(?!\d)", re.I)
_EXPLICIT_PR_VALUE_NUM_RE = re.compile(r"^\s*`?#?([1-9][0-9]*)(?!\d)")

_LABEL_PATTERNS = {
    "base": re.compile(r"^\s*(?:[-*]\s*)?`?\*{0,2}(?:base|基準(?:版)?)\*{0,2}`?\s*[:：]\s*(.+)$", re.I),
    "head": re.compile(r"^\s*(?:[-*]\s*)?`?\*{0,2}(?:head|対象(?:版)?)\*{0,2}`?\s*[:：]\s*(.+)$", re.I),
    "tree": re.compile(
        r"^\s*(?:[-*]\s*)?`?\*{0,2}(?:(?:merge[d]?[\s-]*)?tree|予定ツリー|合流予定(?:の)?ツリー)\*{0,2}`?\s*[:：]\s*(.+)$",
        re.I,
    ),
}
_SHA40_RE = re.compile(r"(?<![0-9a-fA-F])([0-9a-fA-F]{40})(?![0-9a-fA-F])")

_EXPLICIT_VERDICT_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?\*{0,2}(?:判定|verdict|decision|result)\*{0,2}\s*[:：]\s*(.+)$",
    re.I,
)
_VERDICT_TOKEN_RE = re.compile(
    r"(?<![A-Za-z])(PASS|REJECT|RESOLVED)(?![A-Za-z])|(合格|差戻し|差し戻し|不合格|解消)",
    re.I,
)
_EXPLICIT_FAMILY_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?\*{0,2}(?:査読系列|査読者|独立査読|family|reviewer)\*{0,2}\s*[:：]\s*(.+)$",
    re.I,
)

_VERDICT_WORDS = {
    "pass": ("pass", "合格"),
    "reject": ("reject", "差戻し", "差し戻し", "不合格"),
    "resolved": ("resolved", "解消"),
}

_FAMILY_PATTERNS = {
    "claude": re.compile(r"claude|anthropic", re.I),
    "codex": re.compile(r"codex|openai", re.I),
    "antigravity": re.compile(r"antigravity|\bag\b|gemini|ag\s*系列", re.I),
}


def is_md_ref(value):
    return isinstance(value, str) and bool(MD_DETECT.search(value.strip()))


def _slugify_heading(title):
    text = re.sub(r"[`*_~]", "", title.strip()).casefold()
    text = re.sub(r"[^\w\s-]", "", text)
    text = re.sub(r"\s+", "-", text.strip())
    return text


def _check_safe_md_name(name):
    if "#" in name or ".." in name or not SAFE_MD_NAME.fullmatch(name):
        raise ValueError("review markdown path escapes ledger")
    return name


def _split_md_section(value, expected_name=None):
    if not isinstance(value, str):
        raise ValueError("review markdown path escapes ledger")
    cleaned = value.strip()
    if cleaned.count("#") != 1:
        raise ValueError("review markdown path escapes ledger")
    fname, frag = cleaned.split("#", 1)
    _check_safe_md_name(fname)
    if expected_name is not None and fname != expected_name:
        raise ValueError("review markdown path escapes ledger")
    frag = frag.strip()
    if not frag:
        raise ValueError("review markdown section missing or empty")
    return fname, frag


def _read_markdown_file(root, name):
    try:
        root_real = Path(root).resolve(strict=True)
    except OSError:
        raise ValueError("missing review markdown") from None
    target = Path(root) / name
    if target.is_symlink() or getattr(target, "is_junction", lambda: False)():
        raise ValueError("review markdown symlink refused")
    try:
        st_link = os.lstat(target)
    except OSError:
        raise ValueError("missing review markdown") from None
    if not stat.S_ISREG(st_link.st_mode):
        raise ValueError("review markdown symlink refused")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags)
    except OSError:
        if target.is_symlink() or getattr(target, "is_junction", lambda: False)():
            raise ValueError("review markdown symlink refused") from None
        raise ValueError("missing review markdown") from None
    try:
        st_fd = os.fstat(fd)
        if (st_fd.st_dev, st_fd.st_ino) != (st_link.st_dev, st_link.st_ino) or not stat.S_ISREG(st_fd.st_mode):
            raise ValueError("review markdown symlink refused")
        chunks = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        raw = b"".join(chunks)
    finally:
        os.close(fd)
    try:
        resolved = target.resolve(strict=True)
    except OSError:
        raise ValueError("missing review markdown") from None
    if resolved.parent != root_real or resolved.name != name:
        raise ValueError("review markdown path escapes ledger")
    if not raw.strip():
        raise ValueError("empty review markdown")
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("invalid utf-8 in review markdown") from None
    return raw, decoded.removeprefix("\ufeff")


def _comment_open_after(line, in_comment):
    """Return whether an HTML comment is still open at the end of a line of an HTML block."""
    pos = 0
    while True:
        marker = "-->" if in_comment else "<!--"
        pos = line.find(marker, pos)
        if pos == -1:
            return in_comment
        pos += len(marker)
        in_comment = not in_comment


def _scan_code(lines):
    """Return the fence mask, fence delimiters, shown indented code and hidden fence lines.

    Two things are followed apart. HTML blocks decide where a fence can open: inside
    one, a fence marker is not a fence. A comment opened in an HTML block decides what
    is seen: it can stay open after its block, and then hides the fences that follow.
    A `<!--` in paragraph text or code cannot hide a fence, which ends the paragraph;
    a whole comment inside one paragraph can still supply the `-->` that ends a hiding one.
    """
    mask = [False] * len(lines)
    delimiters, shown, hidden = set(), set(), set()
    fence_char = None
    fence_len = 0
    fence_hidden = False
    comment_block = False  # An HTML block opened by a comment, ended by the first `-->`.
    raw = False  # Any other HTML block, ended by a blank line.
    comment_open = False
    inline_open = False  # A comment opened inside the current paragraph.
    block_start = True  # An indented line here starts or continues an indented code block.
    for idx, line in enumerate(lines):
        if not line.strip():
            raw = inline_open = False
        if fence_char is None:
            block = _HTML_BLOCK_RE.match(line)
            if block and not raw:
                if line.lstrip().startswith("<!--"):
                    comment_block = True
                elif not comment_block:
                    raw = True
            in_html = comment_block or raw
            indented_code = block_start and not in_html and bool(_INDENTED_RE.match(line))
            if indented_code and not comment_open and "<!--" in line:
                shown.add(idx)
            block_start = indented_code or not line.strip() or bool(_HEADING_RE.match(line))
            fm = None if in_html else _FENCE_OPEN_RE.match(line)
            if fm:
                fence_char = fm.group(1)[0]
                fence_len = len(fm.group(1))
                fence_hidden = comment_open
                mask[idx] = True
                delimiters.add(idx)
                inline_open = False
            elif in_html:
                comment_open = _comment_open_after(line, comment_open)
                if comment_block and "-->" in line:
                    comment_block, block_start = False, True
            elif comment_open and not indented_code:
                text = _CODE_SPAN_RE.sub("", _ESCAPED_RE.sub("", line))
                start = 0 if inline_open else text.find("<!--")
                if start != -1:
                    inline_open = text.find("-->", start) == -1
                    comment_open = inline_open
        else:
            mask[idx] = True
            stripped = line.lstrip(" \t")
            close_pat = rf"{re.escape(fence_char)}{{{fence_len},}}[ \t]*$"
            if re.match(close_pat, stripped):
                fence_char = None
                fence_len = 0
                block_start = True
                delimiters.add(idx)
        if mask[idx] and fence_hidden:
            hidden.add(idx)
    return mask, delimiters, shown, hidden


def _fenced_mask(lines):
    """Return a list of booleans where True means the line is inside (or is) a code fence."""
    return _scan_code(lines)[0]


def _strip_html_comments(lines, fenced=None):
    """Replace HTML comments outside code fences with spaces, preserving line count."""
    if fenced is None:
        fenced = _fenced_mask(lines)
    out = []
    in_comment = False
    for idx, line in enumerate(lines):
        if fenced[idx]:
            out.append(line)
            continue
        work = line
        parts = []
        while work:
            if in_comment:
                close_pos = work.find("-->")
                if close_pos == -1:
                    parts.append(" " * len(work))
                    work = ""
                else:
                    parts.append(" " * (close_pos + 3))
                    in_comment = False
                    work = work[close_pos + 3:]
            else:
                open_pos = work.find("<!--")
                if open_pos == -1:
                    parts.append(work)
                    work = ""
                else:
                    parts.append(work[:open_pos])
                    in_comment = True
                    work = work[open_pos + 4:]
                    parts.append(" " * 4)
        out.append("".join(parts))
    return out


def _parse_markdown_structure(lines, fenced=None):
    if fenced is None:
        fenced = _fenced_mask(lines)
    clean_lines = _strip_html_comments(lines, fenced)
    headings = []
    anchors = {}
    anchor_lines = set()
    for idx, line in enumerate(clean_lines):
        if fenced[idx]:
            continue
        hm = _HEADING_RE.match(line)
        if hm:
            headings.append((idx, len(hm.group(1)), hm.group(2).strip()))
        for am in _HTML_ANCHOR_RE.finditer(line):
            key = am.group(1).strip().casefold()
            if key and key not in anchors:
                anchors[key] = idx
            anchor_lines.add(idx)
    return headings, anchors, anchor_lines


def _has_substantive_body(lines, start_idx, end_idx, fenced):
    clean_lines = _strip_html_comments(lines, fenced)
    _, delimiters, shown, hidden = _scan_code(lines)
    for idx in range(start_idx + 1, end_idx):
        if idx in shown:
            return True
        if idx in hidden:
            continue
        line = clean_lines[idx]
        if fenced[idx]:
            # A fence delimiter itself is not substantive body text.
            if idx in delimiters:
                continue
            if line.strip():
                return True
            continue
        stripped = line.strip()
        if not stripped:
            continue
        if _HTML_ANCHOR_ONLY_RE.match(line):
            continue
        if _HR_RE.match(line):
            continue
        if _HEADING_RE.match(line):
            continue
        return True
    return False


def _resolve_section(lines, headings, anchors, anchor_lines, fenced, frag):
    clean_lines = _strip_html_comments(lines, fenced)
    key = frag.strip().casefold()
    start_idx = None
    start_level = None
    if key in anchors:
        anchor_idx = anchors[key]
        hm_same = _HEADING_RE.match(clean_lines[anchor_idx])
        if hm_same:
            start_idx = anchor_idx
            start_level = len(hm_same.group(1))
        else:
            # Find immediately following heading line (skipping blank / anchor-only lines outside fences).
            probe = anchor_idx + 1
            while probe < len(clean_lines) and not fenced[probe] and (
                not clean_lines[probe].strip() or _HTML_ANCHOR_ONLY_RE.match(clean_lines[probe])
            ):
                probe += 1
            hm_next = _HEADING_RE.match(clean_lines[probe]) if (probe < len(clean_lines) and not fenced[probe]) else None
            if hm_next:
                start_idx = probe
                start_level = len(hm_next.group(1))
            else:
                start_idx = anchor_idx
                start_level = None
    if start_idx is None:
        frag_slug = _slugify_heading(frag)
        for idx, level, title in headings:
            if title.casefold() == key or _slugify_heading(title) == frag_slug:
                start_idx = idx
                start_level = level
                break
    if start_idx is None:
        raise ValueError("review markdown section missing or empty")
    end_idx = len(clean_lines)
    if start_level is not None:
        for idx, level, _ in headings:
            if idx <= start_idx:
                continue
            if level <= start_level:
                end_idx = idx
                break
    else:
        heading_indices = {idx for idx, _, _ in headings}
        for idx in range(start_idx + 1, len(clean_lines)):
            if fenced[idx]:
                continue
            if idx in heading_indices or idx in anchor_lines:
                end_idx = idx
                break
    if not _has_substantive_body(lines, start_idx, end_idx, fenced):
        raise ValueError("review markdown section missing or empty")
    return start_idx, end_idx


def _extract_preamble_lines(text):
    lines = text.splitlines()
    fenced = _fenced_mask(lines)
    clean_lines = _strip_html_comments(lines, fenced)
    result = []
    for idx, line in enumerate(clean_lines):
        if fenced[idx]:
            continue
        if _H2_RE.match(line):
            break
        result.append(line)
    return result


def _has_sha_token(text, sha):
    return bool(re.search(rf"(?<![0-9a-fA-F]){re.escape(sha)}(?![0-9a-fA-F])", text, re.I))


def _canonical_verdict(word):
    low = word.casefold()
    for kind, words in _VERDICT_WORDS.items():
        if low in words:
            return kind
    return None


def _extract_families(value):
    # Prioritize text before parentheses so "Claude（Antigravity とは別系列）" resolves to {"claude"}.
    head = re.split(r"[（(]", value, maxsplit=1)[0].strip().strip("`*")
    if not head:
        head = value.strip().strip("`*")
    matched = [fam for fam, pat in _FAMILY_PATTERNS.items() if pat.search(head)]
    if matched:
        return matched
    try:
        return [family(head)]
    except ValueError:
        return []


def _extract_verdict_tokens(value, *, strip_parens=False):
    target = value
    if strip_parens:
        head = re.split(r"[（(]", value, maxsplit=1)[0].strip()
        if head and _VERDICT_TOKEN_RE.search(head):
            target = head
    found = []
    for vm in _VERDICT_TOKEN_RE.finditer(target):
        tok = vm.group(1) or vm.group(2)
        canon = _canonical_verdict(tok)
        if canon is not None:
            found.append(canon)
    return found


def is_objection(row):
    """True if row is a rejection or carries an unresolved non-low finding."""
    if row.get("result") == "reject":
        return True
    findings = row.get("findings")
    if isinstance(findings, list):
        for finding in findings:
            if not isinstance(finding, dict):
                continue
            sev = finding.get("severity")
            if (finding.get("state") != "resolved"
                    and isinstance(sev, str) and sev.strip().lower() != "low"):
                return True
    return False


def _markdown_policy(row, *, writing=False, withdrawn=False, matches_current=True):
    """Single policy returning (require_sha, check_format, check_file) for all paths."""
    check_file = True
    if row.get("kind") == "writers":
        return False, False, check_file
    if is_objection(row):
        return False, False, check_file
    if withdrawn or not matches_current or row.get("result") == "withdrawn":
        return False, False, check_file
    if row.get("result") in ("pass", "resolved"):
        return bool(writing), True, check_file
    return False, False, check_file


def _check_markdown_metadata(row, text, has_sha):
    result = row.get("result")
    preamble_lines = _extract_preamble_lines(text)
    active_lines = [line for line in preamble_lines if not _PREV_PREFIX_RE.match(line)]

    # 1. PR number from H1 title headings and explicit PR lines.
    pr = row.get("pr")
    pr_str = str(pr)
    pr_values = []
    for line in active_lines:
        hm = _H1_RE.match(line)
        if hm:
            pr_values.extend(m.group(1) for m in _PR_NUMBER_RE.finditer(hm.group(1)))
            continue
        pm = _EXPLICIT_PR_LINE_RE.match(line)
        if pm:
            pr_values.extend(m.group(1) for m in _EXPLICIT_PR_VALUE_NUM_RE.finditer(pm.group(1)))
    if pr_values and set(pr_values) != {pr_str}:
        raise ValueError("review markdown pr mismatch")
    if has_sha and not pr_values:
        raise ValueError("review markdown pr missing")

    # 2. base / head / tree from explicit labeled lines in preamble (and legacy whole-text presence).
    for field in ("base", "head", "tree"):
        expected = row.get(field)
        if not isinstance(expected, str):
            raise ValueError(f"review markdown {field} missing")
        exp_low = expected.casefold()
        found = []
        pat = _LABEL_PATTERNS[field]
        for line in active_lines:
            lm = pat.match(line)
            if lm:
                found.extend(m.group(1).casefold() for m in _SHA40_RE.finditer(lm.group(1)))
        if found and set(found) != {exp_low}:
            raise ValueError(f"review markdown {field} mismatch")
        if has_sha and not found:
            raise ValueError(f"review markdown {field} missing")
        if not _has_sha_token(text, expected):
            raise ValueError(f"review markdown {field} mismatch")

    # 3. Verdict / result from H1 title headings and explicit verdict lines.
    verdicts = []
    for line in active_lines:
        hm = _H1_RE.match(line)
        if hm:
            verdicts.extend(_extract_verdict_tokens(hm.group(1)))
            continue
        em = _EXPLICIT_VERDICT_LINE_RE.match(line)
        if em:
            verdicts.extend(_extract_verdict_tokens(em.group(1), strip_parens=True))
    if verdicts:
        if result not in _VERDICT_WORDS or set(verdicts) != {result}:
            raise ValueError("review markdown result mismatch")
    elif has_sha:
        raise ValueError("review markdown result missing")

    if not has_sha:
        return

    # 4. Reviewer family from explicit family lines (parenthetical notes ignored when evaluating primary name).
    fam = family(row.get("family"))
    found_families = []
    for line in active_lines:
        fm = _EXPLICIT_FAMILY_LINE_RE.match(line)
        if fm:
            found_families.extend(_extract_families(fm.group(1)))
    if not found_families:
        raise ValueError("review markdown family missing")
    if set(found_families) != {fam}:
        raise ValueError("review markdown family mismatch")


def _row_has_markdown(row):
    return (is_md_ref(row.get("source")) or is_md_ref(row.get("component"))
            or is_md_ref(row.get("composition")) or "source_sha256" in row)


def validate_markdown_row(row, root=None, *, writing=False, withdrawn=False, matches_current=True):
    has_sha = "source_sha256" in row
    source = row.get("source")
    comp = row.get("component")
    compo = row.get("composition")
    result = row.get("result")
    source_is_md = is_md_ref(source)
    any_section_md = is_md_ref(comp) or is_md_ref(compo)

    if not source_is_md and has_sha:
        raise ValueError("source_sha256 requires a markdown source")
    if result != "withdrawn" and any_section_md and not source_is_md:
        raise ValueError("section markdown requires markdown source")
    if has_sha:
        if not (isinstance(row["source_sha256"], str) and SHA256_RE.fullmatch(row["source_sha256"])):
            raise ValueError("invalid source_sha256")

    effective_require_sha, effective_check_format, check_file = _markdown_policy(
        row, writing=writing, withdrawn=withdrawn, matches_current=matches_current,
    )

    section_refs = []
    source_clean = None
    if source_is_md:
        source_clean = source.strip()
        _check_safe_md_name(source_clean)
        if effective_check_format:
            for val in (comp, compo):
                if isinstance(val, str) and val.strip():
                    section_refs.append(_split_md_section(val, expected_name=source_clean))
            if (isinstance(comp, str) and comp.strip()) and (isinstance(compo, str) and compo.strip()):
                if section_refs[0][1].casefold() == section_refs[1][1].casefold():
                    raise ValueError("review markdown sections must be distinct")
        elif result != "withdrawn":
            for val in (comp, compo):
                if is_md_ref(val):
                    _split_md_section(val, expected_name=source_clean)
    if result == "withdrawn" and any_section_md:
        for val in (comp, compo):
            if is_md_ref(val):
                _split_md_section(val, expected_name=None)

    if source_is_md and effective_require_sha and not has_sha:
        raise ValueError("unhashed review markdown")

    if root is None or not source_is_md or not check_file:
        return

    raw, text = _read_markdown_file(root, source_clean)
    if has_sha and hashlib.sha256(raw).hexdigest() != row["source_sha256"]:
        raise ValueError("review markdown hash mismatch")

    if not effective_check_format:
        return

    if section_refs:
        lines = text.splitlines()
        fenced = _fenced_mask(lines)
        headings, anchors, anchor_lines = _parse_markdown_structure(lines, fenced)
        ranges = [_resolve_section(lines, headings, anchors, anchor_lines, fenced, frag) for _, frag in section_refs]
        if len(ranges) == 2:
            (s1, e1), (s2, e2) = ranges
            if not (e1 <= s2 or e2 <= s1):
                raise ValueError("review markdown sections must be distinct")

    _check_markdown_metadata(row, text, has_sha)


def verify_journal_markdown(root, pr, current=None):
    if type(pr) is not int or pr <= 0:
        raise ValueError("invalid PR")
    path = Path(root) / f"{pr}.jsonl"
    if not path.is_file():
        return
    rows = []
    revoked = set()
    for line in path.read_bytes().splitlines(keepends=True):
        try:
            row = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(row, dict) or encode(row) != line:
            continue
        rows.append(row)
        if row.get("result") == "withdrawn" and row.get("verified") is True and isinstance(row.get("withdraws"), str):
            revoked.add(row["withdraws"])
    for row in rows:
        if not _row_has_markdown(row):
            continue
        is_withdrawn = row.get("result") == "withdrawn" or row.get("id") in revoked
        matches_current = True if current is None else (
            True if row.get("kind") == "writers"
            else (row.get("base"), row.get("head"), row.get("tree")) == current
        )
        validate_markdown_row(
            row, root=root, writing=False, withdrawn=is_withdrawn, matches_current=matches_current,
        )


@contextmanager
def journal(root, pr):
    if type(pr) is not int or pr <= 0:
        raise ValueError("invalid PR")
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    # Closing the sidecar releases the OS lock even on an exception or crash.
    with (root / f"{pr}.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        with (root / f"{pr}.jsonl").open("a+b") as stream:
            stream.seek(0)
            yield stream


def encode(row):
    return (json.dumps(row, sort_keys=True, allow_nan=False) + "\n").encode("ascii")


_STRICT_TS_RE = re.compile(
    r"\A([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(Z|([+-])([0-9]{2}):([0-9]{2}))\Z"
)


def _parse_strict_iso(value, field):
    if not isinstance(value, str):
        raise ValueError(f"invalid {field}")
    m = _STRICT_TS_RE.match(value)
    if not m:
        raise ValueError(f"invalid {field}")
    year, month, day, hour, minute, second = (int(m.group(i)) for i in range(1, 7))
    if m.group(7) == "Z":
        tz = timezone.utc
    else:
        sign = 1 if m.group(8) == "+" else -1
        th, tm = int(m.group(9)), int(m.group(10))
        if th > 23 or tm > 59:
            raise ValueError(f"invalid {field}")
        tz = timezone(timedelta(hours=th, minutes=tm) * sign)
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=tz).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise ValueError(f"invalid {field}") from None


def _validate_started_at(row):
    if not isinstance(row, dict):
        raise ValueError("invalid record")
    started = _parse_strict_iso(row["started_at"], "started_at")
    if "at" not in row:
        raise ValueError("missing at")
    decided = _parse_strict_iso(row["at"], "at")
    if started > decided:
        raise ValueError("started_at after at")
    return (decided - started).total_seconds()


def duration_seconds(row):
    """Elapsed seconds from started_at to at, or None when absent or invalid."""
    if not isinstance(row, dict) or "started_at" not in row or "at" not in row:
        return None
    try:
        return _validate_started_at(row)
    except ValueError:
        return None


def append(root, pr, row):
    if not isinstance(row, dict) or type(row.get("pr")) is not int or row["pr"] != pr:
        raise ValueError("wrong PR")
    if "started_at" in row:
        _validate_started_at(row)
    if _row_has_markdown(row):
        validate_markdown_row(row, root=None, writing=True)
        validate_markdown_row(row, root=root, writing=True)
    line = encode(row)
    with journal(root, pr) as stream:
        for old in stream:
            if not old.endswith(b"\n"):
                raise ValueError("torn journal")
            if line == old:
                return False
        stream.write(line)
        stream.flush()
        os.fsync(stream.fileno())
    return True


def version(base, head, tree):
    if not all(isinstance(s, str) and re.fullmatch("[0-9a-f]{40}", s) for s in (base, head, tree)):
        raise ValueError("expected full Git identifiers")
    return base, head, tree


def normalized(name):
    if not isinstance(name, str) or not name.strip():
        raise ValueError("missing name or reference")
    return name.strip().casefold()


FAMILIES = {
    "claude": "claude", "claude code": "claude", "anthropic claude": "claude",
    "codex": "codex", "openai codex": "codex", "codex cli": "codex",
    "ag": "antigravity", "antigravity": "antigravity", "google antigravity": "antigravity",
}


def family(name):
    key = normalized(name)
    return FAMILIES.get(key, key)  # Preserve unknown issuers for objections.


ABSENT = object()  # The caller named no writers. None is a value somebody wrote, and it is not usable.


def named(writers):
    """Families the caller named: empty if nothing was named, None if what was given cannot be used."""
    if writers is ABSENT:
        return set()
    if isinstance(writers, (list, tuple)) and writers and all(isinstance(n, str) and n.strip() for n in writers):
        return {family(n) for n in writers}
    return None


def authorship(declared, head, given):
    """Families that wrote this head, and whether that list is settled."""
    if given is None:
        return set(), False  # No journal record makes up for an unusable list.
    if not declared:
        return given, bool(given) and given <= FAMILIES.keys()
    rows = [(r, when) for r, when in declared.values() if r["head"] == head]
    # A withdrawal ends every declaration up to its time, so a duplicate cannot stand in.
    ended = max((when for r, when in rows if "withdraws" in r), default=None)
    live = [r for r, when in rows if "withdraws" not in r and (ended is None or when > ended)]
    lists = {frozenset(map(family, r["families"])) for r in live} | ({frozenset(given)} if given else set())
    names = set(given).union(*lists)
    complete = (bool(live) and len(lists) == 1 and bool(names) and names <= FAMILIES.keys()
                and all(r["verified"] and r["complete"] for r in live))
    return names, complete


def reconcile(lines, pr, current, given, *, as_of=None, root=None):
    records, latest, revoked, declared = {}, {}, set(), {}
    pending_validation = []
    withdrawn_ids = set()
    for line in lines:
        r = json.loads(line)
        if not isinstance(r, dict) or encode(r) != line or type(r["pr"]) is not int or r["pr"] != pr:
            raise ValueError("broken record")
        key = r["id"]
        normalized(key)
        normalized(r["source"])
        if key in records or key in declared or r["kind"] not in ("github", "external", "check", "writers"):
            raise ValueError("conflicting id or unknown channel")
        when = datetime.fromisoformat(r["at"])
        if when.tzinfo is None or type(r["verified"]) is not bool:
            raise ValueError("missing time zone or provenance")
        when = when.astimezone(timezone.utc)
        if as_of is not None and when > as_of:
            raise ValueError("future journal entry")
        if r["kind"] == "writers":
            version(r["head"], r["head"], r["head"])
            if "withdraws" not in r:
                if type(r["complete"]) is not bool or not isinstance(r["families"], list):
                    raise ValueError("invalid writers")
                for name in r["families"]:
                    normalized(name)
            else:
                if r.get("verified") is True and isinstance(r.get("withdraws"), str):
                    withdrawn_ids.add(r["withdraws"])
            pending_validation.append((r, True))
            declared[key] = r, when
            continue
        who = family(r["family"])
        for field in ("findings", "removals"):
            if field in r and not isinstance(r[field], list):
                raise ValueError("invalid list")
        for finding in r.get("findings", []):
            normalized(finding["severity"])
        for removal in r.get("removals", []):
            normalized(removal)
        if type(r["independent"]) is not bool:
            raise ValueError("missing time zone or provenance")
        target = version(r["base"], r["head"], r["tree"])
        if r["result"] not in ("pass", "reject", "withdrawn", "resolved") or ("withdraws" in r) != (r["result"] == "withdrawn"):
            raise ValueError("invalid decision")
        if r["result"] == "resolved":
            refs = r["resolves"]
            if (not isinstance(refs, list) or not refs or len(set(refs)) != len(refs)
                    or r["kind"] == "check" or r["independent"] or r.get("findings") or r.get("removals")):
                raise ValueError("a resolution only names prior rejections")
        elif "resolves" in r:
            raise ValueError("resolves requires a resolution")
        if r["result"] == "withdrawn" and r.get("verified") is True and isinstance(r.get("withdraws"), str):
            withdrawn_ids.add(r["withdraws"])
        pending_validation.append((r, target == current))
        records[key] = r, who, when, target
        if r["kind"] != "check" and r["result"] in ("pass", "reject"):
            latest[who] = max(when, latest.get(who, when))

    for r, matches_current in pending_validation:
        if _row_has_markdown(r):
            is_withdrawn = r.get("result") == "withdrawn" or r.get("id") in withdrawn_ids
            validate_markdown_row(
                r, root=root, writing=False, withdrawn=is_withdrawn, matches_current=matches_current,
            )

    for r, who, when, target in records.values():
        if r["result"] == "withdrawn":
            old, issuer, issued, original = records[r["withdraws"]]
            if (old["result"] not in ("pass", "resolved") or issuer != who or original != target
                    or old["kind"] != r["kind"] or issued >= when or not r["verified"]):
                raise ValueError("withdrawal does not match decision")
            revoked.add(old["id"])
        elif r["result"] == "resolved":
            for ref in r["resolves"]:
                old, issuer, issued, _ = records[ref]
                if (old["result"] != "reject" or issuer != who or issued >= when
                        or old["kind"] != r["kind"] or not old["verified"]):
                    raise ValueError("resolution does not match a verified prior rejection")

    for r, when in declared.values():
        if "withdraws" in r:
            old, issued = declared[r["withdraws"]]
            if "withdraws" in old or old["head"] != r["head"] or issued >= when or not r["verified"]:
                raise ValueError("withdrawal does not match writers")

    authors, complete = authorship(declared, current[1], given)
    usable = authors if complete else set()
    verdicts = []
    for r, who, when, target in records.values():
        if r["kind"] == "check":
            continue
        # A writer can confirm their own fixes, never approve the change.
        eligible = r["verified"] and current == target and r["id"] not in revoked
        approval = (r["result"] == "pass" and r["independent"] and complete
                    and who in FAMILIES and who not in usable and latest[who] == when)
        resolution = r["result"] == "resolved" and who in usable
        verified = r["verified"] if r["result"] == "reject" else eligible and (approval or resolution)
        verdicts.append(r | {"family": who, "verified": verified})
    return verdicts, authors, complete


def evidence(root, pr, base, head, tree, writers=ABSENT, *, as_of=None):
    """tree is None for a conflicted pull request: it matches no record, so only objections stay."""
    current = version(base, head, base if tree is None else tree)[:2] + (tree,)
    given = named(writers)
    with journal(root, pr) as stream:
        try:
            rows, authors, complete = reconcile(stream, pr, current, given, as_of=as_of, root=root)
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
            # pr_check treats this as unreadable for this PR alone.
            rows, authors, complete = [{"pr": pr}], given or set(), False
    return {"writers": {str(pr): {"families": sorted(authors), "complete": complete}},
            "verdicts": rows}


def export_all(root, report, writers):
    """One evidence file for every pull request in a pr_check.py --json report."""
    # A mistyped key would silently count as "nothing named", so the whole table is refused.
    if not isinstance(writers, dict) or not all(
            isinstance(key, str) and re.fullmatch("[1-9][0-9]*", key) for key in writers):
        raise ValueError("writers must be a JSON object keyed by PR number")
    pulls = report.get("pulls") if isinstance(report, dict) else None
    if not isinstance(pulls, list) or not all(
            isinstance(row, dict) and type(row.get("pr")) is int and row["pr"] > 0 for row in pulls
    ) or len({row["pr"] for row in pulls}) != len(pulls):
        raise ValueError("report needs a list of pulls, each with its own PR number")
    merged = {"writers": {}, "verdicts": []}
    for row in pulls:
        pr = row["pr"]
        try:
            base, head, tree = row["base"], row["head"], row["tree"]
            version(base, head, base if tree is None else tree)
        except (KeyError, ValueError):
            # Without its version nothing can be matched. Hold this pull request and no other.
            merged["writers"][str(pr)] = {"families": [], "complete": False}
            merged["verdicts"].append({"pr": pr})
            continue
        one = evidence(root, pr, base, head, tree, writers.get(str(pr), ABSENT))
        merged["writers"].update(one["writers"])
        merged["verdicts"] += one["verdicts"]
    return merged


def unique(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("duplicate JSON key")
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("pr", type=lambda value: value if value == "all" else int(value))
    commands = parser.add_subparsers(required=True, dest="command")
    commands.add_parser("append", help="read one decision from stdin")
    export = commands.add_parser("export")
    for arg in ("base", "head", "tree"):
        export.add_argument(arg)
    export.add_argument("--writer", action="append", help="repeat for ALL contributing families")
    every = commands.add_parser("export-report", help="with pr 'all': versions from pr_check.py --json")
    every.add_argument("report", type=Path)
    every.add_argument("--writers", type=Path, help='{"123": ["Codex"]}, ALL contributing families per PR')
    args = parser.parse_args()
    if (args.command == "export-report") != (args.pr == "all"):
        parser.error("use pr 'all' with export-report, and a number otherwise")
    if args.command == "export-report":
        def load(path):
            return json.loads(path.read_text("utf-8-sig"), object_pairs_hook=unique)
        try:
            writers = load(args.writers) if args.writers else {}
            print(json.dumps(export_all(args.directory, load(args.report), writers)))
        except ValueError as error:
            parser.error(str(error))
    elif args.command == "append":
        append(args.directory, args.pr, json.load(sys.stdin.buffer, object_pairs_hook=unique))
    else:
        print(json.dumps(evidence(args.directory, args.pr, args.base, args.head, args.tree,
                                  args.writer or ABSENT)))


if __name__ == "__main__":
    main()
