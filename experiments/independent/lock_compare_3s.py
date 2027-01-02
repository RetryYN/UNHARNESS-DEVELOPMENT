"""Compare production unharness.runtime.transaction lock behavior on Linux and Windows.

Runs with Python standard library only. Never modifies unharness/runtime.py and never
enforces environment-dependent timing thresholds. Outputs JSON without usernames, paths,
or hostnames.
"""
import argparse
from contextlib import closing
import ctypes
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import platform
import queue
import sqlite3
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
RUNTIME_PATH = ROOT / "unharness" / "runtime.py"
SCRIPT_PATH = Path(__file__).resolve()
TIMEOUT_SEC = 3
HOLD_SHORT_MS = 1500
HOLD_OVER_MS = 3060
REPEAT_HOLD_MS = 30
REPEAT_GAP_MS = 1
REPEAT_CAP_MS = 3600
FULL_PLAN = (
    ("control", 5),
    ("hold_short", 3),
    ("hold_over", 5),
    ("repeat_write", 5),
)
QUICK_PLAN = (
    ("control", 1),
    ("hold_short", 1),
    ("hold_over", 1),
    ("repeat_write", 1),
)
MODES = ("standard", "short")
BUSY_CODES = frozenset(
    getattr(sqlite3, name)
    for name in ("SQLITE_BUSY", "SQLITE_BUSY_RECOVERY", "SQLITE_BUSY_TIMEOUT")
    if hasattr(sqlite3, name)
)


def _sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _git_sha(rev):
    try:
        out = subprocess.check_output(
            ["git", "-C", str(ROOT), "rev-parse", rev],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=10,
        ).strip()
        return out if len(out) == 40 else "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _filesystem_type(path):
    try:
        if os.name == "nt":
            anchor = Path(path).anchor
            fs_buf = ctypes.create_unicode_buffer(64)
            ok = ctypes.windll.kernel32.GetVolumeInformationW(
                ctypes.c_wchar_p(anchor), None, 0, None, None, None, fs_buf, len(fs_buf)
            )
            return fs_buf.value or "unknown" if ok else "unknown"
        mountinfo = Path("/proc/self/mountinfo")
        if mountinfo.is_file():
            dev = os.stat(path).st_dev
            target = f"{os.major(dev)}:{os.minor(dev)}"
            for line in mountinfo.read_text(encoding="utf-8", errors="replace").splitlines():
                parts = line.split(" - ", 1)
                if len(parts) == 2 and parts[0].split()[2] == target:
                    return parts[1].split()[0] or "unknown"
    except (OSError, AttributeError, IndexError, ValueError):
        return "unknown"
    return "unknown"


def _round_ms(ns):
    return round(ns / 1_000_000, 3)


def _stats(values):
    if not values:
        return {"n": 0, "median": None, "max": None}
    return {"n": len(values), "median": round(median(values), 3), "max": round(max(values), 3)}


def _contender_main():
    cmds = queue.Queue()
    go_ev = threading.Event()
    stop_ev = threading.Event()

    def reader():
        for line in sys.stdin:
            msg = json.loads(line)
            cmd = msg.get("cmd")
            if cmd == "go":
                go_ev.set()
            elif cmd == "stop":
                stop_ev.set()
            else:
                cmds.put(msg)
        stop_ev.set()
        cmds.put({"cmd": "quit"})

    threading.Thread(target=reader, daemon=True).start()

    while True:
        msg = cmds.get()
        cmd = msg.get("cmd")
        if cmd == "quit":
            return 0
        if cmd == "ping":
            print(json.dumps({"state": "pong", "ns": time.perf_counter_ns()}), flush=True)
            continue
        if cmd != "start":
            print(json.dumps({"state": "done", "acquisitions": [], "error": "bad_cmd"}), flush=True)
            continue

        go_ev.clear()
        stop_ev.clear()
        db_path = msg["db"]
        kind = msg["kind"]
        hold_s = msg["hold_ms"] / 1000.0
        gap_s = msg.get("gap_ms", 0) / 1000.0
        cap_ns = msg.get("cap_ms", 0) * 1_000_000
        acqs = []
        error = None
        try:
            with closing(sqlite3.connect(db_path, timeout=0, isolation_level=None)) as db:
                db.execute("PRAGMA busy_timeout=0")
                db.execute("BEGIN IMMEDIATE")
                acq0 = time.perf_counter_ns()
                db.execute(
                    "INSERT OR REPLACE INTO tasks(ns,actor,op,ticket) VALUES('probe','holder','slot','0')"
                )
                print(json.dumps({"state": "locked", "acq_ns": acq0}), flush=True)
                if not go_ev.wait(timeout=15):
                    db.execute("ROLLBACK")
                    raise RuntimeError("go_timeout")
                go_ns = time.perf_counter_ns()
                time.sleep(hold_s)
                c0 = time.perf_counter_ns()
                # Waiter's BEGIN IMMEDIATE briefly takes SHARED; allow COMMIT to finish upgrading.
                db.execute("PRAGMA busy_timeout=1000")
                db.execute("COMMIT")
                c1 = time.perf_counter_ns()
                acqs.append({
                    "acq_ns": acq0,
                    "hold_ms": _round_ms(c0 - go_ns),
                    "commit_ms": _round_ms(c1 - c0),
                })
                if kind == "repeat":
                    db.execute("PRAGMA busy_timeout=5")
                    seq = 1
                    while not stop_ev.is_set() and (time.perf_counter_ns() - go_ns) < cap_ns:
                        if gap_s > 0 and stop_ev.wait(gap_s):
                            break
                        if stop_ev.is_set():
                            break
                        try:
                            db.execute("BEGIN IMMEDIATE")
                        except sqlite3.OperationalError as exc:
                            if getattr(exc, "sqlite_errorcode", None) in BUSY_CODES:
                                continue
                            raise
                        a_ns = time.perf_counter_ns()
                        db.execute(
                            "INSERT OR REPLACE INTO tasks(ns,actor,op,ticket) VALUES('probe','holder','slot',?)",
                            (str(seq),),
                        )
                        time.sleep(hold_s)
                        cs = time.perf_counter_ns()
                        db.execute("PRAGMA busy_timeout=1000")
                        db.execute("COMMIT")
                        db.execute("PRAGMA busy_timeout=5")
                        ce = time.perf_counter_ns()
                        acqs.append({
                            "acq_ns": a_ns,
                            "hold_ms": _round_ms(cs - a_ns),
                            "commit_ms": _round_ms(ce - cs),
                        })
                        seq += 1
        except (sqlite3.Error, OSError, RuntimeError) as exc:
            error = f"{type(exc).__name__}:{getattr(exc, 'sqlite_errorname', '') or 'err'}"
        stop_ev.wait(timeout=15)
        print(json.dumps({"state": "done", "acquisitions": acqs, "error": error}), flush=True)


def _send(proc, payload):
    proc.stdin.write(json.dumps(payload) + "\n")
    proc.stdin.flush()


def _recv(proc):
    line = proc.stdout.readline()
    if not line:
        raise RuntimeError("contender_eof")
    return json.loads(line)


def _load_runtime():
    sys.path.insert(0, str(ROOT / "unharness"))
    import runtime as rt
    return rt


def _run_trial(rt, proc, folder, trial_id, scenario, mode, block_idx, rep_idx, cfg, timeout_override=None):
    db_path = folder / f"{trial_id}.db"
    rt.Control(db_path)
    with closing(sqlite3.connect(db_path)) as chk:
        journal_mode = chk.execute("PRAGMA journal_mode").fetchone()[0]
    short = mode == "short"
    rec = {
        "lock_start_ns": None,
        "lock_end_ns": None,
        "exit_start_ns": None,
        "exit_end_ns": None,
        "busy_timeout_seen": None,
        "in_tx_on_error": False,
        "in_tx_after_exit": False,
        "error_name": None,
    }
    orig_lock_step = rt.lock_step
    orig_connect = sqlite3.connect

    class TimedConnection(sqlite3.Connection):
        def __exit__(self, *exc):
            rec["exit_start_ns"] = time.perf_counter_ns()
            try:
                return super().__exit__(*exc)
            finally:
                rec["exit_end_ns"] = time.perf_counter_ns()
                rec["in_tx_after_exit"] = bool(self.in_transaction)

    def connect_wrapper(*args, **kwargs):
        if timeout_override is not None:
            kwargs["timeout"] = timeout_override
        return orig_connect(*args, **kwargs, factory=TimedConnection)

    def lock_wrapper(db, key=None, *args, **kwargs):
        if key is None:
            rec["busy_timeout_seen"] = db.execute("PRAGMA busy_timeout").fetchone()[0]
        rec["lock_start_ns"] = time.perf_counter_ns()
        try:
            res = orig_lock_step(db, key, *args, **kwargs)
        except sqlite3.OperationalError as exc:
            rec["lock_end_ns"] = time.perf_counter_ns()
            rec["in_tx_on_error"] = bool(db.in_transaction)
            rec["error_name"] = getattr(exc, "sqlite_errorname", None) or "OPERATIONAL_ERROR"
            raise
        rec["lock_end_ns"] = time.perf_counter_ns()
        return res

    driver = SimpleNamespace(**vars(sqlite3))
    driver.connect = connect_wrapper
    contender_used = scenario != "control"
    contender_err = None
    acqs = []
    outcome = "ok"

    try:
        if contender_used:
            _send(proc, {"cmd": "start", "db": str(db_path), **cfg})
            locked = _recv(proc)
            if locked.get("state") != "locked":
                raise RuntimeError(locked.get("error") or "contender_not_locked")
            _send(proc, {"cmd": "go"})
        with patch.object(rt, "sqlite3", driver), patch.object(rt, "lock_step", lock_wrapper):
            try:
                with rt.transaction(db_path, short=short) as db:
                    db.execute(
                        "INSERT INTO tasks(ns,actor,op,ticket) VALUES('probe','waiter',?,'ok')",
                        (trial_id,),
                    )
            except sqlite3.OperationalError as exc:
                err_name = rec["error_name"] or getattr(exc, "sqlite_errorname", None) or "OPERATIONAL_ERROR"
                rec["error_name"] = err_name
                outcome = "busy" if "BUSY" in err_name else "error"
            except Exception as exc:
                rec["error_name"] = type(exc).__name__
                outcome = "error"
    finally:
        if contender_used:
            _send(proc, {"cmd": "stop"})
            done = _recv(proc)
            acqs = done.get("acquisitions", [])
            contender_err = done.get("error")

    with closing(sqlite3.connect(db_path)) as chk:
        inserted = chk.execute(
            "SELECT count(*) FROM tasks WHERE ns='probe' AND actor='waiter' AND op=?",
            (trial_id,),
        ).fetchone()[0]

    lock_start = rec["lock_start_ns"]
    lock_end = rec["lock_end_ns"]
    wait_ms = _round_ms(lock_end - lock_start) if lock_start is not None and lock_end is not None else None
    hold_ms = (
        _round_ms(rec["exit_start_ns"] - lock_end)
        if outcome == "ok" and lock_end is not None and rec["exit_start_ns"] is not None
        else None
    )
    commit_ms = (
        _round_ms(rec["exit_end_ns"] - rec["exit_start_ns"])
        if outcome == "ok" and rec["exit_start_ns"] is not None and rec["exit_end_ns"] is not None
        else None
    )
    during_wait = [
        a for a in acqs[1:]
        if lock_start is not None and lock_end is not None and lock_start < a["acq_ns"] < lock_end
    ]
    in_wait = (([acqs[0]] if acqs else []) + during_wait) if (lock_start is not None and lock_end is not None) else []
    overtakes = len(during_wait)
    return {
        "trial_id": trial_id,
        "scenario": scenario,
        "mode": mode,
        "block": block_idx,
        "repeat": rep_idx,
        "journal_mode": journal_mode,
        "busy_timeout_ms": rec["busy_timeout_seen"],
        "outcome": outcome,
        "error_code": rec["error_name"],
        "in_transaction_on_error": rec["in_tx_on_error"],
        "in_transaction_after_exit": rec["in_tx_after_exit"],
        "inserted_rows": inserted,
        "wait_ms": wait_ms,
        "hold_ms": hold_ms,
        "commit_ms": commit_ms,
        "overtakes": overtakes if contender_used else 0,
        "contender_wait_acquisitions": len(in_wait),
        "contender_hold_ms": _stats([a["hold_ms"] for a in in_wait]),
        "contender_commit_ms": _stats([a["commit_ms"] for a in in_wait]),
        "contender_error": contender_err,
    }


def _check_invariants(trials, expected_count, expected_timeout_ms=TIMEOUT_SEC * 1000):
    failures = []
    if len(trials) != expected_count:
        failures.append(f"trial_count:{len(trials)}!={expected_count}")
    for t in trials:
        tid = t["trial_id"]
        if t["journal_mode"] != "delete":
            failures.append(f"{tid}:journal_mode:{t['journal_mode']}")
        if t["busy_timeout_ms"] != expected_timeout_ms:
            failures.append(f"{tid}:busy_timeout:{t['busy_timeout_ms']}")
        if t["contender_error"] is not None:
            failures.append(f"{tid}:contender_error:{t['contender_error']}")
        if t["outcome"] == "ok":
            if t["inserted_rows"] != 1:
                failures.append(f"{tid}:ok_rows:{t['inserted_rows']}")
            if t["wait_ms"] is None or t["hold_ms"] is None or t["commit_ms"] is None:
                failures.append(f"{tid}:missing_ok_timings")
        else:
            if t["inserted_rows"] != 0:
                failures.append(f"{tid}:fail_rows:{t['inserted_rows']}")
            if t["wait_ms"] is None:
                failures.append(f"{tid}:missing_fail_wait_ms")
            if t["in_transaction_on_error"] or t["in_transaction_after_exit"]:
                failures.append(f"{tid}:left_in_transaction")
    return failures


def _summarize(trials):
    out = {}
    scenarios = sorted({t["scenario"] for t in trials})
    for sc in scenarios:
        out[sc] = {}
        for mode in MODES:
            rows = [t for t in trials if t["scenario"] == sc and t["mode"] == mode]
            if not rows:
                continue
            ok_rows = [t for t in rows if t["outcome"] == "ok"]
            out[sc][mode] = {
                "n": len(rows),
                "ok": len(ok_rows),
                "busy": sum(1 for t in rows if t["outcome"] == "busy"),
                "error": sum(1 for t in rows if t["outcome"] == "error"),
                "wait_ms": _stats([t["wait_ms"] for t in rows if t["wait_ms"] is not None]),
                "hold_ms": _stats([t["hold_ms"] for t in ok_rows if t["hold_ms"] is not None]),
                "commit_ms": _stats([t["commit_ms"] for t in ok_rows if t["commit_ms"] is not None]),
                "overtakes": _stats([t["overtakes"] for t in rows]),
                "contender_hold_max_ms": _stats(
                    [t["contender_hold_ms"]["max"] for t in rows if t["contender_hold_ms"]["max"] is not None]
                ),
                "contender_commit_max_ms": _stats(
                    [t["contender_commit_ms"]["max"] for t in rows if t["contender_commit_ms"]["max"] is not None]
                ),
            }
    return out


def _start_contender():
    proc = subprocess.Popen(
        [sys.executable, "-B", str(SCRIPT_PATH), "--contender"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        bufsize=1,
    )
    t0 = time.perf_counter_ns()
    _send(proc, {"cmd": "ping"})
    pong = _recv(proc)
    t1 = time.perf_counter_ns()
    sync_ok = pong.get("state") == "pong" and t0 <= pong.get("ns", -1) <= t1
    return proc, sync_ok


def _stop_contender(proc):
    try:
        if proc.poll() is None:
            _send(proc, {"cmd": "quit"})
            proc.wait(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def _abort_token(exc):
    if isinstance(exc, RuntimeError) and str(exc) in ("contender_eof", "contender_not_locked"):
        return str(exc)
    return type(exc).__name__


def _run_suite(plan, blocks, configs, base_sha):
    rt = _load_runtime()
    trials = []
    expected_n = sum(reps for _, reps in plan) * len(MODES) * blocks
    sync_ok = False
    aborted_error = None
    proc = None
    fs_type = "unknown"
    with TemporaryDirectory(prefix="unharness-lock-cmp-") as tmp:
        folder = Path(tmp)
        fs_type = _filesystem_type(folder)
        try:
            proc, sync_ok = _start_contender()
            idx = 0
            for block_idx in range(blocks):
                order = MODES if block_idx % 2 == 0 else tuple(reversed(MODES))
                for scenario, reps in plan:
                    for rep_idx in range(reps):
                        for mode in order:
                            idx += 1
                            trial_id = f"t{idx:02d}-{scenario}-{mode}-b{block_idx}-r{rep_idx}"
                            trials.append(
                                _run_trial(rt, proc, folder, trial_id, scenario, mode, block_idx, rep_idx, configs[scenario])
                            )
        except Exception as exc:
            aborted_error = _abort_token(exc)
        finally:
            if proc is not None:
                _stop_contender(proc)
    unrun_count = max(0, expected_n - len(trials))
    failures = _check_invariants(trials, expected_n)
    if aborted_error is not None:
        failures.append(f"aborted:{aborted_error}")
    if not sync_ok:
        failures.append("clock_sync_failed")
    return {
        "schema_version": 1,
        "environment": {
            "os": platform.system(),
            "os_release": platform.release(),
            "os_version": platform.version(),
            "arch": platform.machine(),
            "cpu_count": os.cpu_count(),
            "filesystem": fs_type,
            "python": sys.version.split()[0],
            "sqlite": sqlite3.sqlite_version,
            "journal_mode": "delete",
            "clock_sync_ok": sync_ok,
        },
        "provenance": {
            "main_sha": base_sha or _git_sha("HEAD~1"),
            "head_sha": _git_sha("HEAD"),
            "runtime_sha256": _sha256(RUNTIME_PATH),
            "script_sha256": _sha256(SCRIPT_PATH),
        },
        "config": {
            "timeout_sec": TIMEOUT_SEC,
            "blocks": blocks,
            "plan": {name: reps for name, reps in plan},
            "scenarios": configs,
        },
        "trial_count": len(trials),
        "expected_trial_count": expected_n,
        "unrun_count": unrun_count,
        "aborted_error": aborted_error,
        "invariants_ok": not failures,
        "invariant_failures": failures,
        "summary": _summarize(trials),
        "trials": trials,
    }


def _default_configs():
    return {
        "control": {},
        "hold_short": {"kind": "single", "hold_ms": HOLD_SHORT_MS},
        "hold_over": {"kind": "single", "hold_ms": HOLD_OVER_MS},
        "repeat_write": {"kind": "repeat", "hold_ms": REPEAT_HOLD_MS, "gap_ms": REPEAT_GAP_MS, "cap_ms": REPEAT_CAP_MS},
    }


def _self_test():
    rt = _load_runtime()
    configs = {
        "control": {},
        "hold_short": {"kind": "single", "hold_ms": 20},
        "repeat_write": {"kind": "repeat", "hold_ms": 15, "gap_ms": 1, "cap_ms": 400},
    }
    trials = []
    with TemporaryDirectory(prefix="unharness-lock-selftest-") as tmp:
        folder = Path(tmp)
        proc, sync_ok = _start_contender()
        try:
            assert sync_ok, "clock sync failed"
            for sc, cfg in configs.items():
                for mode in MODES:
                    trials.append(_run_trial(rt, proc, folder, f"st-{sc}-{mode}", sc, mode, 0, 0, cfg))
            busy_rows = [
                _run_trial(
                    rt, proc, folder, f"st-busy-{mode}", "hold_short", mode, 0, 0,
                    {"kind": "single", "hold_ms": 200}, timeout_override=0.05,
                )
                for mode in MODES
            ]
        finally:
            _stop_contender(proc)
    failures = _check_invariants(trials, 6)
    failures += _check_invariants(busy_rows, 2, expected_timeout_ms=50)
    if not all(r["outcome"] == "busy" for r in busy_rows):
        failures.append("self_test_expected_busy")
    payload = json.dumps({"trials": trials, "busy": busy_rows, "fs": _filesystem_type(ROOT)}, ensure_ascii=False)
    for forbidden in (platform.node(), str(ROOT), chr(64)):
        if forbidden and forbidden in payload:
            failures.append("self_test_leaked_metadata")
    if (ROOT / "tools" / "check_public.py").is_file():
        sys.path.insert(0, str(ROOT / "tools"))
        import check_public
        hits = check_public.inspect_text(payload)
        if hits:
            failures.append(f"check_public:{sorted(hits)}")
    if failures:
        print(json.dumps({"self_test": "fail", "failures": failures}))
        return 1
    print(json.dumps({"self_test": "ok", "trials": len(trials), "busy_checks": len(busy_rows)}))
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--contender", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--quick", action="store_true", help="8-trial smoke run with production 3s timeout")
    parser.add_argument("--base-sha", default="")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.contender:
        return _contender_main()
    if args.self_test:
        return _self_test()
    plan, blocks = (QUICK_PLAN, 1) if args.quick else (FULL_PLAN, 2)
    result = _run_suite(plan, blocks, _default_configs(), args.base_sha)
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.out:
        args.out.write_text(text, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(text)
    return 0 if result["invariants_ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
