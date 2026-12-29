"""Run isolated UNHARNESS checks on this checkout. See TESTING.md for setup."""
import argparse
from importlib.metadata import PackageNotFoundError, version
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

ROOT = Path(__file__).resolve().parents[1]
PY = [sys.executable, "-B"]
LAB = "experiments/independent/"


def collect(args, *, timeout=120, extra_env=None, cwd=ROOT):
    run = subprocess.run(args, cwd=cwd, capture_output=True, timeout=timeout,
                         env=dict(os.environ, PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", **(extra_env or {})))
    out = run.stdout.decode("utf-8", "replace")
    err = run.stderr.decode("utf-8", "replace")
    return run.returncode, out, err


def invoke(args, **options):
    code, out, err = collect(args, **options)
    if code:
        print((err or out)[-1600:], file=sys.stderr)
        raise RuntimeError(f"exit {code}")
    return out, err


def cli_smoke(source=None):
    if source is not None:
        # Load the supervisor and its imports in the exported tree, including on a second run.
        out, _ = invoke([*PY, "experiments/local.py", "--record-cli"], cwd=source)
        return json.loads(out)
    # Supervisor fixtures issue a single local check. No grants are imported.
    sys.path.insert(0, str(ROOT / LAB))
    from handoff_trial import IDENTITY, issue
    with TemporaryDirectory() as folder:
        db = Path(folder) / "trial.db"
        ticket = issue(db, "local")
        cli = [*PY, "unharness/runtime.py", db, *IDENTITY]
        calls = [json.loads(invoke([*cli, action, ticket.operation])[0])
                 for action in ("dispatch", "dispatch", "status")]
        if (not all(r == calls[0] for r in calls) or calls[0].get("state") != "finished"
                or calls[0].get("code") != 0):
            raise ValueError("local check or replay failed")
        from contextlib import closing
        with closing(sqlite3.connect(db)) as reader:
            if reader.execute("SELECT COUNT(*) FROM launches").fetchone()[0] != 1:
                raise ValueError("expected one launch")
    return {"requests": 3, "launches": 1, "exit_code": 0}


def tests(directory, pattern, *extra, cwd=ROOT, extra_env=None):
    _, err = invoke([*PY, "-m", "unittest", "discover", "-s", directory, "-p", pattern, *extra],
                    timeout=240, cwd=cwd, extra_env=extra_env)
    return test_count(err)


def test_count(err):
    count = re.search(r"Ran (\d+) tests?", err)
    if not count or not int(count[1]) or "skipped=" in err:
        raise ValueError("incomplete test run")
    return {"tests": int(count[1])}


def record_discovery(directory, pattern, output):
    """Run in the discovery subprocess. Record actual test starts, not names parsed from stdout."""
    import unittest

    started = []

    class RecordingResult(unittest.TextTestResult):
        def startTest(self, test):
            started.append(test.id())
            super().startTest(test)

    suite = unittest.defaultTestLoader.discover(directory, pattern)
    result = unittest.TextTestRunner(verbosity=2, resultclass=RecordingResult).run(suite)
    with Path(output).open("x", encoding="utf-8") as receipt:
        json.dump(started, receipt)
    return 0 if result.wasSuccessful() else 1


def regression(directory, pattern, source=None):
    """Discover in separate interpreters. Keep platform skips distinct from regressions."""
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "started.json"
        runner = source / "experiments/local.py" if source else Path(__file__).resolve()
        code, _, log = collect([*PY, runner, "--record-discovery", directory, pattern, path],
                               timeout=240, cwd=source or ROOT)
        started = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    log = log.replace("\r\n", "\n")
    runs = re.findall(r"^Ran (\d+) tests? in ", log, re.M)
    count = int(runs[-1]) if runs else 0
    summary = log.rstrip().split("\n")[-1]
    skipped = re.search(r"skipped=(\d+)", summary)
    row = dict(directory=directory, pattern=pattern, tests=count, skipped=int(skipped[1]) if skipped else 0,
               exit_code=code, test_ids=started)
    if row["skipped"]:
        row["omissions"] = re.findall(r"^(.*) \.\.\. skipped .+", log, re.M)
    if code or not count or not re.fullmatch(r"OK(?: \(skipped=\d+\))?", summary):
        print(log[-1600:] or "missing unittest report", file=sys.stderr)
        return dict(row, state="failed", failures=re.findall(r"^(?:FAIL|ERROR): (.+)", log, re.M))
    if len(started) != count or len(set(started)) != count:
        return dict(row, state="unverified", reason="missing or duplicate test IDs")
    if row["skipped"]:
        return dict(row, state="unverified", reason="skipped tests")
    return row


def execute(args):
    result = None
    try:
        with TemporaryDirectory() as tmp:
            result = _execute(args, Path(tmp) / "src")
    except OSError as exc:
        if result is None:
            raise
        # A surviving process can still hold the export open on Windows.
        # Keep earlier failures and identify our remaining directory for local cleanup.
        print(f"Cleanup incomplete: {tmp}", file=sys.stderr)
        result["checks"]["cleanup"] = dict(state="unverified", reason=type(exc).__name__, directory=Path(tmp).name)
        if result["checks"]["checkout"]["state"] == "passed":
            result["checks"]["checkout"].update(state="unverified", reason="cleanup incomplete")
    state = {row["state"] for row in result["checks"].values()}
    result["status"] = "failed" if "failed" in state else "partial" if "unverified" in state else "passed"
    return result


def _execute(args, source):
    try:
        mcp = version("mcp")
    except PackageNotFoundError:
        mcp = None
    result = dict(system=platform.system(), machine=platform.machine(),
                  python=platform.python_version(), sqlite=sqlite3.sqlite_version,
                  mcp=mcp, checks={})
    checks = result["checks"]

    def check(name, fn, missing=None):
        if missing:
            checks[name] = dict(state="unverified", reason=missing)
            return
        start = monotonic()
        try:
            detail = fn()
            row = {"state": "passed", **(detail or {})}
        except (OSError, RuntimeError, ValueError, ImportError, sqlite3.Error, subprocess.SubprocessError) as exc:
            print(f"{name} failed ({exc})", file=sys.stderr)
            row = dict(state="failed", reason=type(exc).__name__)
        row["seconds"] = round(monotonic() - start, 3)
        checks[name] = row

    def checkout():
        sha = invoke(["git", "rev-parse", "HEAD"], cwd=ROOT)[0].strip()
        dirty = bool(invoke(["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT)[0])
        return dict(head=sha, worktree_changes=dirty)

    def prepare():
        # Boundary checks alone miss a checkout switch and return during a test.
        initial = checkout()
        if initial["worktree_changes"]:
            return dict(initial, state="unverified", reason="working copy only")
        sha = initial["head"]
        exporter = Path(__file__).resolve().parents[1] / "tools/snapshot.py"
        data, _ = invoke([*PY, exporter, "--repo", ROOT, "--sha", sha, "--out", source], cwd=ROOT)
        if json.loads(data).get("source_sha") != sha:
            raise ValueError("wrong check source")
        return dict(initial, snapshot=sha)

    check("checkout", prepare)
    receipt = checks["checkout"]
    if receipt["state"] == "failed":
        groups = ("python_runtime", "gui_regression") if args.regression else ("legacy_stdio",)
        if args.linux:
            if not args.regression:
                groups += ("fixed_digest",)
            groups += ("supervised", "reconnect", "reconcile", "failover", "late_transfer", "contention")
        if args.mcp_v2:
            groups += ("modern_stdio", "project_stdio")
        if args.bench or args.soak:
            groups += ("rust",)
        if args.bench:
            groups += ("resident", "projects")
        if args.soak:
            groups += ("soak", "admission")
        for name in ("design", "cli", *groups):
            checks[name] = dict(state="unverified", reason="check source unavailable")
        return result
    # A dirty working copy remains available for diagnostics only.
    pinned = source if "snapshot" in receipt else None
    project = pinned or ROOT

    def design():
        invoke([*PY, "tools/check_vmodel_docs.py"], cwd=project)
        return {"exit_code": 0}

    check("design", design)
    check("cli", lambda: cli_smoke(pinned))
    v1 = None if mcp == "1.29.0" else "requires isolated mcp==1.29.0"
    if args.regression:
        check("python_runtime", lambda: regression("unharness", "test_*.py", pinned))
        check("gui_regression", lambda: regression(LAB, "test_gui_*.py", pinned))
    else:
        check("legacy_stdio", lambda: tests("unharness", "test_runtime.py", "-k",
                                            "test_real_cli_mcp_round_trip", cwd=project), v1)
    linux = None if sys.platform == "linux" and hasattr(sys, "monitoring") else "requires CPython 3.12+ on Linux"
    if args.mcp_v2:
        def modern(script):
            # Do not resolve a venv symlink to the base interpreter.
            interpreter = args.mcp_v2.absolute()
            if not interpreter.is_file():
                raise ValueError("missing MCP 2 interpreter")
            _, err = invoke([*PY, LAB+script], timeout=150, cwd=project,
                            extra_env={"MCP_V2_PYTHON": str(interpreter)})
            return test_count(err)
        check("modern_stdio", lambda: modern("protocol_trial.py"), linux or v1)
        check("project_stdio", lambda: modern("project_trial.py"), linux or v1)
    if args.linux or args.bench or args.soak:
        if args.linux:
            if not args.regression:
                check("fixed_digest", lambda: tests("unharness", "test_fixed_digest.py", cwd=project), linux)
            def supervised():
                # Only use a second SDK when explicitly selected by this host.
                interpreter = str(args.mcp_v2.absolute()) if args.mcp_v2 else ""
                _, err = invoke([*PY, LAB+"test_supervised.py"], timeout=240, cwd=project,
                                extra_env={"MCP_V2_PYTHON": interpreter})
                return dict(test_count(err), transports=["cli", "stdio"] + (["stdio-v2"] if interpreter else []))

            check("supervised", supervised, linux or v1)
            def isolated(case):
                # Two probes make an additional copy. The exported launcher has no Git index.
                env = {}
                if pinned and case in ("reconnect", "contention"):
                    env["UNHARNESS_PROBE_SOURCE"] = json.dumps([str(project), str(ROOT), receipt["snapshot"]])
                return tests(LAB, "test_"+case+".py", cwd=project, extra_env=env)

            for case in ("reconnect", "reconcile", "failover", "late_transfer", "contention"):
                check(case, lambda: isolated(case), linux or (v1 if case == "reconnect" else None))
        if args.bench or args.soak:
            with TemporaryDirectory() as folder:
                head = checks["checkout"].get("head")
                skip = linux
                if not head or checks["checkout"].get("worktree_changes"):
                    skip = skip or "comparison needs the same files in HEAD and in the working copy"

                def same_checkout():
                    if checkout() != dict(head=head, worktree_changes=False):
                        raise ValueError("checkout changed during comparison")

                def build():
                    same_checkout()
                    source = Path(folder) / "src"
                    data, _ = invoke([*PY, "tools/snapshot.py", "--repo", ROOT, "--sha", head, "--out", source], cwd=project)
                    invoke(["cargo", "build", "--release", "--locked", "--manifest-path",
                            source / "experiments/snapshot/Cargo.toml", "--target-dir", folder,
                            "--example", "runtime_digest"], timeout=420, cwd=source)
                    return dict(rust=invoke(["rustc", "--version"])[0].strip(), tree=json.loads(data)["tree_sha"])

                check("rust", build, skip or (None if shutil.which("cargo") else "requires Cargo"))
                binary = Path(folder) / "release/examples/runtime_digest"
                skip = skip or (None if checks["rust"]["state"] == "passed" else "requires built Rust worker")

                def bench(script, *extra, rounds=args.rounds):
                    same_checkout()
                    output, _ = invoke([*PY, LAB+script, "--repo", ROOT, "--ref", head, "--binary", binary,
                                        "--rounds", str(rounds), *extra], timeout=900, cwd=project)
                    same_checkout()
                    data = json.loads(output)
                    if any(data["input"] != prev["measurements"]["input"]
                           for prev in checks.values() if "measurements" in prev):
                        raise ValueError("different benchmark inputs")
                    return dict(measurements=data)

                if args.bench:
                    check("resident", lambda: bench("receiver_bench.py", "--resident"), skip or v1)
                    check("projects", lambda: bench("contention.py"), skip)
                if args.soak:
                    pss = None if os.access("/proc/self/smaps_rollup", os.R_OK) else "requires readable Linux PSS"
                    jobs = ("--jobs", str(args.soak_jobs))
                    check("soak", lambda: bench("soak.py", *jobs, rounds=2), skip or pss)
                    check("admission", lambda: bench("soak.py", *jobs, "--admission", rounds=2), skip or pss)
    if pinned:
        def verify_checkout():
            if checkout() != dict(head=receipt["snapshot"], worktree_changes=False):
                return dict(state="unverified", reason="checkout changed during checks")

        check("checkout_end", verify_checkout)
        if checks["checkout_end"]["state"] != "passed":
            receipt.update(state="unverified", reason="checkout changed or unavailable")
    return result


if __name__ == "__main__":
    if sys.argv[1:] == ["--record-cli"]:
        print(json.dumps(cli_smoke()))
        sys.exit(0)
    if sys.argv[1:2] == ["--record-discovery"]:
        sys.exit(record_discovery(*sys.argv[2:]))
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--regression", action="store_true", help="discover Python runtime and offline GUI tests")
    p.add_argument("--linux", action="store_true", help="include isolated disconnections and recovery")
    p.add_argument("--bench", action="store_true", help="build locked Rust crates and time the committed checkout")
    p.add_argument("--soak", action="store_true", help="measure continuous 9-worker load in both orders")
    p.add_argument("--soak-jobs", type=int, default=36, help="jobs per worker in each continuous block")
    p.add_argument("--mcp-v2", type=Path, help="separate interpreter for the modern MCP adapter")
    p.add_argument("--rounds", type=int, default=30)
    p.add_argument("--out", type=Path, help="new local JSON file, never overwritten")
    args = p.parse_args()
    if args.rounds < 1 or args.soak_jobs < 1:
        p.error("rounds and jobs must be positive")
    if args.out and args.out.exists():
        p.error("output already exists")
    result = execute(args)
    report = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        with args.out.open("x", encoding="utf-8") as file:
            file.write(report + "\n")
    print(report)
    sys.exit({"passed": 0, "failed": 1, "partial": 2}[result["status"]])
