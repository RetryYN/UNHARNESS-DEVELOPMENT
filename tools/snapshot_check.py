"""Export one commit twice and measure the files on disk. The exporter's own report is only a claim to compare."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

from snapshot import entry_kind, git_options, require, snapshot


def listing(git, options, sha):
    """Paths, modes and blob IDs as Git reports them, independent of the exporter's tree parser."""
    raw = subprocess.check_output(git + ["ls-tree", "-r", "-z", "--full-tree", sha], **options)
    files = {}
    for record in raw.split(b"\0")[:-1]:
        head, name = record.split(b"\t", 1)
        mode, _, oid = head.decode("ascii").split(" ")
        require(mode in ("100644", "100755"), "通常のファイル以外が含まれています")
        files[name.decode("utf-8")] = (mode, oid)
    return files


def walk(root):
    """Yield every entry without following links. An unreadable directory raises instead of being skipped."""
    pending = [Path(root)]
    while pending:
        path = pending.pop()
        info = path.lstat()
        yield path, info
        if entry_kind(info) == "dir":
            pending += path.iterdir()


def source_state(git, options):
    """Every file and directory of the work tree and Git's storage, including ignored and untracked ones."""
    def locate(name):
        raw = subprocess.check_output(git + ["rev-parse", "--path-format=absolute", name], **options)
        return Path(os.fsdecode(raw.removesuffix(b"\n")))

    # The repository path follows -C. A bare repository is its own storage.
    roots = {Path(git[-1]), locate("--absolute-git-dir"), locate("--git-common-dir")}
    return {str(path): (info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
            for root in roots for path, info in walk(root)}


def _inspect_with_checked(root, expected, posix):
    """Measure the files on disk. A mode that the platform cannot hold is unverified, not correct."""
    folders = {parent.as_posix() for rel in expected for parent in Path(rel).parents}
    problems, records, size = [], {}, 0
    checked_modes = set()
    for path, info in walk(root):
        rel, found = path.relative_to(root).as_posix(), entry_kind(info)
        if rel not in (folders if found == "dir" else expected):
            problems.append("extra")
        elif found not in ("dir", "file"):
            problems.append("type")
        elif found == "file":
            mode, oid = expected[rel]
            data = path.read_bytes()
            if hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest() != oid:
                problems.append("content")
            if posix:
                checked_modes.add(rel)
                if stat.S_IMODE(info.st_mode) != int(mode, 8) & 0o777:
                    problems.append("mode")
            records[rel] = [rel, mode, hashlib.sha256(data).hexdigest()]
            size += len(data)
    problems += ["missing"] * len(expected.keys() - records.keys())
    lines = (json.dumps(records[rel], separators=(",", ":"), ensure_ascii=False) + "\n" for rel in sorted(records))
    return problems, dict(tracked_files=len(records), bytes=size,
                          executable_files=sum(mode == "100755" for _, mode, _ in records.values()),
                          manifest_sha256=hashlib.sha256("".join(lines).encode("utf-8")).hexdigest()), checked_modes


def inspect(root, expected, posix):
    """Measure the files on disk. A mode that the platform cannot hold is unverified, not correct."""
    problems, facts, _ = _inspect_with_checked(root, expected, posix)
    return problems, facts


def check(repo, sha, work):
    git, options = git_options(repo)
    posix = os.name == "posix"
    before = source_state(git, options)
    expected = listing(git, options, sha)
    tree = subprocess.check_output(git + ["rev-parse", "--verify", sha + "^{tree}"], **options).decode().strip()
    measured, problems, checked_sets = [], [], []
    for name in ("first", "second"):
        out = Path(work) / name
        claim = snapshot(repo, sha, out)
        found, facts, checked_modes = _inspect_with_checked(out, expected, posix)
        facts.update(source_sha=sha, tree_sha=tree)
        problems += found
        checked_sets.append(checked_modes)
        if claim != {"schema": "snapshot/v1", **facts}:
            problems.append("report")
        measured.append(facts)
    if measured[0] != measured[1]:
        problems.append("not-reproducible")
    if source_state(git, options) != before:
        problems.append("source-changed")
    if posix:
        checked_both = checked_sets[0] & checked_sets[1]
        unverified_paths = sorted(expected.keys() - checked_both)
        unverified = (
            [{"reason": "file mode could not be measured",
              "count": len(unverified_paths),
              "paths": unverified_paths}]
            if unverified_paths else []
        )
        env_diffs = []
        posix_modes_verified = bool(expected and not unverified_paths and "mode" not in problems)
    else:
        unverified_paths = sorted(expected)
        unverified = (
            [{"reason": "platform cannot represent POSIX mode bits",
              "count": len(unverified_paths),
              "paths": unverified_paths}]
            if unverified_paths else []
        )
        env_diffs = (
            [{"kind": "posix_mode_unsupported",
              "count": len(unverified_paths),
              "executable_count": sum(1 for rel in unverified_paths if expected[rel][0] == "100755"),
              "reason": "platform cannot represent POSIX mode bits"}]
            if unverified_paths else []
        )
        posix_modes_verified = False
    return dict(measured[0], schema="snapshot-check/v1", problems=sorted(problems),
                modes_unverified=len(unverified_paths),
                environment={"os_name": os.name, "posix_modes_verified": posix_modes_verified},
                unverified=unverified,
                environment_differences=env_diffs)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--expect", help="manifest_sha256 obtained on another platform")
    args = parser.parse_args(argv)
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
