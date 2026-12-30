"""Independent static check of deployment references. No network, execution or release verdict."""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import stat
from urllib.parse import unquote

# A line contributes at most one finding per category. Match tokens rather than a
# particular URL prefix: SSH, API, remote slugs and escaped generator text all count.
TOKENS = re.compile(
    r"(?<![a-z0-9_-])(?:"
    r"(?P<pack>demo_agent-harness-pack)|(?P<project>demo_agent-harness)|"
    r"(?P<canary>demo-agent-consumer-canary)|(?P<owner>example-source)|"
    r"(?P<temporary>demoapp-migration)|(?P<override>demo_agent_update_check_remote)"
    r")(?![a-z0-9_-])", re.IGNORECASE | re.ASCII)
CREDITS = re.compile(r"^(license|notice|copying|authors|copyright)(\.(txt|md|rst))?$")
SECRET = re.compile(
    r"^(?:\.env(?:\..*)?|\.npmrc|\.netrc|\.pypirc|\.?credentials\.json|settings\.local\.json"
    r"|id_(?:rsa|ed25519|ecdsa|dsa)(?:_sk)?"
    r"|.*\.(?:pem|key|p12|pfx|jks|keystore|sqlite[0-9]*(?:-(?:wal|shm|journal))?|db(?:-(?:wal|shm|journal))?|log))$"
)
SOURCE = {".ts", ".js", ".sh", ".cjs", ".mjs", ".ps1", ".cmd", ".py", ".tsx", ".bash"}
LINE_BREAK = re.compile(r"\r\n|\r|\n")
MAX_BYTES = 16 * 1024 * 1024


def file_role(path):
    parts = path.lower().split("/")
    name = parts[-1]
    dirs = set(parts[:-1])
    if CREDITS.fullmatch(name) or name == ".gitkeep":
        return None
    if ".demo-agent" in dirs and dirs & {"audit", "memory", "review", "evidence", "handover"}:
        return None
    if name == "package.json":
        return "manifest"
    if "workflows" in dirs or "actions" in dirs:
        return "workflow"
    if "templates" in dirs or "template" in name or name.startswith(("distribution", "consumer-ci-")):
        return "generator"
    if name in {"agents.md", "claude.md", "skill.md"} or dirs & {".claude", ".codex", "skills"}:
        return "instruction"
    if "fixtures" in dirs:
        return "fixture"
    if dirs & {"tests", "test", "__tests__"} or re.search(r"\.(?:spec|test)\.[cm]?[jt]sx?$", name):
        return None
    if "scripts" in dirs or "hooks" in dirs:
        return "script"
    if "cache" in dirs or "cache" in name:
        return "cache"
    if Path(name).suffix in SOURCE:
        return "runtime"
    if "docs" in dirs or name.endswith((".md", ".rst")):
        return None
    return "configuration"


def entries(directory):
    for item in sorted(directory.iterdir(), key=lambda p: p.name):
        mode = item.lstat().st_mode
        if item.name.casefold() == ".git" or item.is_symlink() or getattr(item, "is_junction", lambda: False)():
            raise ValueError("Use a clean export without Git metadata or links")
        if stat.S_ISDIR(mode):
            yield from entries(item)
        elif stat.S_ISREG(mode):
            yield item
        else:
            raise ValueError("Non-regular input")


def physical_lines(content):
    if not content:
        return []
    lines = LINE_BREAK.split(content)
    if lines[-1] == "":
        lines.pop()
    return lines


def decode_json_strings(line):
    # Scan forward once without backtracking so unclosed quotes stay linear.
    out, pos, end = [], 0, len(line)
    while True:
        start = line.find('"', pos)
        if start < 0:
            if pos < end:
                out.append(line[pos:])
            break
        k = start - 1
        while k >= pos and line[k] == "\\":
            k -= 1
        if (start - 1 - k) & 1:
            out.append(line[pos:start + 1])
            pos = start + 1
            continue
        if start > pos:
            out.append(line[pos:start])
        i, escaped = start + 1, False
        while i < end:
            ch = line[i]
            if ch == "\\":
                escaped = True
                i += 2
            elif ch == '"':
                break
            else:
                i += 1
        if i >= end:
            out.append(line[start:])
            break
        raw = line[start:i + 1]
        if escaped:
            try:
                value = json.loads(raw)
                out.append(f'"{value}"' if isinstance(value, str) else raw)
            except ValueError:
                out.append(raw)
        else:
            out.append(raw)
        pos = i + 1
    return "".join(out)


def is_json_value(text):
    stripped = text.lstrip()
    if not stripped or stripped[0] not in '{["':
        return False
    try:
        # Validate syntax without converting arbitrarily long integers.
        json.loads(text, parse_int=str)
        return True
    except (ValueError, RecursionError):
        return False


def match_tokens(text):
    if "%" in text:
        text = unquote(text)
    if "+" in text:
        text = re.sub(r"""['"`]\s*\+\s*['"`]""", "", text)
    return {m.lastgroup for m in TOKENS.finditer(text)}


def categories(line, json_document=False):
    # Decode JSON string escapes and URL encoding once, and join literal separators.
    if "\\" in line and '"' in line:
        decoded = decode_json_strings(line)
        if json_document or is_json_value(line):
            hits = match_tokens(decoded)
        elif decoded == line:
            hits = match_tokens(line)
        else:
            hits = match_tokens(line) | match_tokens(decoded)
    else:
        hits = match_tokens(line)
    if hits & {"pack", "project", "canary"}:
        hits.discard("owner")
    return sorted(hits)


def scan(root):
    root = Path(root)
    if not root.is_dir() or any(p.is_symlink() or getattr(p, "is_junction", lambda: False)()
                                for p in (root, *root.parents)):
        raise ValueError("Expected a regular directory")
    findings, unsupported, reasons = [], [], []
    files = manifests = skipped = 0
    for path in entries(root):
        rel = path.relative_to(root).as_posix()
        role = file_role(rel)
        if not role:
            skipped += 1
            continue
        if SECRET.fullmatch(path.name.lower()) or path.stat().st_size > MAX_BYTES:
            unsupported.append({"path": rel, "reason": "sensitive-or-oversize"})
            continue
        try:
            content = path.read_bytes().decode("utf-8-sig")
        except UnicodeDecodeError:
            unsupported.append({"path": rel, "reason": "non-utf8"})
            continue
        if ("\0" in content and path.suffix.lower() not in SOURCE
                or content.startswith("version https://git-lfs.github.com/spec/v1")):
            unsupported.append({"path": rel, "reason": "binary-or-lfs"})
            continue
        if role == "manifest":
            try:
                obj = json.loads(content)
                if not isinstance(obj, dict) or not isinstance(obj.get("name"), str) or not obj["name"]:
                    raise ValueError
                manifests += 1
            except (ValueError, RecursionError):
                unsupported.append({"path": rel, "reason": "invalid-manifest"})
        files += 1
        json_document = is_json_value(content)
        for line, text in enumerate(physical_lines(content), 1):
            for category in categories(text, json_document=json_document):
                findings.append({"path": rel, "line": line, "role": role, "category": category})
    if not manifests:
        reasons.append("no-valid-manifest")
    if unsupported:
        reasons.append("uninspected-input")
    if findings:
        reasons.append("legacy-or-temporary-reference")
    summary = {"by_role": dict(Counter(x["role"] for x in findings)),
               "by_category": dict(Counter(x["category"] for x in findings)),
               "hits": len(findings), "hit_files": len({x["path"] for x in findings}),
               "manifests": manifests, "out_of_scope": skipped}
    return {"schema": "destinations/v1", "scope": "static-references-only", "files": files,
            "state": "blocked" if findings else "review" if reasons else "no-static-hits",
            "summary": summary, "findings": findings, "unsupported": unsupported, "reasons": reasons}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = scan(args.root)
    except (ValueError, OSError, RecursionError) as error:
        result = {"state": "error", "reason": type(error).__name__}
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 2 if result["state"] == "error" else int(result["state"] != "no-static-hits")


if __name__ == "__main__":
    raise SystemExit(main())
