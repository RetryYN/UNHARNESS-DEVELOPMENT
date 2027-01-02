"""Offline pre-publication checks for this text-only tree. Never echo suspect input."""
import argparse
import base64
import binascii
from collections import Counter
import hashlib
import html
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import unicodedata
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
MAX_BYTES = 8 * 1024 * 1024
TEXT = {".py", ".ts", ".mjs", ".cjs", ".cs", ".md", ".json", ".yaml", ".yml", ".html",
        ".rs", ".toml", ".txt", ".sql", ".feature", ".rego", ".patch"}
# Additional text formats are confined to the reviewed example entry points.
EXAMPLES = {
    "uncode/Uncode.jsx",
    "experiments/design_system/preview.jsx",
    "experiments/design_system/replay.sh",
    "experiments/design_system/sample/App.jsx",
    "experiments/design_system/sample/card.css",
    "experiments/design_system/sample/card.js",
    "experiments/design_system/sample/main.jsx",
    "experiments/design_system/sample/style.css",
    "experiments/design_system/sample/ui.jsx",
}
SPECIAL = EXAMPLES | {".gitignore", ".gitattributes", "third_party/vmodel/LICENSE",
           "third_party/vmodel/NOTICE", "experiments/snapshot/Cargo.lock",
           "experiments/resume/results.jsonl"}
PRIVATE = {".git", ".ssh", ".aws", ".claude", ".codex", ".agents", ".config", ".venv",
           "node_modules", "__pycache__", "target", "private", "work", "scratch", "reports",
           "coverage", ".vscode", ".idea", "credentials.json", "secrets.json", "auth.json",
           "cookies.json", "storage-state.json", "id_rsa", "id_ed25519", ".gitmodules"}
# These three selectors are literal inputs to the package and process-plan exercises.
SELECTORS = {"tools/test_identity_plan.py": {"npm" + chr(64) + "11"},
             "tools/test_process_plan.py": {"example" + chr(64) + "1"}}
ACTION = re.compile(r"actions/(?:checkout|setup-node)@[a-f0-9]{40}", re.ASCII)
HANDLE = re.compile(r"[\w./%+~-]{1,128}@[\w.-]+")
SPACED = re.compile(r"[\w.+%-][ \t]*(?:@|\[at\]|\(at\))[ \t]*[\w-]+(?:[ \t]*(?:\.|\[dot\]|\(dot\))[ \t]*[\w-]+)+", re.I)
HOME = re.compile(r"(?:(?i:[a-z]:[/\\]+(?:users|documents and settings)[/\\]+)|"
                  r"(?<![\w.-])/(?:home|Users)/)[\w.-]+[/\\]")
TOKENS = re.compile(
    r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|(?:AKIA|ASIA)[A-Z0-9]{16}"
    r"|(?:gh[pousr]_|github_pat_|glpat-|xox[baprs]-|sk-(?:proj-|ant-)?)[a-zA-Z0-9_-]{18,}"
    r"|AIza[\w-]{35}|npm_[a-zA-Z0-9]{30,}|eyJ[\w-]{8,}\.eyJ[\w-]{5,}\.[\w-]{8,}"
    r"|(?i:[a-z][a-z0-9+.-]{1,18}://[^\s/?#:@]+:[^\s/?#@]+@|bearer[ \t]+[\w._-]{16,})")
# The exact headers GitHub writes when it merges a pull request with a merge commit. The signature is
# not verified offline, so a local imitation passes too. No other address or commit is exempt.
HOSTED_MERGE = re.compile(
    r"(tree ([0-9a-f]{40})\nparent [0-9a-f]{40}\nparent ([0-9a-f]{40})\nauthor [^<>\n]+ <)"
    r"[0-9]+\+[A-Za-z0-9-]+" + chr(64) + r"users\.noreply\.github\.com"
    r"(> [0-9]+ [+-][0-9]{4}\ncommitter GitHub <)noreply" + chr(64) + r"github\.com"
    r"(?=> [0-9]+ [+-][0-9]{4}\ngpgsig -----BEGIN PGP SIGNATURE-----\n"
    r"(?: [^\n]*\n)+? -----END PGP SIGNATURE-----\n(?: \n)?\n)")
ESCAPE = re.compile(r"\\(?:x([0-9a-f]{2})|u(?:([0-9a-f]{4})|\{([0-9a-f]{1,6})\}))", re.I)


def normalized(value):
    def char(match):
        n = int(next(t for t in match.groups() if t is not None), 16)
        return chr(n) if n <= 0x10ffff else "\ufffd"

    for _ in range(5):
        decoded = unicodedata.normalize("NFKC", html.unescape(unquote(ESCAPE.sub(char, value))))
        decoded = re.sub("[\u200b-\u200f\u2060\ufeff]", "", decoded)
        if decoded == value:
            return decoded
        value = decoded
    raise ValueError("too many encoding layers")


ENCODED = re.compile(r"(?<![a-zA-Z0-9+/_-])[a-zA-Z0-9+/_-]{12,}={0,2}")


def encoded_address(text):
    """Inspect common Base64 text fields without printing or recursively expanding them."""
    for match in ENCODED.finditer(text):
        try:
            raw = base64.b64decode(match[0] + "===", altchars=b"-_")
        except binascii.Error:
            continue
        if b"\x40" in raw:
            # Ordinary identifiers can decode to random non-text bytes.
            try:
                value = raw.decode("utf8")
            except UnicodeError:
                continue
            if SPACED.search(value) or HANDLE.search(value):
                return True
    return False


def inspect_text(value, path=""):
    """Test the original as well as decoded text. Paths and headers get no selector exemptions."""
    issues = set()
    try:
        decoded = normalized(value)
    except ValueError:
        return {"encoding"}
    for text in (value,) if value == decoded else (value, decoded):
        if "\0" in value or text.startswith("version https://git-lfs.github.com/spec/"):
            issues.add("binary-or-pointer")
        if "mailto" + ":" in text.lower() or SPACED.search(text) or encoded_address(text):
            issues.add("address")
        for match in HANDLE.finditer(text):
            token = match[0]
            if token in SELECTORS.get(path, set()):
                continue
            if path in {".github/workflows/design.yml", ".github/workflows/pr-regression.yml"} and ACTION.fullmatch(token):
                continue
            issues.add("address")
        if HOME.search(text):
            issues.add("personal-path")
        if TOKENS.search(text):
            issues.add("credential")
    return issues


def regular(path):
    mode = path.lstat()
    return not (stat.S_ISLNK(mode.st_mode) or getattr(mode, "st_file_attributes", 0) &
                getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def private_part(part):
    return part in PRIVATE or part.startswith(".env") or part.endswith((".pem", ".key", ".sqlite", ".db", ".log"))


def snapshot(root):
    """Inspect ignored and untracked files too. A release tree must contain only source inputs."""
    issues = Counter()
    files = {}
    names = set()
    if not regular(root) or not root.is_dir():
        raise ValueError("invalid root")

    def visit(directory):
        for path in directory.iterdir():
            name = path.relative_to(root).as_posix()
            folded = unicodedata.normalize("NFKC", name).casefold()
            if not regular(path):
                issues["link"] += 1
                continue
            if name == ".git" and path.is_dir():
                continue
            if folded in names or "\\" in name or any(ord(c) < 32 for c in name):
                issues["path"] += 1
            names.add(folded)
            issues.update(inspect_text(name))
            part = folded.split("/")[-1]
            if private_part(part):
                issues["private-path"] += 1
                continue
            mode = path.lstat()
            if stat.S_ISDIR(mode.st_mode):
                visit(path)
            elif (not stat.S_ISREG(mode.st_mode) or mode.st_size > MAX_BYTES or
                  (name not in SPECIAL and path.suffix not in TEXT)):
                issues["unsupported"] += 1
            else:
                data = path.read_bytes()
                try:
                    issues.update(inspect_text(data.decode("utf-8-sig"), name))
                except UnicodeError:
                    issues["encoding"] += 1
                    continue
                files[name] = data

    visit(root)
    if not files:
        issues["empty"] += 1
    return files, issues


def local_git(root, *, push=False, tip_only=False):
    control = root / ".git"
    if not regular(control) or not (control.is_dir() or (push and control.is_file())):
        raise ValueError("ordinary checkout required")

    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
               GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")

    def git(*args, data=b""):
        return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=root,
                                       input=data, env=env, stderr=subprocess.DEVNULL)

    if Path(os.fsdecode(git("rev-parse", "--show-toplevel").rstrip())).resolve() != root.resolve():
        raise ValueError("wrong work tree")
    actual = Path(os.fsdecode(git("rev-parse", "--absolute-git-dir").rstrip())).resolve()
    if control.is_dir() and actual != control.resolve():
        raise ValueError("wrong local repository")
    common = Path(os.fsdecode(git("rev-parse", "--path-format=absolute", "--git-common-dir").rstrip()))
    if (not tip_only and git("rev-parse", "--is-shallow-repository").strip() != b"false"
            or (common / "info/grafts").exists() or "GIT_GRAFT_FILE" in env or "GIT_SHALLOW_FILE" in env):
        raise ValueError("incomplete or rewritten history")
    return git


def initial(root, files):
    """Verify the actual root commit, including both identities, the tree and all local refs."""
    git = local_git(root)
    if (git("for-each-ref", "--format=%(refname)").splitlines() != [b"refs/heads/main"] or
            git("symbolic-ref", "HEAD").strip() != b"refs/heads/main"):
        raise ValueError("unexpected ref or checkout")
    raw = git("cat-file", "commit", "HEAD").decode("utf8")
    identity = r"UNHARNESS <> [0-9]+ [+-][0-9]{4}"
    if not re.fullmatch(r"tree [a-f0-9]{40,64}\nauthor " + identity + r"\ncommitter " + identity,
                        raw.partition("\n\n")[0]) or inspect_text(raw):
        raise ValueError("unexpected history or identity")
    kind = git("rev-parse", "--show-object-format").decode().strip()
    if kind not in {"sha1", "sha256"}:
        raise ValueError("unknown Git object format")
    expected = {name: hashlib.new(kind, b"blob %d\0" % len(data) + data).hexdigest()
                for name, data in files.items()}
    actual = {}
    for entry in git("ls-tree", "-r", "-z", "HEAD").split(b"\0")[:-1]:
        info, name = entry.split(b"\t", 1)
        mode, obj, oid = info.split()
        if mode != b"100644" or obj != b"blob":
            raise ValueError("unexpected file mode")
        actual[name.decode("utf8")] = oid.decode("ascii")
    if expected != actual or git("diff", "--cached", "--no-ext-diff", "--name-only", "-z", "HEAD"):
        raise ValueError("checkout differs from initial commit")


def push_refs(stream, width):
    """Parse Git's pre-push input. A raw object ID need not have any local ref."""
    zero = "0" * width
    for line in stream:
        if len(line) > 65536 or not line.endswith(b"\n"):
            raise ValueError("malformed push")
        src, oid, dest, old = line[:-1].decode("utf8").split(" ")
        if (not src or not dest.startswith("refs/") or
                any(len(h) != width or not re.fullmatch("[0-9a-f]+", h) for h in (oid, old))):
            raise ValueError("invalid update")
        if oid == zero:
            if src != "(delete)" or old == zero:
                raise ValueError("ambiguous deletion")
            continue  # Permit removal of an existing ref, including one with a bad name.
        if src == "(delete)":
            raise ValueError("ambiguous source")
        yield oid, dest


def history(root, *, updates=None, tip=None):
    """Audit all local refs, exactly the outgoing objects, or a single submitted CI tip."""
    if updates is not None and tip is not None:
        raise ValueError("ambiguous scan")
    git = local_git(root, push=updates is not None, tip_only=tip is not None)
    issues = Counter()

    def metadata(kind, oid, roles):
        if int(git("cat-file", "-s", oid)) > MAX_BYTES:
            raise ValueError("large metadata")
        raw = git("cat-file", kind, oid).decode("utf8")
        hosted = HOSTED_MERGE.match(raw) if kind == "commit" else None
        # main accepts only a head that contains it, so the merge adds nothing to the reviewed tree.
        if hosted and git("rev-parse", "--verify", hosted[3] + "^{tree}").decode("ascii").strip() == hosted[2]:
            # Blank just these two addresses. Everything else is checked as usual.
            raw = hosted[1] + hosted[4] + raw[hosted.end():]
        headers = raw.partition("\n\n")[0].splitlines()
        for role in roles:
            fields = [line for line in headers if line.startswith(role + " ")]
            if len(fields) != 1 or not re.fullmatch(role + r" [^<>\n]+ <> \d+ [+-]\d{4}", fields[0]):
                issues["identity"] += 1
        issues.update(inspect_text(raw))
        return headers

    if updates is not None:
        algorithm = git("rev-parse", "--show-object-format").decode("ascii").strip()
        refs = push_refs(updates, {"sha1": 40, "sha256": 64}[algorithm])
    elif tip is not None:
        # A PR checkout points to a synthetic merge. Check the real submitted parent.
        if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", tip):
            raise ValueError("missing source commit")
        head = git("rev-parse", "HEAD").decode("ascii").strip()
        if tip != head and git("rev-parse", "--verify", "HEAD^2").decode("ascii").strip() != tip:
            raise ValueError("wrong source commit")
        refs = [(tip, "")]
    else:
        refs = (line.split(" ", 1) for line in
                git("for-each-ref", "--format=%(objectname) %(refname)").decode("utf8").splitlines())

    tips = set()
    for oid, name in refs:
        kind = git("cat-file", "-t", oid).decode("ascii").strip()
        issues.update(inspect_text(name))
        if name.startswith("refs/replace/"):
            raise ValueError("replacement ref")
        while kind == "tag":
            header = metadata(kind, oid, ("tagger",))
            oid = header[0].removeprefix("object ")
            if not re.fullmatch(r"[a-f0-9]{40,64}", oid):
                raise ValueError("invalid tag")
            kind = git("cat-file", "-t", oid).decode("ascii").strip()
        if kind != "commit":
            raise ValueError("non-commit ref")
        tips.add(oid)

    if tip is not None:
        commits = [tip]
    elif updates is not None:
        if not tips:
            return issues
        data = "".join(oid + "\n" for oid in sorted(tips)).encode("ascii")
        commits = git("rev-list", "--stdin", data=data).decode("ascii").splitlines()
        if not tips.issubset(commits):
            raise ValueError("missing source commits")
    else:
        commits = git("rev-list", "--all", "HEAD").decode("ascii").splitlines()

    seen = set()
    for commit in commits:
        metadata("commit", commit, ("author", "committer"))
        pending = []
        for entry in git("ls-tree", "-rlz", "--full-tree", commit).split(b"\0")[:-1]:
            info, raw_path = entry.split(b"\t", 1)
            mode, kind, oid, length = info.split()
            if kind != b"blob" or mode not in (b"100644", b"100755") or int(length) > MAX_BYTES:
                raise ValueError("unsupported history")
            key = (raw_path, oid)
            if key in seen:
                continue
            seen.add(key)
            name = raw_path.decode("utf8")
            folded = unicodedata.normalize("NFKC", name).casefold()
            if any(private_part(part) for part in folded.split("/")):
                issues["private-path"] += 1
            if name not in SPECIAL and Path(name).suffix not in TEXT:
                issues["unsupported"] += 1
            if "\\" in name or any(ord(c) < 32 for c in name):
                issues["path"] += 1
            issues.update(inspect_text(name))
            pending.append((oid, name, int(length)))
        # Read each unique path/blob only once. Bound each batch even on large histories.
        while pending:
            batch, size = [], 0
            while pending and size < MAX_BYTES:
                batch.append(pending.pop())
                size += batch[-1][2]
            stream = git("cat-file", "--batch", data=b"".join(oid + b"\n" for oid, _, _ in batch))
            offset = 0
            for oid, name, length in batch:
                header = oid + b" blob %d\n" % length
                if not stream.startswith(header, offset):
                    raise ValueError("missing object")
                offset += len(header)
                issues.update(inspect_text(stream[offset:offset + length].decode("utf-8-sig"), name))
                offset += length
                if stream[offset:offset + 1] != b"\n":
                    raise ValueError("incomplete object")
                offset += 1
            if offset != len(stream):
                raise ValueError("unexpected object")
    return issues


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--initial", action="store_true", help="require one parentless main commit with blank emails")
    mode.add_argument("--history", action="store_true", help="scan all reachable versions and identities")
    mode.add_argument("--pre-push", action="store_true", help="read outgoing Git updates on standard input")
    mode.add_argument("--ci-tip", action="store_true", help="inspect the checkout and its submitted commit only")
    args = parser.parse_args(argv)
    try:
        if args.pre_push:
            # The installed checker lives in Git's private hooks directory, outside the checkout.
            issues = history(Path.cwd(), updates=sys.stdin.buffer)
        else:
            files, issues = snapshot(ROOT)
            if args.history:
                issues.update(history(ROOT))
            if args.ci_tip:
                issues.update(history(ROOT, tip=os.environ.get("UNHARNESS_SUBMITTED_SHA", "")))
        if issues:
            print("Blocked:", ", ".join(f"{key}={issues[key]}" for key in sorted(issues)))
            return 1
        if args.initial:
            initial(ROOT, files)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        print("Blocked: incomplete scan or invalid repository state")
        return 1
    if args.pre_push:
        print("Checked outgoing history and destination names")
        return 0
    detail = " and the initial commit" if args.initial else " and reachable history" if args.history else ""
    print(f"Checked {len(files)} text files" + (" and submitted tip" if args.ci_tip else detail))
    return 0


if __name__ == "__main__":
    sys.exit(main())
