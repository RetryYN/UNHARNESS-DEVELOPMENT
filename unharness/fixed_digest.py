"""Host-only, opt-in comparison on a trusted, immutable Linux export.

The supervisor pins the expected identity with the Python reader first. The
worker reads only the selected paths and has no grants or ledger operations.
"""
import hashlib
import os
from pathlib import Path
import re
import select
import sys
from threading import Lock
from time import monotonic
import stat
import subprocess

import runtime as rt


def inventory():
    """Rescan names and executable bits. Never reuse a previously cached file list."""
    paths, parents, total = [], set(), 0
    listing = hashlib.sha256()
    # glob silently skips absent literals and missing search roots. A new
    # reference must never pin a partial export just because other files exist.
    for pattern in rt.INPUT_PATTERNS:
        prefix, wildcard, _ = pattern.partition("*")
        root = rt.ROOT / prefix
        if wildcard:
            if not stat.S_ISDIR(root.lstat().st_mode):
                raise ValueError("missing search root")
        elif not stat.S_ISREG(root.lstat().st_mode):
            raise ValueError("missing required file")
    for path in rt.input_paths():
        meta = path.lstat()
        if not stat.S_ISREG(meta.st_mode):
            raise ValueError("unsupported entry")
        parent = path.parent
        while parent != rt.ROOT and parent not in parents:
            if parent.is_symlink():
                raise ValueError("linked directory")
            parents.add(parent)
            parent = parent.parent
        name = path.relative_to(rt.ROOT).as_posix().encode("utf-8")
        mode = b"100755" if meta.st_mode & stat.S_IXUSR else b"100644"
        listing.update(mode + b" " + name + b"\0")
        total += meta.st_size
        paths.append((name, path))
    if not paths:
        raise ValueError("empty scope")
    return paths, listing.hexdigest(), total


class FixedDigest:
    """Return a mode-aware target or None. Only the host selects the executable."""
    def __init__(self, binary=None, *, expected=None, workers=2, timeout=1.0):
        if type(workers) is not int or workers not in (1, 2, 4):
            raise ValueError("unsupported worker count")
        if not 0 < timeout <= 2:
            raise ValueError("invalid timeout")
        self.binary = Path(binary).absolute() if binary is not None else None
        if self.binary is not None:
            if not expected or not re.fullmatch(r"fixed-v1:[1-9][0-9]*:[0-9]+:[0-9a-f]{64}:[0-9a-f]{64}", expected):
                raise ValueError("a trusted Python inventory is required")
            self.expected = expected
            self.input_id = hashlib.sha256(expected.encode()).hexdigest()
        self.workers, self.timeout = workers, timeout
        self.failure = None

    def _reply(self, run):
        fields = " ".join(self.expected.split(":")[1:])
        return f"v1 {run} {self.input_id} {fields} complete\n".encode()

    def __call__(self):
        self.failure = None
        try:
            if self.binary is None:
                rows, manifest, total = inventory()
                h = hashlib.sha256()
                for name, path in rows:
                    h.update(name + b"\0")
                    h.update(hashlib.sha256(path.read_bytes()).digest())
                return f"fixed-v1:{len(rows)}:{total}:{manifest}:{h.hexdigest()}"
            run = os.urandom(16).hex()
            proc = subprocess.run(
                [self.binary, str(self.workers), "--v1", run, self.input_id],
                cwd=rt.ROOT, env={}, input=b"".join(p.encode() + b"\0" for p in rt.INPUT_PATTERNS),
                capture_output=True, check=True, timeout=self.timeout)
            if proc.stdout != self._reply(run) or proc.stderr:
                raise ValueError("different input or invalid response")
            return self.expected
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            self.failure = type(exc).__name__
            return None


class ResidentDigest(FixedDigest):
    """One private Linux pipe per fixed export. Always used as a context manager."""
    def __init__(self, binary, *, expected, workers=2, timeout=1.0):
        super().__init__(binary, expected=expected, workers=workers, timeout=timeout)
        if self.binary is None or sys.platform != "linux":
            raise ValueError("requires a fixed Linux executable")
        self._lock = Lock()
        self._process = None

    def __enter__(self):
        with self._lock:
            if self._process is not None:
                raise RuntimeError("already running")
            payload = b"".join(p.encode() + b"\0" for p in rt.INPUT_PATTERNS)
            if not 0 < len(payload) <= 4092:
                raise ValueError("unsupported scope size")
            self._root = rt.ROOT.lstat()
            if not stat.S_ISDIR(self._root.st_mode):
                raise ValueError("missing export")
            self._process = subprocess.Popen(
                [self.binary, str(self.workers), "--serve-v1", self.input_id],
                cwd=rt.ROOT, env={}, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, bufsize=0)
            try:
                os.set_blocking(self._process.stdin.fileno(), False)
                self._send(len(payload).to_bytes(4, "big") + payload)
            except BaseException:
                self._stop()
                raise
            self.failure = None
        return self

    def _send(self, data):
        if self._process.stdin.write(data) != len(data):
            raise OSError("incomplete request")

    def __call__(self):
        end = monotonic() + self.timeout
        if not self._lock.acquire(timeout=self.timeout):
            return None
        try:
            worker = self._process
            if worker is None:
                return None
            run = os.urandom(16).hex()
            expected = self._reply(run)
            self._send(run.encode())
            received = bytearray()
            while len(received) < len(expected):
                left = end - monotonic()
                if left <= 0 or not select.select([worker.stdout], [], [], left)[0]:
                    raise TimeoutError("digest response deadline")
                chunk = os.read(worker.stdout.fileno(), len(expected) + 1)
                if not chunk:
                    raise OSError("worker closed")
                received.extend(chunk)
                if not expected.startswith(received):
                    raise ValueError("unbound reply or changed input")
            if not os.path.samestat(self._root, rt.ROOT.lstat()):
                raise OSError("export replaced")
            if worker.poll() is not None or monotonic() > end:
                raise OSError("worker unavailable")
            return self.expected
        except (OSError, ValueError) as exc:
            self.failure = type(exc).__name__
            self._stop()
            return None
        finally:
            self._lock.release()

    def _stop(self):
        worker, self._process = self._process, None
        if worker is not None:
            worker.stdin.close()
            try:
                worker.wait(timeout=0.2)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()
            finally:
                worker.stdout.close()

    def __exit__(self, *exc):
        with self._lock:
            self._stop()
