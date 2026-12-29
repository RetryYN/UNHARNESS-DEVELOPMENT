"""Preview or apply parallel feature edits from a common HEAD, without merging branches."""
import argparse
import difflib
import json
import re
import subprocess

import check_vmodel_docs as docs
import design_views as views
from check_vmodel_docs import ROOT, require


def git(*args, stdin=None):
    return subprocess.run(["git", *args], input=stdin, cwd=ROOT, stdout=subprocess.PIPE, check=True).stdout


def check_base(base):
    scope = ["docs/design/features/*.json", ":(glob)docs/design/*.json", "docs/design/index.md",
             "docs/vmodel/L*.md", "docs/vmodel/research.md", "docs/vmodel/traceability.yaml",
             *docs.MIRRORS]
    require(git("rev-parse", "HEAD").strip().decode() == base, "HEAD moved")
    # Ordinary status can hide local files or skip checking a tracked definition.
    tracked = git("ls-files", "-v", "-z", "--", *scope).split(b"\0")
    require(all(p.startswith(b"H ") for p in tracked if p), "unverified local design files")
    dirty = git("status", "--porcelain", "--untracked-files=all", "--ignored", "--", *scope)
    require(not dirty, "local design edits; use a clean integration worktree")


def project(sources):
    data = views.load()
    features = {f["id"]: f for f in data["changes"]}
    for path, text in sources.items():
        feature = json.loads(text, object_pairs_hook=views.unique)
        require(isinstance(feature, dict) and feature.get("id") == path.stem, f"{path} filename/ID mismatch")
        features[path.stem] = feature
    data["changes"] = sorted(features.values(), key=lambda f: int(f["id"][2:]))
    return docs.checked_design(data)[1]


def read_tip(base, ref):
    tip = git("rev-parse", "--verify", "--end-of-options", ref + "^{commit}").strip().decode()
    require(git("merge-base", base, tip).strip().decode() == base, f"{ref} does not extend HEAD")
    raw = git("diff", "--raw", "--no-renames", "--no-abbrev", "-z", base, tip, "--").split(b"\0")
    sources, others = {}, {}
    for meta, name in zip(raw[::2], raw[1::2]):
        old, new, _, oid, status = meta.decode().split()
        name = name.decode()
        require(status in ("A", "M") and new == "100644" and old in (":000000", ":100644"),
                f"{ref}: unsupported change to {name}")
        target = sources if re.fullmatch(r"docs/design/features/F-[0-9]{3,}\.json", name) else others
        target[ROOT / name] = git("cat-file", "blob", oid).decode()
    require(sources, f"{ref}: no feature changes")
    if others:
        # A table can share a file with hand-written material. Never discard either silently.
        expected = project(sources)
        for path, body in others.items():
            require(expected.get(path) == body, f"{ref}: separate manual or stale change to {path}")
    return tip, sources


def patch_for(changes):
    for path, text in sorted(changes.items()):
        name = path.relative_to(ROOT).as_posix()
        old = path.read_text(encoding="utf-8") if path.exists() else None
        if old == text:
            continue
        for line in difflib.unified_diff((old or "").splitlines(True), text.splitlines(True),
                                         "a/" + name if old is not None else "/dev/null", "b/" + name):
            yield line if line.endswith("\n") else line + "\n\\ No newline at end of file\n"


def combine(refs, write=False):
    base = git("rev-parse", "HEAD").strip().decode()
    check_base(base)
    require(not docs.stale_files(docs.build()[1]), "review stale generated tables in HEAD first")
    sources = {}
    for ref in refs:
        tip, changes = read_tip(base, ref)
        print(tip, *sorted(path.stem for path in changes))
        for path, body in changes.items():
            require(sources.setdefault(path, body) == body, f"conflicting edits to {path.stem}")
    patch = "".join(patch_for({**sources, **project(sources)})).encode()
    check_base(base)
    # Git checks the complete patch before applying any hunk. Leave the index and refs untouched.
    git("apply", "--whitespace=nowarn", *([] if write else ["--check"]), "-", stdin=patch)
    print("Applied" if write else "Preview only", "on", base)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("refs", nargs="+")
    parser.add_argument("--write", action="store_true", help="apply the validated patch to the worktree")
    args = parser.parse_args()
    try:
        combine(args.refs, args.write)
    except (ValueError, KeyError, TypeError, IndexError, OSError, RecursionError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"FAIL: {exc}\n")
