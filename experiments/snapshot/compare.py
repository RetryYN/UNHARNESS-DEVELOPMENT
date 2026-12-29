"""Compare independent implementations on stable local UTF-8 exports. Outputs only aggregates."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent


def oracle(root):
    """Independent streaming oracle for snapshotContentFingerprint on the supported subset."""
    count = total = 0
    h = hashlib.sha256()

    def visit(directory, prefix):
        nonlocal count, total
        h.update(("dir:" + prefix).encode())
        for p in sorted(directory.iterdir(), key=lambda x: x.name.encode("utf-16-be")):
            if p.name == ".git" or set(p.name).intersection("\n\r\\"):
                raise ValueError("use a clean export")
            key = prefix + "/" + p.name if prefix else p.name
            h.update(b"\n")
            if p.is_symlink():
                target = os.readlink(p)
                if set(target).intersection("\n\r"):
                    raise ValueError("unsupported link")
                h.update(f"link:{key}:{target}".encode())
            elif p.is_dir():
                visit(p, key)
            elif p.is_file():
                with p.open("rb") as s:
                    digest = hashlib.file_digest(s, "sha256").hexdigest()
                h.update(f"file:{key}:{digest}".encode())
                count += 1
                total += p.stat().st_size
            else:
                raise ValueError("irregular input")

    if root.is_symlink() or not root.is_dir():
        raise ValueError("expected a stable detached export")
    visit(root, "")
    if not count:
        raise ValueError("empty export")
    return f"{count} {total} {h.hexdigest()}"


def variants(root, executable):
    return {
        "node_fresh": ["node", HERE / "node.mjs", root, "fresh"],
        "node_reuse": ["node", HERE / "node.mjs", root, "reuse"],
        "rust_1": [executable, root, "1"],
        "rust_4": [executable, root, "4"],
    }


def invoke(args, expected):
    start = time.perf_counter_ns()
    result = subprocess.run(args, capture_output=True, timeout=300)
    ms = (time.perf_counter_ns() - start) / 1e6
    if expected is None:
        if not result.returncode or result.stdout:
            raise ValueError("invalid input accepted")
    elif result.returncode or result.stdout.decode().strip() != expected:
        raise ValueError("digest / file count / byte count mismatch or scan error")
    return round(ms, 3)


def controls(executable):
    cases = []
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp) / "sample"
        root.mkdir()
        commands = variants(root, executable)

        def probe(name, reject=False):
            expected = None if reject else oracle(root)
            for args in commands.values():
                invoke(args, expected)
            cases.append(name)
            return expected

        probe("empty-rejected", True)
        (root / "空のディレクトリ").mkdir()
        (root / "\U0001f34e").write_bytes(b"x" * (8 * 1024**2 + 17))
        (root / "\ue000").write_bytes(b"")
        (root / "space name").write_bytes(b"\x00\x01")
        first = probe("unicode-multichunk-empty-dir-binary")
        (root / "space name").write_bytes(b"\x00\x02")
        if first == probe("same-size-change"):
            raise ValueError("content change missed")
        (root / ".git").mkdir()
        probe("checkout-rejected", True)
        (root / ".git").rmdir()
        if os.name == "posix":
            (root / "dangling").symlink_to("missing")
            (root / "loop").symlink_to(".")
            probe("link-target-only")
            (root / "bad\nname").touch()
            probe("invalid-path-rejected", True)
    return cases


def compare(root, binary, rounds, expect=None):
    cases = controls(binary)
    expected = oracle(root)
    if expect is not None and expected != expect:
        raise ValueError("export differs from the requested baseline")
    commands = list(variants(root, binary).items())
    times = {name: [] for name, _ in commands}
    for _, args in commands:
        invoke(args, expected)
    for i in range(rounds):
        shift = i % len(commands)
        for name, args in commands[shift:] + commands[:shift]:
            times[name].append(invoke(args, expected))
    if oracle(root) != expected:
        raise ValueError("input changed")
    return {
        "scope": "immutable-export-only/warm-cache/fresh-process-included",
        "platform": [platform.system(), platform.machine()],
        "node": subprocess.check_output(["node", "-v"], text=True).strip(),
        "controls": cases, "rounds": rounds, "confirmed": expected,
        "elapsed_ms": {name: {"samples": ts, "median": round(statistics.median(ts), 3),
                              "p90": sorted(ts)[math.ceil(.9 * rounds)-1]} for name, ts in times.items()},
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=12)
    parser.add_argument("--expect", help="expected 'files bytes sha256' for a fixed export")
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("positive rounds required")
    print(json.dumps(compare(args.root, args.binary.resolve(strict=True), args.rounds, args.expect), indent=2))
