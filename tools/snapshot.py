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


def export_blobs(objects, files, out):
    digest = hashlib.sha256()
    total = 0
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
            record = json.dumps([rel, mode, content.hexdigest()], separators=(",", ":"), ensure_ascii=False)
            digest.update(record.encode("utf-8") + b"\n")
        return {"tracked_files": len(files), "executable_files": sum(m == "100755" for _, m, _ in files),
                "bytes": total, "manifest_sha256": digest.hexdigest()}
    except BaseException:
        shutil.rmtree(out)
        raise


def snapshot(repo, sha, out):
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
        summary = export_blobs(objects, files, out)
    return {"schema": "snapshot/v1", "source_sha": sha, "tree_sha": tree, **summary}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(snapshot(args.repo, args.sha, args.out), sort_keys=True))
    except (OSError, subprocess.SubprocessError, ValueError, RecursionError) as error:
        reason = str(error) if type(error) in (ValueError, OutputOverlap) else type(error).__name__
        print("展開中止:", reason, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
