"""Read-only inventory of an exported tree. A classification is never release approval."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import stat
import unicodedata

from product_identity import SLUG as DEFAULT_TARGET, TRIAL_PATTERN

MAX_TEXT = 16 * 1024 * 1024
PRODUCT = r"demo[-_]agent[-_]harness"
MARKERS = re.compile(
    rf"(?<![a-z0-9])(?:(?P<pack>{PRODUCT}[-_]pack)|(?P<repository>{PRODUCT})"
    rf"|(?P<temporary>{TRIAL_PATTERN})"
    r"|(?P<organization>example[-_]source|example[- ]publisher)"
    r"|(?P<distribution>DEFAULT_PACK_REPO|PACK_REPOSITORY_URL|DEMO_AGENT_UPDATE_CHECK_REMOTE)"
    r"|(?P<environment>DEMO_AGENT_[a-z0-9_]+)"
    r"|(?P<identity>demo[-_]agent))(?![a-z0-9])"
    r"|(?-i:(?P<identifier>(?<![a-zA-Z0-9])demoAgent|DemoAgent)(?=[A-Z]|[^a-zA-Z]|$))"
    r"|(?P<unclassified>(?<![a-z0-9])(?:demo[-_ ]agent|demoagent(?![a-z])|example-source(?![a-z])))",
    re.I | re.ASCII,
)
ISSUE = re.compile(r"(?<![a-z0-9/#&])#([1-9][0-9]*)(?![a-z0-9])", re.I)
PROTECTED = re.compile(
    r"^(?:licen[cs]e|notice|copying|copyright|authors|patents|unlicense|third[-_]party[-_](?:notices|licenses?))"
    r"(?:[-_.](?:mit|apache(?:[-_.]2(?:\.0)?)?|bsd|gpl|lgpl|lesser))?(?:\.(?:txt|md|rst|html))?$", re.I)
LEGACY = re.compile(r"^(?:dev/)?\.demo-agent/(?:audit|cache|evidence|handover|memory|review|state)/")
PROGRAM = re.compile(r"\.(?:[cm]?[jt]sx?|py|sh|ps1)$")
CREDIT = re.compile(r"copyright\b|spdx-(?:license-identifier|filecopyrighttext):|©", re.I)
PRIVATE = re.compile(
    r"^(?:\.env(?:\..+)?|\.npmrc|\.netrc|\.pypirc|\.?credentials\.json|settings\.local\.json"
    r"|id_(?:rsa|ed25519(?:_sk)?|ecdsa(?:_sk)?|dsa)"
    r"|.+\.(?:pem|key|p12|pfx|jks|keystore|sqlite[0-9]*(?:-(?:wal|shm|journal))?|db(?:-(?:wal|shm|journal))?|log))$",
    re.I)
ARCHIVE = re.compile(r"\.(zip|tgz|gz|tar|bz2|xz|7z|jar|zst)$", re.I)
DELIVERY = re.compile(r"(?:^|/)(?:\.github/workflows/|distribution|update-check|release-upgrade|pack-repo)")
PATH_RULE = re.compile(rf"(?<![a-z0-9])(?:{PRODUCT}|demo[-_]agent)(?![a-z0-9])", re.I)
CHECKS = {
    "preserve": "compare-attribution",
    "replace": "inspect-package-and-network",
    "convert": "verify-identity-and-references",
    "exclude": "verify-absence",
    "review": "manual-classification",
}


def role_for(path):
    name = path.rsplit("/", 1)[-1]
    if PROTECTED.fullmatch(name):
        return "attribution"
    if LEGACY.match(path) and name != ".gitkeep":
        return "legacy-record"
    if PRIVATE.fullmatch(name) and name not in {".env.example", ".env.sample", ".env.template"}:
        return "private"
    if ARCHIVE.search(name):
        return "archive"
    if ".github/workflows/" in path:
        return "workflow"
    if path.startswith(("tests/", "test/", "dev/tests/", "dev/test/")) or ".test." in name or ".spec." in name:
        return "test"
    if "template" in path or "distribution" in name:
        return "generator"
    if name in {"agents.md", "claude.md"} or path.startswith((".claude/", ".codex/", "skills/", "product/parts/skills/")):
        return "instructions"
    if name.endswith((".md", ".rst", ".txt")):
        return "documentation"
    return "source"


def inspect_file(path, rel, unsupported):
    lower = rel.lower()
    role = role_for(lower)
    rows = []

    def add(line, column, kind, action):
        rows.append({"path": rel, "line": line, "column": column, "role": role,
                     "category": kind, "action": action, "check": CHECKS[action]})

    def match(text, line, offset=0, ambiguous=False):
        credit = role == "attribution" or (line and CREDIT.search(text))
        for marker in MARKERS.finditer(text):
            kind = marker.lastgroup
            if credit and role != "attribution" and kind in {"pack", "environment", "distribution"}:
                action = "review"
            elif ambiguous and not credit:
                action = "review"
            elif credit:
                action = "preserve"
            elif kind in {"unclassified", "temporary"}:
                action = "review"
            elif kind in {"pack", "distribution", "organization", "repository"}:
                action = "replace"
            else:
                action = "convert"
            add(line, offset + marker.start() + 1, "temporary-identity" if kind == "temporary" else kind, action)
        if line and role in {"instructions", "documentation", "generator"}:
            # Keep references from other fragments even when the name must be preserved.
            for part in re.finditer(r"[^\v\f\x1c-\x1e\x85\u2028\u2029]+", text):
                if CREDIT.search(part[0]):
                    continue
                for issue in ISSUE.finditer(part[0]):
                    add(line, offset + part.start() + issue.start() + 1, "issue-reference", "review")
                    rows[-1]["number"] = issue.group(1)

    if role == "legacy-record":
        # Old audit records, evidence and operator memory are never conversion inputs.
        add(0, 1, "legacy-record", "exclude")
    elif role == "private":
        add(0, 1, "private", "exclude")
        unsupported.append({"path": rel, "reason": "private-not-read"})
    else:
        if role == "attribution":
            add(0, 1, "attribution", "preserve")
        match(rel, 0)
        if role == "archive":
            unsupported.append({"path": rel, "reason": "archive-requires-separate-scan"})
        elif path.stat().st_size > MAX_TEXT:
            unsupported.append({"path": rel, "reason": "oversize"})
        else:
            raw = path.read_bytes()
            try:
                data = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                data = None
            if data is None or ("\0" in data and not PROGRAM.search(lower)):
                unsupported.append({"path": rel, "reason": "non-utf8-or-binary"})
            elif data.startswith("version https://git-lfs.github.com/spec/v1"):
                unsupported.append({"path": rel, "reason": "lfs-pointer"})
            else:
                # Only LF, CRLF and CR end a line. Splitting at U+2028 would detach a credit from its name.
                for line, text in enumerate(re.split(r"\r\n?|\n", data), 1):
                    # ECMAScript LS/PS end a line comment. Across that boundary
                    # neither convert a possible credit nor silently preserve code.
                    if (re.search(r"\.[cm]?[jt]sx?$", lower) and CREDIT.search(text)
                            and ("\u2028" in text or "\u2029" in text)):
                        for part in re.finditer(r"[^\u2028\u2029]+", text):
                            match(part[0], line, part.start(), ambiguous=True)
                    else:
                        match(text, line)
    if not rows and role in {"workflow", "instructions"} and not lower.endswith("/.gitkeep"):
        add(0, 1, "operational-file", "review")

    # One file has a single editor, including mixed update/identity code and its tests.
    delivery = DELIVERY.search(lower) or any(r["category"] in {"pack", "distribution"} for r in rows)
    for row in rows:
        row["owner"] = "#4" if row["action"] in {"preserve", "exclude", "review"} else (
            "#6" if delivery else "#5")
        if delivery and row["action"] == "convert":
            row["check"] = "verify-identity-and-package"
    return rows


def entries(directory):
    for path in sorted(directory.iterdir(), key=lambda p: p.name):
        mode = path.lstat().st_mode
        if path.name.casefold() == ".git" or path.is_symlink() or getattr(path, "is_junction", lambda: False)():
            raise ValueError("Git metadata or link in snapshot")
        if stat.S_ISDIR(mode):
            yield path, True
            yield from entries(path)
        elif stat.S_ISREG(mode):
            yield path, False
        else:
            raise ValueError("non-regular input")


def scan(root, target=DEFAULT_TARGET):
    """Return an inventory. Paths are relative, lines/columns one-based, 0 denotes a path."""
    root = Path(root)
    if any(p.is_symlink() or getattr(p, "is_junction", lambda: False)() for p in (root, *root.parents)):
        raise ValueError("linked input")
    if not root.is_dir():
        raise ValueError("snapshot directory required")
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", target) or MARKERS.search(target):
        raise ValueError("invalid target slug")
    findings, unsupported, collisions = [], [], []
    names = {}
    files = 0
    for item, directory in entries(root):
        rel = item.relative_to(root).as_posix()
        # Predict renamed paths, including conflicts between a directory and a file.
        for phase, name in (("input", rel), ("projected", PATH_RULE.sub(target, rel))):
            key = phase, unicodedata.normalize("NFC", name).casefold()
            other = names.setdefault(key, rel)
            if other != rel:
                collisions.append({"phase": phase, "paths": [other, rel]})
        if not directory:
            files += 1
            findings.extend(inspect_file(item, rel, unsupported))
    actions = Counter(r["action"] for r in findings)
    reasons = []
    if not (actions["convert"] + actions["replace"]):
        reasons.append("no-active-candidates")
    if actions["review"]:
        reasons.append("unresolved")
    if unsupported:
        reasons.append("unsupported")
    if collisions:
        reasons.append("collision")
    return {"schema": "demoapp.inventory/v1", "target": target, "files": files,
            "state": "review" if reasons else "classified", "reasons": reasons,
            "summary": {"actions": dict(actions), "categories": dict(Counter(r["category"] for r in findings)),
                        "owners": dict(Counter(r["owner"] for r in findings))},
            "findings": findings, "unsupported": unsupported, "collisions": collisions}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Git metadata-free snapshot")
    parser.add_argument("--target", default=DEFAULT_TARGET, help="slug for path collision projection")
    options = parser.parse_args()
    try:
        result = scan(options.root, options.target)
    except (OSError, ValueError, RecursionError) as exc:
        result = {"state": "error", "reason": str(exc) if isinstance(exc, ValueError) else type(exc).__name__}
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return {"classified": 0, "review": 1, "error": 2}[result["state"]]


if __name__ == "__main__":
    raise SystemExit(main())
