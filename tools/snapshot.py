"""Export an exact, tracked Git commit without checkout, filters or code execution."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import unicodedata


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def portable(name):
    """Reject non-portable components before joining them to the output path."""
    folded = unicodedata.normalize("NFC", name.casefold())
    stem = folded.split(".", 1)[0].rstrip(" ")
    require(name and not name.endswith((" ", ".")) and not re.search(r'[\x00-\x1f<>:"/\\|?*]', name)
            and folded not in (".git", "git~1")
            and not re.fullmatch(r"con|prn|aux|nul|conin\$|conout\$|(?:lpt|com)[0-9¹²³]", stem),
            "移植先で安全に使用できないパスです")
    return folded


class OutputOverlap(ValueError):
    """A protected path is not isolated from the repository."""


def entry_kind(info):
    """A Windows junction reports itself as a directory, so test the reparse attribute first."""
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        return "link"
    return "dir" if stat.S_ISDIR(info.st_mode) else "file" if stat.S_ISREG(info.st_mode) else "other"


def environment_info():
    """Describe platform capabilities relevant to snapshot export and parity."""
    return {
        "os_name": os.name,
        "platform": sys.platform,
        "posix_modes_supported": os.name == "posix",
    }


def git_options(repo, out=None):
    repo = Path(repo).resolve(strict=True)
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_NO_LAZY_FETCH="1",
               GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL="", GIT_OPTIONAL_LOCKS="0",
               GIT_TERMINAL_PROMPT="0")
    git = ["git", "--no-pager", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull,
           "-C", str(repo)]
    options = dict(env=env, stderr=subprocess.DEVNULL)

    # One process reads an ordinary worktree. A bare repository or a line break in a path needs one per value.
    names = ("--is-bare-repository", "--absolute-git-dir", "--git-common-dir", "--show-toplevel")
    found = subprocess.run(git + ["rev-parse", "--path-format=absolute", *names], stdout=subprocess.PIPE, **options)
    lines = found.stdout.split(b"\n")
    known = dict(zip(names, lines)) if found.returncode == 0 and len(lines) == len(names) + 1 else {}

    def query(arg):
        if arg in known:
            return os.fsdecode(known[arg])
        value = subprocess.check_output(git + ["rev-parse", "--path-format=absolute", arg], **options)
        return os.fsdecode(value.removesuffix(b"\n"))

    git_dir = Path(query("--absolute-git-dir")).resolve(strict=True)
    common = Path(query("--git-common-dir")).resolve(strict=True)
    root = git_dir if query("--is-bare-repository") == "true" else Path(query("--show-toplevel"))
    require(root.samefile(repo), "--repo にはリポジトリのルートを指定してください")
    if out is not None:
        protected = [repo, git_dir, common]
        paths = subprocess.check_output(git + ["worktree", "list", "--porcelain", "-z"], **options)
        for field in paths.split(b"\0"):
            if field.startswith(b"worktree "):
                protected.append(Path(os.fsdecode(field[9:])).resolve())
        if any(p == out or p in out.parents or out in p.parents for p in protected):
            raise OutputOverlap("入力と出力が重なっています")
    return git, options


class Objects:
    """Query by full object ID and check the actual bytes against the Git object ID."""

    def __init__(self, process):
        self.process = process

    def chunks(self, oid, kind):
        self.process.stdin.write(oid.encode() + b"\n")
        self.process.stdin.flush()
        header = self.process.stdout.readline().split()
        require(len(header) == 3 and header[:2] == [oid.encode(), kind],
                "指定のオブジェクトが存在しないか種類が異なります")
        remaining = int(header[2])
        digest = hashlib.sha1(kind + b" " + header[2] + b"\0", usedforsecurity=False)
        while remaining > 0:
            chunk = self.process.stdout.read(min(remaining, 1024 * 1024))
            require(chunk, "Gitオブジェクトの読み取りが中断されました")
            digest.update(chunk)
            remaining -= len(chunk)
            yield chunk
        require(self.process.stdout.read(1) == b"\n" and digest.hexdigest() == oid,
                "Gitオブジェクトの照合に失敗しました")

    def tree(self, oid, prefix=()):
        data = b"".join(self.chunks(oid, b"tree"))
        seen = set()
        pos = 0
        while pos < len(data):
            end = data.index(b"\0", pos)
            mode, name = data[pos:end].decode("utf-8").split(" ", 1)
            key = portable(name)
            require(key not in seen, "大文字小文字・Unicodeの正規化でパスが衝突します")
            seen.add(key)
            child = data[end + 1:end + 21].hex()
            require(len(child) == 40, "Gitツリーが不完全です")
            pos = end + 21
            path = (*prefix, name)
            if mode == "40000":
                yield from self.tree(child, path)
            else:
                require(mode in ("100644", "100755"), "リンク、サブモジュール、未対応モードがあります")
                yield "/".join(path), mode, child


def export_blobs(objects, files, out, *, collect_entries=False):
    digest = hashlib.sha256()
    total = 0
    entries = [] if collect_entries else None
    out.mkdir(mode=0o700)  # Exclusive creation. Never clean up a pre-existing target.
    try:
        for rel, mode, oid in sorted(files):
            path = out / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            content = hashlib.sha256()
            with path.open("xb") as stream:
                for chunk in objects.chunks(oid, b"blob"):
                    stream.write(chunk)
                    content.update(chunk)
                    total += len(chunk)
            permissions = int(mode, 8) & 0o777
            path.chmod(permissions)
            if os.name == "posix":
                require(stat.S_IMODE(path.stat().st_mode) == permissions, "実行属性の照合に失敗しました")
            written = hashlib.sha256()
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    written.update(block)
            require(written.digest() == content.digest(), "出力したファイルが入力と一致しません")
            sha256_hex = content.hexdigest()
            record = json.dumps([rel, mode, sha256_hex], separators=(",", ":"), ensure_ascii=False)
            digest.update(record.encode("utf-8") + b"\n")
            if entries is not None:
                entries.append((rel, mode, sha256_hex))
        summary = {"tracked_files": len(files), "executable_files": sum(m == "100755" for _, m, _ in files),
                   "bytes": total, "manifest_sha256": digest.hexdigest()}
        return (summary, entries) if collect_entries else summary
    except BaseException:
        shutil.rmtree(out)
        raise


def verify_exported_attributes(entries, out, posix=None):
    """Compare exported disk entries against expected Git modes and SHA-256 digests."""
    if posix is None:
        posix = os.name == "posix"
    root = Path(out)
    expected_map = {rel: (git_mode, sha256) for rel, git_mode, sha256 in sorted(entries)}
    expected_dirs = {parent.as_posix() for rel in expected_map for parent in Path(rel).parents}
    files, problems = [], []
    unverified_by_reason = {}
    modes_checked = 0

    def record_unverified(reason, rel):
        unverified_by_reason.setdefault(reason, []).append(rel)

    bad_parents = {}
    root_exists = os.path.lexists(root)
    if root_exists:
        pending = [root]
        while pending:
            current = pending.pop()
            info = current.lstat()
            rel = current.relative_to(root).as_posix()
            found = entry_kind(info)
            if rel in expected_dirs:
                if found == "dir":
                    pending.extend(current.iterdir())
                else:
                    bad_parents[rel] = found
            elif rel not in expected_map:
                problems.append("extra")
    for rel, (git_mode, expected_sha256) in expected_map.items():
        if not root_exists:
            problems.append("missing")
            record_unverified("output root does not exist", rel)
            files.append({
                "path": rel, "git_mode": git_mode, "sha256": expected_sha256,
                "size": None, "observed_kind": "missing", "observed_mode": None,
                "content_verified": False, "mode_status": "unverified",
            })
            continue
        replaced_parent = next((bad_parents[p.as_posix()] for p in Path(rel).parents
                                if p.as_posix() in bad_parents), None)
        if replaced_parent is not None:
            problems.append("type")
            record_unverified(f"parent directory replaced by {replaced_parent}", rel)
            files.append({
                "path": rel, "git_mode": git_mode, "sha256": expected_sha256,
                "size": None, "observed_kind": replaced_parent, "observed_mode": None,
                "content_verified": False, "mode_status": "unverified",
            })
            continue
        path = root / rel
        if not os.path.lexists(path):
            problems.append("missing")
            record_unverified("file missing", rel)
            files.append({
                "path": rel, "git_mode": git_mode, "sha256": expected_sha256,
                "size": None, "observed_kind": "missing", "observed_mode": None,
                "content_verified": False, "mode_status": "unverified",
            })
            continue
        info = path.lstat()
        observed_kind = entry_kind(info)
        observed_mode = f"0o{stat.S_IMODE(info.st_mode):03o}"
        if observed_kind != "file":
            problems.append("type")
            record_unverified(f"entry is {observed_kind}, not a regular file", rel)
            files.append({
                "path": rel, "git_mode": git_mode, "sha256": expected_sha256,
                "size": info.st_size, "observed_kind": observed_kind,
                "observed_mode": observed_mode, "content_verified": False,
                "mode_status": "unverified",
            })
            continue
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        content_ok = digest.hexdigest() == expected_sha256
        if not content_ok:
            problems.append("content")
        expected_perm = int(git_mode, 8) & 0o777
        if posix:
            modes_checked += 1
            if stat.S_IMODE(info.st_mode) == expected_perm:
                mode_status = "verified"
            else:
                mode_status = "mismatch"
                problems.append("mode")
        else:
            mode_status = "unverified"
            record_unverified("platform cannot represent POSIX mode bits", rel)
        files.append({
            "path": rel, "git_mode": git_mode, "sha256": expected_sha256,
            "size": info.st_size, "observed_kind": observed_kind,
            "observed_mode": observed_mode, "content_verified": content_ok,
            "mode_status": mode_status,
        })
    unverified = [
        {"reason": reason, "count": len(paths), "paths": sorted(paths)}
        for reason, paths in sorted(unverified_by_reason.items())
    ]
    env_diffs = []
    if not posix:
        unsupported_paths = unverified_by_reason.get("platform cannot represent POSIX mode bits", [])
        if unsupported_paths:
            env_diffs.append({
                "kind": "posix_mode_unsupported",
                "count": len(unsupported_paths),
                "executable_count": sum(1 for rel in unsupported_paths if expected_map[rel][0] == "100755"),
                "reason": "platform cannot represent POSIX mode bits",
            })
    return {
        "schema": "snapshot-manifest/v1",
        "environment": environment_info(),
        "posix_modes_verified": bool(
            posix and expected_map and modes_checked == len(expected_map)
            and "mode" not in problems and not unverified
        ),
        "files": files,
        "unverified": unverified,
        "environment_differences": env_diffs,
        "problems": sorted(problems),
    }


def _export(repo, sha, out, *, collect_entries=False):
    require(re.fullmatch(r"[0-9a-f]{40}", sha), "入力元の40桁のコミットSHAを指定してください")
    repo = Path(repo).resolve(strict=True)
    out = Path(out)
    require(out.name not in ("", ".", ".."), "出力先には新しいディレクトリを指定してください")
    portable(out.name)
    out = out.parent.resolve(strict=True) / out.name
    require(not os.path.lexists(out), "既存の出力先は使用できません")
    git, options = git_options(repo, out)
    with subprocess.Popen(git + ["cat-file", "--batch"], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, **options) as process:
        objects = Objects(process)
        commit = b"".join(objects.chunks(sha, b"commit"))
        match = re.match(rb"tree ([0-9a-f]{40})\n", commit)
        require(match, "コミットのツリーが不正です")
        tree = match[1].decode()
        files = list(objects.tree(tree))
        require(files, "追跡ファイルがありません")
        exported = export_blobs(objects, files, out, collect_entries=collect_entries)
    if collect_entries:
        summary, entries = exported
        return {"schema": "snapshot/v1", "source_sha": sha, "tree_sha": tree, **summary}, entries
    return {"schema": "snapshot/v1", "source_sha": sha, "tree_sha": tree, **exported}


def snapshot(repo, sha, out):
    return _export(repo, sha, out, collect_entries=False)


def snapshot_with_manifest(repo, sha, out):
    """Export a commit and return (snapshot/v1 summary, snapshot-manifest/v1 manifest)."""
    summary, entries = _export(repo, sha, out, collect_entries=True)
    manifest = verify_exported_attributes(entries, out)
    manifest["source_sha"] = summary["source_sha"]
    manifest["tree_sha"] = summary["tree_sha"]
    manifest["manifest_sha256"] = summary["manifest_sha256"]
    return summary, manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, help="optional path to write a new snapshot-manifest/v1 JSON")
    args = parser.parse_args()
    try:
        if args.manifest is not None:
            out_check = args.out.resolve(strict=False)
            man_check = args.manifest.resolve(strict=False)
            require(not (man_check == out_check or out_check in man_check.parents
                         or man_check in out_check.parents),
                    "出力先とマニフェスト出力先が重なっています")
            manifest_path = args.manifest
            require(manifest_path.name not in ("", ".", ".."), "マニフェスト出力先には新しいファイルを指定してください")
            portable(manifest_path.name)
            manifest_path = manifest_path.parent.resolve(strict=True) / manifest_path.name
            require(not os.path.lexists(manifest_path), "既存のマニフェスト出力先は使用できません")
            git_options(args.repo, manifest_path)
            manifest_stream = manifest_path.open("x", encoding="utf-8")
            out_created = False
            try:
                summary, manifest = snapshot_with_manifest(args.repo, args.sha, args.out)
                out_created = True
                with manifest_stream:
                    json.dump(manifest, manifest_stream, sort_keys=True, ensure_ascii=False)
            except BaseException:
                if not manifest_stream.closed:
                    manifest_stream.close()
                if manifest_path.exists():
                    manifest_path.unlink()
                if out_created and out_check.exists():
                    shutil.rmtree(out_check)
                raise
            out_summary = dict(summary)
            if manifest["problems"]:
                out_summary["problems"] = manifest["problems"]
            print(json.dumps(out_summary, sort_keys=True))
            return 1 if manifest["problems"] else 0
        else:
            print(json.dumps(snapshot(args.repo, args.sha, args.out), sort_keys=True))
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError) as error:
        reason = str(error) if type(error) in (ValueError, OutputOverlap) else type(error).__name__
        print("展開中止:", reason, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
