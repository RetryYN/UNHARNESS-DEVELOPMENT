"""Disposable Git repositories for the trials, so that no test needs this repository's history.

Author, dates and settings are fixed: the same files always give the same commit ID.
"""
from functools import lru_cache
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
SOURCES = ("docs", "experiments", "modules", "specs", "tools", "unharness")
GENERATED = {"__pycache__", "node_modules"}
STAMP = "2026-01-01T00:00:00+0000"


def git(repo, *args, data=None):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
    for role in ("AUTHOR", "COMMITTER"):
        env.update({f"GIT_{role}_NAME": "fixture", f"GIT_{role}_EMAIL": "", f"GIT_{role}_DATE": STAMP})
    settings = ("core.autocrlf=false", "core.fileMode=false", "core.longpaths=true",
                "core.hooksPath=" + os.devnull, "gc.auto=0")
    return subprocess.check_output(
        ["git", *(part for item in settings for part in ("-c", item)), "-C", str(repo), *args],
        env=env, input=data)


def create(repo):
    repo.mkdir()
    git(repo, "init", "-q", "--template=", "--object-format=sha1")
    return repo


def commit(repo, files, parent=None):
    """Commit files on top of a parent's tree, without touching a branch. Return the commit ID."""
    git(repo, "read-tree", *([parent] if parent else ["--empty"]))
    for name, body in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    git(repo, "add", "-f", "--pathspec-from-file=-", "--pathspec-file-nul",
        data="\0".join(files).encode())
    tree = git(repo, "write-tree").decode().strip()
    return git(repo, "commit-tree", tree, *(("-p", parent) if parent else ()), data=b"fixture\n").decode().strip()


def source_files():
    """The files under test, as they are now in this checkout."""
    paths = [p for p in ROOT.glob("*.md") if p.is_file()]
    for name in SOURCES:
        for folder, folders, names in (ROOT / name).walk():
            folders[:] = [f for f in folders if f not in GENERATED and not f.startswith(".")]
            paths.extend(folder / n for n in names if not n.startswith(".") and not n.endswith(".pyc"))
    return {p.relative_to(ROOT).as_posix(): p.read_bytes() for p in sorted(paths)}


@lru_cache(maxsize=1)
def _candidate():
    folder = tempfile.TemporaryDirectory()  # Held by the cache until the process exits.
    repo = create(Path(folder.name) / "source")
    return folder, repo, commit(repo, source_files())


def candidate():
    """Return a repository whose single commit holds the current source, and that commit's ID."""
    return _candidate()[1:]
