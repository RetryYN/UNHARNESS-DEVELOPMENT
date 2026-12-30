"""Export one commit twice, then read the results back without using the exporter's own report."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

from snapshot import git_options, snapshot


def listing(git, options, sha):
    """Paths, modes and blob IDs as Git reports them, independent of the exporter's tree parser."""
    raw = subprocess.check_output(git + ["ls-tree", "-r", "-z", "--full-tree", sha], **options)
    files = {}
    for record in raw.split(b"\0")[:-1]:
        head, name = record.split(b"\t", 1)
        mode, _, oid = head.decode("ascii").split(" ")
        files[name.decode("utf-8")] = (mode, oid)
    return files


def source_state(git, options):
    """HEAD, index entries and visible changes. Read-only: optional locks are disabled."""
    digest = hashlib.sha256()
    for args in (["rev-parse", "HEAD"], ["ls-files", "--stage", "-z"],
                 ["status", "--porcelain=v2", "-z", "--untracked-files=all"]):
        digest.update(subprocess.check_output(git + args, **options) + b"\0")
    return digest.hexdigest()


def inspect(root, expected, posix=os.name == "posix"):
    """Return what is wrong on disk. A mode that the platform cannot hold is unverified, not correct."""
    problems, unverified, seen = [], 0, set()
    for folder, names, files in os.walk(root):
        for name in names + files:
            path = Path(folder, name)
            info = path.lstat()
            rel = path.relative_to(root).as_posix()
            if stat.S_ISDIR(info.st_mode):
                continue
            seen.add(rel)
            if rel not in expected:
                problems.append("extra")
                continue
            if not stat.S_ISREG(info.st_mode):
                problems.append("type")
                continue
            mode, oid = expected[rel]
            data = path.read_bytes()
            if hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest() != oid:
                problems.append("content")
            if not posix:
                unverified += 1
            elif stat.S_IMODE(info.st_mode) != int(mode, 8) & 0o777:
                problems.append("mode")
    problems += ["missing"] * len(expected.keys() - seen)
    return sorted(problems), unverified


def check(repo, sha, work):
    git, options = git_options(repo)
    before = source_state(git, options)
    expected = listing(git, options, sha)
    reports, problems = [], []
    for name in ("first", "second"):
        out = Path(work) / name
        reports.append(snapshot(repo, sha, out))
        found, unverified = inspect(out, expected)
        problems += found
    if reports[0] != reports[1]:
        problems.append("not-reproducible")
    if source_state(git, options) != before:
        problems.append("source-changed")
    return {**reports[0], "schema": "snapshot-check/v1", "problems": problems,
            "modes_unverified": unverified}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--expect", help="manifest_sha256 obtained on another platform")
    args = parser.parse_args()
    try:
        with tempfile.TemporaryDirectory() as work:
            result = check(args.repo, args.sha, work)
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError) as error:
        print("照合中止:", type(error).__name__, file=sys.stderr)
        return 1
    if args.expect is not None and result["manifest_sha256"] != args.expect:
        result["problems"].append("platforms-differ")
    print(json.dumps(result, sort_keys=True))
    return 1 if result["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
