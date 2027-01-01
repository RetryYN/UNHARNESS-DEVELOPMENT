"""One read-only fixture check. The host supplies a pinned directory, never a command."""
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

CHECK = "utf8-json-object-v1"
LIMIT = 1024 * 1024
INVALID = 10
UNVERIFIED = 11


def snapshot(directory):
    # The host owns the parent directories. Neither the final directory nor the
    # input file may redirect the check to another project.
    if not hasattr(os, "O_DIRECTORY"):
        raise OSError("this platform cannot pin the input")
    root = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open("manifest.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > LIMIT:
                raise ValueError("unsupported input")
            data = source.read(LIMIT + 1)
            if len(data) != info.st_size:
                raise ValueError("unstable input")
            return CHECK + ":" + hashlib.sha256(data).hexdigest(), data
    finally:
        os.close(root)


def target(directory):
    try:
        return snapshot(directory)[0]
    except (OSError, ValueError):
        return None


def check(directory, expected):
    try:
        actual, data = snapshot(directory)
    except (OSError, ValueError):
        return UNVERIFIED
    if actual != expected:
        return UNVERIFIED

    def reject_constant(value):
        raise json.JSONDecodeError("non-JSON constant", value, 0)

    try:
        result = json.loads(data.decode("utf-8"), parse_constant=reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return INVALID
    except (RecursionError, ValueError):
        # Parser limits are insufficient evidence of invalid JSON.
        return UNVERIFIED
    return 0 if isinstance(result, dict) else INVALID


if __name__ == "__main__":
    sys.exit(check(Path(sys.argv[1]), sys.argv[2]))
