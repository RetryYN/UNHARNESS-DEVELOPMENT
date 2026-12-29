"""Install a reviewed, repository-local pre-push checker without executing code from a future checkout."""
import argparse
import hashlib
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
COPY = "unharness-push-check.py"


def git(root, *args):
    env = dict(os.environ, GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0")
    return subprocess.check_output(["git", "--no-replace-objects", *args], cwd=root, env=env,
                                   stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def plain(path):
    return not (path.is_symlink() or getattr(path.lstat(), "st_file_attributes", 0) & 0x400)


def marker(body):
    return b"# UNHARNESS installed checker " + hashlib.sha256(body).hexdigest().encode("ascii")


def current(path):
    if not os.path.lexists(path):
        return None
    if not plain(path) or not path.is_file():
        raise ValueError("not a regular file")
    return path.read_bytes()


def put(path, data, previous, mode):
    # Never truncate a live hook, or overwrite a hook belonging to someone else.
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        staged = Path(temp.name)
        temp.write(data)
    try:
        staged.chmod(mode)
        if previous is None:
            os.link(staged, path)
        elif current(path) == previous:
            staged.replace(path)
        else:
            raise ValueError("installation changed")
    finally:
        staged.unlink(missing_ok=True)


def prepare(root, install=False):
    control = root / ".git"
    hooks = control / "hooks"
    if not control.is_dir() or not plain(control):
        raise ValueError("use the primary checkout")
    for location, option in [(control, ["--absolute-git-dir"]), (hooks, ["--git-path", "hooks"])]:
        found = git(root, "rev-parse", "--path-format=absolute", *option).rstrip()
        if Path(os.fsdecode(found)) != location:
            raise ValueError("custom hook location")
    if os.path.lexists(hooks) and (not hooks.is_dir() or not plain(hooks)):
        raise ValueError("unsafe hooks directory")

    source = git(root, "cat-file", "blob", "HEAD:tools/check_public.py")
    if current(root / "tools/check_public.py") != source or not source:
        raise ValueError("review and commit the checker first")
    program = marker(source) + b"\n" + source
    interpreter = shlex.quote(Path(sys.executable).as_posix())
    launcher = ("#!/bin/sh\n"
                "# UNHARNESS local push check. Do not forward the URL or execute the checkout.\n"
                f'if result=$({interpreter} -I -B "$(dirname "$0")/{COPY}" --pre-push 2>/dev/null) &&\n'
                '   test "$result" = "Checked outgoing history and destination names"; then\n'
                '  echo "$result" >&2\n'
                '  exit 0\n'
                'fi\n'
                'case "$result" in "Blocked: "*) echo "$result" >&2 ;; esac\n'
                'echo "UNHARNESS: push blocked. Check the reported categories and local installation." >&2\n'
                'exit 1\n').encode("utf8")
    hook, checker = hooks / "pre-push", hooks / COPY
    before, previous = current(hook), current(checker)
    if before is not None and before != launcher:
        raise ValueError("another hook is already configured")
    if previous is not None:
        first, sep, body = previous.partition(b"\n")
        if not sep or marker(body) != first:
            raise ValueError("unrecognized local checker")
    if install:
        hooks.mkdir(exist_ok=True)
        if previous != program:
            put(checker, program, previous, 0o600)
        if before is None:
            put(hook, launcher, None, 0o700)
    if current(hook) != launcher or current(checker) != program or not os.access(hook, os.X_OK):
        raise ValueError("not installed or out of date")
    return hashlib.sha256(source).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true", help="install or refresh the committed checker here")
    args = parser.parse_args()
    try:
        digest = prepare(ROOT, args.install)
    except (OSError, ValueError, subprocess.SubprocessError):
        print("Not verified. Check the primary checkout, committed checker, Python and existing Git hooks.")
        return 1
    print("Local pre-push check installed. Checker SHA-256:", digest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
