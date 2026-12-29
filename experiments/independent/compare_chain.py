"""Offline comparison of snapshot scanners in one complete chain: scan, grant, launch, receipt, replay.

  python3 -B experiments/independent/compare_chain.py --sha COMMIT --candidate PROBE
  python3 -B experiments/independent/compare_chain.py --root DETACHED_EXPORT

The runtime inside the export is executed, so only use a reviewed version of this repository. The candidate is
the program built from experiments/snapshot, or a .py file with the same --v1 protocol. Without one, only the
Node scanner and the chain without a scan are compared. Timings describe this machine and this input only.
"""
import argparse
import hashlib
import json
import math
from pathlib import Path
import platform
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import time

try:
    import resource
except ImportError:  # Windows. Child CPU time is then not available.
    resource = None

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[1]
sys.path.insert(0, str(PROJECT / "tools"))
from snapshot import snapshot


def require(ok, label):
    if not ok:
        raise ValueError(label)


def command(candidate):
    return [sys.executable, "-I", "-B", candidate] if candidate.suffix == ".py" else [candidate]


def independent(root):
    """Separate from snapshot/compare.py. Index directory names and file bytes."""
    lines = []
    count = total = 0

    def visit(folder):
        nonlocal count, total
        prefix = "" if folder == root else folder.relative_to(root).as_posix()
        lines.append("dir:" + prefix)
        for path in sorted(folder.iterdir(), key=lambda p: p.name.encode("utf-16-be")):
            require(not path.is_symlink(), "link")
            if path.is_dir():
                visit(path)
                continue
            data = path.read_bytes()
            lines.append("file:" + path.relative_to(root).as_posix() + ":" + hashlib.sha256(data).hexdigest())
            total += len(data)
            count += 1
    visit(root)
    return f"{count} {total} " + hashlib.sha256("\n".join(lines).encode()).hexdigest()


def scan(root, candidate, mode, op, expected, *, wire=None):
    if mode == "node":
        cmd = ["node", PROJECT / "experiments/snapshot/node.mjs", root, "reuse"]
        reply = expected
    else:
        token = expected.split()[2]
        cmd = [*command(candidate), "--v1", op, token, root, mode[-1]]
        reply = f"snapshot/v1 {op} {token} complete {expected}"
    try:
        if wire is None:
            wire = subprocess.run(cmd, check=True, capture_output=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return wire.replace(b"\r\n", b"\n") == (reply + "\n").encode()


def faults(root, candidate, expected):
    """Partial, stale, extended and absent replies, then a change which keeps the file size."""
    op = "trial"
    modes = ("node", "candidate1", "candidate4") if candidate else ("node",)
    cases = {"valid_" + mode: scan(root, candidate, mode, op, expected) for mode in modes}
    if candidate:
        good = f"snapshot/v1 {op} {expected.split()[2]} complete {expected}\n".encode()
        for name, wire in (("partial", good[:-3]), ("previous_key", good.replace(b"trial", b"prior")),
                           ("extra", good + b"more")):
            cases[name] = scan(root, candidate, "candidate1", op, expected, wire=wire)
        cases["absent"] = scan(root, root / "missing", "candidate1", op, expected)
    file = next(p for p in sorted(root.iterdir()) if p.is_file() and p.stat().st_size)
    original = file.read_bytes()
    try:
        file.write_bytes(bytes([original[0] ^ 1]) + original[1:])
        for mode in modes:
            cases["changed_" + mode] = scan(root, candidate, mode, op, expected)
    finally:
        file.write_bytes(original)
    cases["restored"] = scan(root, candidate, "node", op, expected)
    require({k for k, v in cases.items() if v} == {"restored", *("valid_" + m for m in modes)}, cases)
    return cases


def tick():
    return time.perf_counter_ns() / 1e6


def cpu():
    used = time.process_time()
    if resource:
        row = resource.getrusage(resource.RUSAGE_CHILDREN)
        used += row.ru_utime + row.ru_stime
    return used * 1000


def summary(values):
    return [round(statistics.median(values), 3), sorted(values)[math.ceil(.9 * len(values)) - 1]]


class Chain:
    """One disposable ledger. Each operation is launched once and its receipt is read twice more."""
    def __init__(self, root, db, capacity):
        sys.path.insert(0, str(root / "unharness"))
        import runtime as rt
        from route import SAMPLE, compile_plan, demo, read
        require(rt.ROOT == root, "the runtime was loaded from another folder")
        self.rt, self.db, self.capacity = rt, db, capacity
        self.plan = compile_plan(read(SAMPLE))
        self.snap = demo(self.plan)
        self.owner = ("trial", "local", "demo", "worker")
        self.control, self.receiver = rt.Control(db), rt.Receiver(db, *self.owner)

    def run(self, op, target):
        rt = self.rt
        ticket = rt.Ticket(*self.owner, op, self.snap["run"], rt.revision(self.plan), target, "test",
                           "a-" + op, "r-" + op, "local")
        self.snap["as_of"] += 1
        self.control.publish(ticket, self.plan, self.snap)
        self.control.register(ticket)
        self.control.grant(ticket, enabled=True, expires=rt.now_ms() + 60000)
        self.control.limit(ticket, self.capacity)
        first = self.receiver.dispatch(op)
        require(first["state"] == "finished" and first["code"] == 0, first)
        require(rt.Receiver(self.db, *self.owner).dispatch(op) == first == self.receiver.status(op), "lost receipt")

    def verify(self):
        with sqlite3.connect(self.db) as conn:
            counts = conn.execute("SELECT count(*),count(DISTINCT op) FROM launches WHERE code=0").fetchone()
        conn.close()
        require(counts == (self.capacity, self.capacity), "launch or receipt mismatch")


def exported(folder, root, sha):
    if root:
        root = root.resolve(strict=True)
        require(root != PROJECT and not (root / ".git").exists(), "use a detached export")
        return root
    root = folder.resolve() / "fixed"
    snapshot(PROJECT, sha, root)
    return root


def environment(candidate):
    return dict(platform=[platform.system(), platform.machine(), platform.python_version()],
                child_cpu=resource is not None,
                candidate_sha256=hashlib.sha256(candidate.read_bytes()).hexdigest() if candidate else None)


def compare(root, db, candidate, rounds):
    expected = independent(root)
    checks = faults(root, candidate, expected)
    names = ("node", "candidate1", "candidate4", "no_scan") if candidate else ("node", "no_scan")
    n = len(names)
    require(rounds > 0 and rounds % n == 0, "use complete rotations")
    samples = {name: [] for name in names}
    chain = Chain(root, db, (rounds + 1) * n)
    baseline = chain.rt.baseline()
    for i in range(chain.capacity):
        # Rotate every block. Each variant starts in each position equally often.
        mode = names[(i + i // n) % n]
        c0, start = cpu(), tick()
        if mode != "no_scan":
            require(scan(root, candidate, mode, f"run-{i}", expected), "output mismatch")
        after, c1 = tick(), cpu()
        chain.run(f"run-{i}", baseline)
        if i >= n:
            samples[mode].append([round(x, 3) for x in (after - start, tick() - start, c1 - c0, cpu() - c0)])
    chain.verify()
    require(independent(root) == expected, "input drift")
    fields = ("scan_ms", "total_ms", "scan_cpu_ms", "total_cpu_ms")
    return dict(content=expected, **environment(candidate), accepted=checks, launches=chain.capacity,
                replays=chain.capacity, rounds=rounds, samples=samples,
                summary={k: dict(zip(fields, map(summary, zip(*rows)))) for k, rows in samples.items()})


def main(run, rounds, description, required):
    parser = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--sha", help="commit of this repository to export")
    source.add_argument("--root", type=Path, help="existing detached export")
    parser.add_argument("--candidate", type=Path, required=required)
    parser.add_argument("--rounds", type=int, default=rounds)
    args = parser.parse_args()
    candidate = args.candidate.resolve(strict=True) if args.candidate else None
    with tempfile.TemporaryDirectory() as folder:
        root = exported(Path(folder), args.root, args.sha)
        print(json.dumps(run(root, Path(folder) / "operations.db", candidate, args.rounds), indent=2))


if __name__ == "__main__":
    main(compare, 12, __doc__, False)
