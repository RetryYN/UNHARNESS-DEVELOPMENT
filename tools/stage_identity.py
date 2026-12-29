"""Stage four identity manifests offline in a new directory. Never update a checkout or publish a Pack.

Only a successful command and its verified report identify a usable set. On failure
leave any partial directory untouched. Investigate and retry with a new name.
"""
import argparse
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import stat

from check_d4 import unique_object
import identity_plan as identity
from identity_plan import Hold, check, linked
from product_identity import settings
from snapshot import portable


def unlinked(path):
    check(not any(linked(p) for p in (path, *path.parents)), "link-in-path")


def destination(root, out):
    out = Path(out).absolute()
    portable(out.name)
    unlinked(out)
    parent = out.parent.resolve(strict=True)
    check(parent.is_dir(), "invalid-output-parent")
    check(root != parent and root not in parent.parents, "output-inside-input")
    for directory in (parent, *parent.parents):
        check(directory.name.casefold() != ".git" and not os.path.lexists(directory / ".git")
              and not ((directory / "HEAD").is_file() and (directory / "objects").is_dir()
                       and (directory / "refs").is_dir()), "output-inside-repository")
    check(not any(identity.key(p.name) == identity.key(out.name) for p in parent.iterdir()),
          "output-already-exists")
    return parent / out.name


def load_plan(path):
    path = Path(path)
    unlinked(path)
    check(path.is_file() and 0 < path.stat().st_size <= 1024 * 1024, "invalid-plan-file")
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object,
                      parse_constant=identity.invalid_number)


def canonical(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def write_new(path, data, directory_fd):
    # On POSIX bind creation to the open directory even if its pathname changes.
    target = path.name if directory_fd is not None else path
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    fd = os.open(target, flags, 0o600, dir_fd=directory_fd)
    with os.fdopen(fd, "wb") as stream:
        check(stream.write(data) == len(data), "short-write")


def stage(root, out, expected_plan):
    """Recompute every value and filename. The external plan is only a comparison."""
    root = Path(root)
    unlinked(root)
    root = root.resolve(strict=True)
    out = destination(root, out)
    proposal = identity.plan(root)
    check(proposal["state"] == "preview" and canonical(proposal) == canonical(expected_plan),
          "source-or-plan-mismatch")
    files, edits, outputs, inputs = identity.render_manifests(root)
    names = {settings()["project"], settings()["product"], identity.PACKAGE, identity.LOCK}
    check(inputs == proposal["input_sha256"] and files == proposal["files"]
          and edits == proposal["edits"] and set(outputs) == names
          and len(files) == 4, "render-mismatch")
    digests = {row["proposed_path"]: row["proposed_sha256"] for row in files}
    check(digests == {name: hashlib.sha256(data).hexdigest() for name, data in outputs.items()},
          "render-digest-mismatch")

    with ExitStack() as handles:
        directory_fd = None
        if os.open in os.supports_dir_fd and os.mkdir in os.supports_dir_fd:
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            parent_fd = os.open(out.parent, flags)
            handles.callback(os.close, parent_fd)
            os.mkdir(out.name, 0o700, dir_fd=parent_fd)
            directory_fd = os.open(out.name, flags, dir_fd=parent_fd)
            handles.callback(os.close, directory_fd)
            created = os.fstat(directory_fd)
        else:
            out.mkdir(mode=0o700)
            created = out.lstat()

        def verify_directory():
            unlinked(out)
            check(stat.S_ISDIR(created.st_mode) and os.path.samestat(created, out.lstat()),
                  "output-directory-changed")

        for name in sorted(names):
            verify_directory()
            write_new(out / name, outputs[name], directory_fd)
        verify_directory()
        check({p.name for p in out.iterdir()} == names, "unexpected-output")
        for name in sorted(names):
            check((out / name).lstat().st_nlink == 1 and identity.read(out, name) == outputs[name],
                  "output-mismatch")
        check(identity.plan(root) == proposal, "source-changed")
        verify_directory()

    return {"schema": "demoapp.identity-stage/v1", "state": "staged", "scope": "four-manifests-only",
            "target": proposal["target"], "counts": proposal["counts"], "files": files,
            "plan_sha256": hashlib.sha256(canonical(proposal)).hexdigest(),
            "verified": True, "pack_target": None, "published": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True, help="Exported source without .git")
    parser.add_argument("--plan", type=Path, required=True, help="Saved identity_plan.py proposal")
    parser.add_argument("--out", type=Path, required=True, help="New directory outside repositories")
    args = parser.parse_args()
    try:
        result = stage(args.root, args.out, load_plan(args.plan))
    except (OSError, ValueError, OverflowError, RecursionError) as exc:
        print(json.dumps({"state": "hold", "verified": False, "published": False,
                          "reason": str(exc) if isinstance(exc, Hold) else type(exc).__name__}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
