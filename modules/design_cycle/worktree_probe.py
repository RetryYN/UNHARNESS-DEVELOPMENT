"""Opt-in F-023 / AT-30 reference trial. Only synthetic, disposable local Git data."""
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


_LIMITS = ("一時リポジトリで新規作業木の3件目が既存ブランチと衝突する場合を独立検証。"
           "原本や製品の動作、同時更新、遠隔操作、AT-30 全体は未検証です。")
_CASES = ("clean", "modified", "untracked", "committed", "locked")


def _runner(root):
    env = dict(PATH=os.defpath, HOME=str(root), TMPDIR=str(root), LC_ALL="C",
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CEILING_DIRECTORIES=str(root), GIT_TERMINAL_PROMPT="0",
               GIT_ALLOW_PROTOCOL="", GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1")
    cmd = ["git", "--no-pager", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull,
           "-c", "user.name=Trial", "-c", "user.email="]

    def git(*args, at="main"):
        return subprocess.run([*cmd, *args], cwd=root / at, env=env, timeout=10, check=True,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True).stdout

    return git


def _changes(git, name):
    return git("status", "--porcelain=v1", "--ignored", "--untracked-files=all", at=name)


def _rollback(git, root, created, base):
    removed, failed = [], []
    for name in reversed(created):
        path = root / name
        if (path.is_symlink() or git("symbolic-ref", "HEAD", at=name).strip() != "refs/heads/" + name
                or git("rev-parse", "HEAD", at=name).strip() != base or _changes(git, name)):
            continue
        try:
            git("worktree", "remove", str(path))
            git("branch", "-d", name)
        except subprocess.CalledProcessError as exc:
            # Keep the failure visible while unwinding unrelated additions.
            failed.append((name, "locked" in exc.stderr))
        else:
            removed.append(name)
    return removed, failed


def _inventory(git):
    refs = git("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads")
    branches = dict(line.split() for line in refs.splitlines())
    trees = {}
    for record in git("worktree", "list", "--porcelain", "-z").rstrip("\0").split("\0\0"):
        fields = dict(part.partition(" ")[::2] for part in record.split("\0"))
        trees[fields["worktree"]] = (fields["branch"], fields["HEAD"], "locked" in fields)
    return branches, trees


def _trial(root, case):
    (root / "main").mkdir()
    git = _runner(root)
    git("init", "--template=", "-b", "main")
    (root / "main" / "tracked").write_bytes(b"base")
    git("add", "tracked")
    git("commit", "-m", "base")
    base = git("rev-parse", "HEAD").strip()
    git("worktree", "add", "-b", "existing", str(root / "existing"))
    original = root / "existing" / "original"
    original.write_bytes(b"preserve")
    prior, _ = _inventory(git)

    created = []
    for name in ("first", "second"):
        git("worktree", "add", "-b", name, str(root / name))
        created.append(name)

    second = root / "second"
    file = second / ("draft" if case == "untracked" else "tracked")
    if case in ("modified", "untracked", "committed"):
        file.write_bytes(b"work")
    if case == "committed":
        git("commit", "-am", "new work", at="second")
    if case == "locked":
        git("worktree", "lock", str(second))
    tip = git("rev-parse", "HEAD", at="second").strip()
    expected = {"modified": " M tracked\n", "untracked": "?? draft\n"}.get(case, "")
    prepared = (_changes(git, "second") == expected and (tip != base) == (case == "committed"))
    try:
        git("worktree", "add", "-b", "existing", str(root / "third"))
    except subprocess.CalledProcessError as exc:
        collision = exc.returncode > 0 and "branch named 'existing' already exists" in exc.stderr
    else:
        collision = False
    removed, failed = _rollback(git, root, created, base) if collision else ([], [])

    branches, trees = _inventory(git)
    retained = [n for n in created if str(root / n) in trees]
    want = {"main": base, "existing": base}
    if case != "clean":
        want["second"] = tip
    expected_trees = {str(root / n): ("refs/heads/" + n, oid, case == "locked" and n == "second")
                      for n, oid in want.items()}
    verified = (prepared and collision and prior == {"main": base, "existing": base}
                and removed == (["second", "first"] if case == "clean" else ["first"])
                and failed == ([("second", True)] if case == "locked" else [])
                and branches == want and trees == expected_trees
                and {p.name for p in root.iterdir()} == set(want)
                and original.is_file() and original.read_bytes() == b"preserve"
                and all((root / n / "tracked").read_bytes() ==
                        (b"work" if n == "second" and case in ("modified", "committed") else b"base")
                        for n in want))
    if verified and case != "clean":
        verified = (_changes(git, "second") == expected
                    and (case != "untracked" or (file.is_file() and file.read_bytes() == b"work"))
                    and (case != "committed" or git("show", "second:tracked") == "work"))
    return {"third_failed": collision, "removed": removed, "retained": retained,
            "recovery_failed": [name for name, _ in failed], "verified": verified}


def observe():
    observed = {}
    try:
        for case in _CASES:
            with TemporaryDirectory(prefix="worktree-probe-", dir="/tmp" if os.name == "posix" else None) as tmp:
                root = Path(tmp).resolve()
                if not observed:
                    observed["git"] = _runner(root)("--version", at=".").strip()
                observed[case] = _trial(root, case)
    except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
        return {"status": "unverified", "observed": observed,
                "limits": f"{case} の隔離試験が未完了です（{type(exc).__name__}）。" + _LIMITS}
    matched = all(observed[case]["verified"] for case in _CASES)
    return {"status": "matched" if matched else "mismatch", "observed": observed, "limits": _LIMITS}


if __name__ == "__main__":
    result = observe()
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(0 if result["status"] == "matched" else 1)
