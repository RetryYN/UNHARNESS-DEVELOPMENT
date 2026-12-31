"""Append per-PR verdicts and prepare pr_check.py --evidence. No network access."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys


MD_DETECT = re.compile(r"\.md(?:$|[#.:/\\])", re.I)
SAFE_MD_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.md")
SHA256_RE = re.compile(r"[0-9a-f]{64}")

_HTML_ANCHOR_RE = re.compile(r"""<a\s+(?:id|name)=["']([^"']+)["']""", re.I)
_HTML_ANCHOR_ONLY_RE = re.compile(r"""^(?:\s*<a\s+[^>]*>(?:\s*</a>)?\s*)+$""", re.I)
_HEADING_RE = re.compile(r"^\s*(#{1,6})\s+(.+?)\s*#*$")
_H2_RE = re.compile(r"^\s*##(?:\s|$)")
_PREAMBLE_HEAD_RE = re.compile(r"\bhead\b[^0-9a-fA-F\n]{0,24}([0-9a-fA-F]{40})", re.I)
_PREAMBLE_PR_RE = re.compile(
    r"(?:^#\s*PR(?:\s+#?|\s*#)|対象\s*PR\s*[:：]\s*`?#?|\bPR(?:\s+#?|\s*#))([1-9][0-9]*)\b",
    re.I | re.M,
)
_PREAMBLE_VERDICT_RE = re.compile(
    r"(?:判定|\bverdict\b|\bdecision\b)[\s*:：]*\*{0,2}\s*(PASS|REJECT|RESOLVED|合格|差戻し|差し戻し|不合格|解消)",
    re.I,
)
_HEADING_VERDICT_RE = re.compile(r"^#[^\n]*\b(PASS|REJECT|RESOLVED)\b", re.I | re.M)
_EXPLICIT_FAMILY_LINE_RE = re.compile(
    r"(?:査読(?:者|系列)|reviewer|family)\s*[:：]\s*([^\n]+)",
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


def _parse_markdown_structure(lines):
    headings = []
    anchors = {}
    for idx, line in enumerate(lines):
        hm = _HEADING_RE.match(line)
        if hm:
            headings.append((idx, len(hm.group(1)), hm.group(2).strip()))
        for am in _HTML_ANCHOR_RE.finditer(line):
            key = am.group(1).strip().casefold()
            if key and key not in anchors:
                anchors[key] = idx
    return headings, anchors


def _resolve_section(lines, headings, anchors, frag):
    key = frag.strip().casefold()
    start_idx = None
    start_level = None
    if key in anchors:
        anchor_idx = anchors[key]
        hm_same = _HEADING_RE.match(lines[anchor_idx])
        if hm_same:
            start_idx = anchor_idx
            start_level = len(hm_same.group(1))
        else:
            # Find immediately following heading line (skipping blank / anchor-only lines).
            probe = anchor_idx + 1
            while probe < len(lines) and (not lines[probe].strip() or _HTML_ANCHOR_ONLY_RE.match(lines[probe])):
                probe += 1
            hm_next = _HEADING_RE.match(lines[probe]) if probe < len(lines) else None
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
    end_idx = len(lines)
    for idx, level, _ in headings:
        if idx <= start_idx:
            continue
        if start_level is None or level <= start_level:
            end_idx = idx
            break
    has_body = False
    for line in lines[start_idx + 1:end_idx]:
        stripped = line.strip()
        if not stripped:
            continue
        if _HTML_ANCHOR_ONLY_RE.match(line):
            continue
        has_body = True
        break
    if not has_body:
        raise ValueError("review markdown section missing or empty")
    return start_idx


def _extract_preamble(text):
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        if _H2_RE.match(line):
            return "\n".join(lines[:idx])
    return text


def _has_sha_token(text, sha):
    return bool(re.search(rf"(?<![0-9a-fA-F]){re.escape(sha)}(?![0-9a-fA-F])", text, re.I))


def _canonical_verdict(word):
    low = word.casefold()
    for kind, words in _VERDICT_WORDS.items():
        if low in words:
            return kind
    return None


def _check_markdown_metadata(row, text, has_sha):
    kind = row.get("kind")
    result = row.get("result")
    if kind == "writers":
        head = row.get("head")
        if not isinstance(head, str) or not _has_sha_token(text, head):
            raise ValueError("review markdown metadata mismatch")
        return
    if result == "withdrawn":
        return
    base = row.get("base")
    head = row.get("head")
    tree = row.get("tree")
    for sha in (base, head, tree):
        if not isinstance(sha, str) or not _has_sha_token(text, sha):
            raise ValueError("review markdown metadata mismatch")
    if not re.search(rf"(?:base|基準(?:版)?)[^0-9a-fA-F\n]{{0,24}}{re.escape(base)}", text, re.I):
        raise ValueError("review markdown metadata mismatch")
    if not re.search(
        rf"(?:(?:merge[d]?[\s-]*)?tree|予定ツリー|合流予定(?:の)?ツリー)[^0-9a-fA-F\n]{{0,24}}{re.escape(tree)}",
        text,
        re.I,
    ):
        raise ValueError("review markdown metadata mismatch")

    preamble = _extract_preamble(text)

    explicit_heads = [m.group(1).casefold() for m in _PREAMBLE_HEAD_RE.finditer(preamble)]
    if explicit_heads and any(h != head.casefold() for h in explicit_heads):
        raise ValueError("review markdown metadata mismatch")

    pr = row.get("pr")
    pr_str = str(pr)
    pr_matches = [m.group(1) for m in _PREAMBLE_PR_RE.finditer(preamble)]
    if pr_matches and pr_str not in pr_matches:
        raise ValueError("review markdown metadata mismatch")

    verdict_matches = [_canonical_verdict(m.group(1)) for m in _PREAMBLE_VERDICT_RE.finditer(preamble)]
    verdict_matches += [_canonical_verdict(m.group(1)) for m in _HEADING_VERDICT_RE.finditer(preamble)]
    verdict_matches = [v for v in verdict_matches if v is not None]
    if verdict_matches and result in _VERDICT_WORDS:
        if any(v != result for v in verdict_matches):
            raise ValueError("review markdown metadata mismatch")

    if not has_sha:
        return

    # Strict checks when source_sha256 is present.
    if not re.search(rf"(?:\bhead\b|対象(?:版)?)[^0-9a-fA-F\n]{{0,24}}{re.escape(head)}", text, re.I):
        raise ValueError("review markdown metadata mismatch")
    if not pr_matches or pr_str not in pr_matches:
        raise ValueError("review markdown metadata mismatch")
    if result not in _VERDICT_WORDS or not verdict_matches or any(v != result for v in verdict_matches):
        raise ValueError("review markdown metadata mismatch")

    fam = family(row.get("family"))
    fam_pat = _FAMILY_PATTERNS.get(fam, re.compile(rf"(?<!\w){re.escape(fam)}(?!\w)", re.I))
    if not fam_pat.search(preamble):
        raise ValueError("review markdown metadata mismatch")
    for lm in _EXPLICIT_FAMILY_LINE_RE.finditer(preamble):
        val = lm.group(1)
        for other_fam, other_pat in _FAMILY_PATTERNS.items():
            if other_fam != fam and other_pat.search(val):
                raise ValueError("review markdown metadata mismatch")


def _validate_row_markdown(row, root=None):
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

    section_refs = []
    source_clean = None
    if source_is_md:
        source_clean = source.strip()
        _check_safe_md_name(source_clean)
        if result != "withdrawn":
            for val in (comp, compo):
                if isinstance(val, str) and val.strip():
                    section_refs.append(_split_md_section(val, expected_name=source_clean))
            if (isinstance(comp, str) and comp.strip()) and (isinstance(compo, str) and compo.strip()):
                if section_refs[0][1].casefold() == section_refs[1][1].casefold():
                    raise ValueError("review markdown sections must be distinct")
    if result == "withdrawn" and any_section_md:
        for val in (comp, compo):
            if is_md_ref(val):
                _split_md_section(val, expected_name=None)

    if root is None or not source_is_md:
        return

    raw, text = _read_markdown_file(root, source_clean)
    if has_sha and hashlib.sha256(raw).hexdigest() != row["source_sha256"]:
        raise ValueError("review markdown hash mismatch")

    if result != "withdrawn" and section_refs:
        lines = text.splitlines()
        headings, anchors = _parse_markdown_structure(lines)
        starts = [_resolve_section(lines, headings, anchors, frag) for _, frag in section_refs]
        if len(starts) == 2 and starts[0] == starts[1]:
            raise ValueError("review markdown sections must be distinct")

    _check_markdown_metadata(row, text, has_sha)


def verify_journal_markdown(root, pr):
    if type(pr) is not int or pr <= 0:
        raise ValueError("invalid PR")
    path = Path(root) / f"{pr}.jsonl"
    if not path.is_file():
        return
    for line in path.read_bytes().splitlines(keepends=True):
        try:
            row = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            continue
        if not isinstance(row, dict) or encode(row) != line:
            continue
        if (is_md_ref(row.get("source")) or is_md_ref(row.get("component"))
                or is_md_ref(row.get("composition")) or "source_sha256" in row):
            _validate_row_markdown(row, root=root)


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


def append(root, pr, row):
    if not isinstance(row, dict) or type(row.get("pr")) is not int or row["pr"] != pr:
        raise ValueError("wrong PR")
    has_md = (is_md_ref(row.get("source")) or is_md_ref(row.get("component"))
              or is_md_ref(row.get("composition")) or "source_sha256" in row)
    if has_md:
        _validate_row_markdown(row, root=None)
        if row.get("result") != "withdrawn" and "source_sha256" not in row:
            raise ValueError("unhashed review markdown")
        _validate_row_markdown(row, root=root)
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
            _validate_row_markdown(r, root=root)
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
        _validate_row_markdown(r, root=root)
        records[key] = r, who, when, target
        if r["kind"] != "check" and r["result"] in ("pass", "reject"):
            latest[who] = max(when, latest.get(who, when))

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
