"""Disposable benchmark for Issue #19 on ubuntu and windows runners (do not merge)."""
import argparse
from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import random
import sqlite3
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "unharness"))

import allowance
import placement
import runtime as rt
import supervised
from test_placement import TASK, WEEK, option


def percentile(values, p):
    if not values:
        return None
    s = sorted(values)
    k = (len(s) - 1) * (p / 100.0)
    f = int(k)
    c = min(f + 1, len(s) - 1)
    return round(s[f] + (s[c] - s[f]) * (k - f), 2)


def summarize(records):
    ok = [r for r in records if r["ok"]]
    err_pre = [r for r in records if not r["ok"] and not r["in_tx"]]
    err_in = [r for r in records if not r["ok"] and r["in_tx"]]
    waits = [r["wait_ms"] for r in ok]
    holds = [r["hold_ms"] for r in ok]
    commits = [r["commit_ms"] for r in ok]
    totals = [r["total_ms"] for r in ok]
    return {
        "attempts": len(records),
        "ok": len(ok),
        "err_before_tx": len(err_pre),
        "err_in_tx": len(err_in),
        "wait_ms": {"p50": percentile(waits, 50), "p95": percentile(waits, 95), "max": percentile(waits, 100)},
        "hold_ms": {"p50": percentile(holds, 50), "p95": percentile(holds, 95), "max": percentile(holds, 100)},
        "commit_ms": {"p50": percentile(commits, 50), "p95": percentile(commits, 95), "max": percentile(commits, 100)},
        "total_ms": {"p50": percentile(totals, 50), "p95": percentile(totals, 95), "max": percentile(totals, 100)},
    }


def init_db(path):
    with closing(sqlite3.connect(path, isolation_level=None)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS kv(k INTEGER PRIMARY KEY AUTOINCREMENT, w INTEGER, ts REAL)")


def timed_write(path, worker_id, *, short=False, hold_sec=0.0, timeout=3.0):
    t0 = time.perf_counter()
    in_tx = False
    try:
        with closing(sqlite3.connect(path, timeout=timeout, isolation_level=None)) as db:
            t_wait0 = time.perf_counter()
            rt.lock_step(db, short=short)
            t_acq = time.perf_counter()
            in_tx = db.in_transaction
            db.execute("INSERT INTO kv(w, ts) VALUES(?, ?)", (worker_id, t_acq))
            if hold_sec > 0:
                time.sleep(hold_sec)
            t_commit0 = time.perf_counter()
            db.execute("COMMIT")
            t_commit1 = time.perf_counter()
        t_end = time.perf_counter()
        return {
            "ok": True, "in_tx": False, "worker": worker_id,
            "wait_ms": (t_acq - t_wait0) * 1000.0,
            "hold_ms": (t_commit0 - t_acq) * 1000.0,
            "commit_ms": (t_commit1 - t_commit0) * 1000.0,
            "total_ms": (t_end - t0) * 1000.0,
        }
    except sqlite3.OperationalError:
        t_end = time.perf_counter()
        return {
            "ok": False, "in_tx": in_tx, "worker": worker_id,
            "wait_ms": (t_end - t0) * 1000.0,
            "hold_ms": 0.0, "commit_ms": 0.0,
            "total_ms": (t_end - t0) * 1000.0,
        }


def run_s1_matrix(tmp):
    out = {}
    for mode_name, use_io, multi_db in (
        ("single_db_no_load", False, False),
        ("single_db_separate_file_io", True, False),
        ("three_independent_dbs", False, True),
    ):
        out[mode_name] = {}
        for short in (False, True):
            label = "short_5ms" if short else "default_busy_timeout"
            dbs = [Path(tmp) / f"s1_{mode_name}_{label}_{i}.db" for i in range(3 if multi_db else 1)]
            for d in dbs:
                init_db(d)
            stop_io = threading.Event()
            io_path = Path(tmp) / f"io_noise_{label}.bin"
            io_writes = [0]

            def io_churn():
                buf = b"x" * (1024 * 1024)
                while not stop_io.is_set():
                    with open(io_path, "wb") as f:
                        f.write(buf)
                        f.flush()
                        os.fsync(f.fileno())
                    io_writes[0] += 1

            io_th = None
            if use_io:
                io_th = threading.Thread(target=io_churn, daemon=True)
                io_th.start()

            records = []
            lock = threading.Lock()
            barrier = threading.Barrier(9)

            def worker(wid):
                target_db = dbs[wid % len(dbs)]
                barrier.wait()
                local = [timed_write(target_db, wid, short=short, hold_sec=0.002) for _ in range(12)]
                with lock:
                    records.extend(local)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(9)]
            t0 = time.perf_counter()
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            wall_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            if io_th:
                stop_io.set()
                io_th.join(5)
                if io_path.exists():
                    io_path.unlink()

            summary = summarize(records)
            summary["wall_ms"] = wall_ms
            summary["io_fsyncs"] = io_writes[0]
            out[mode_name][label] = summary
    return out


def run_s2_short_lock_starvation(tmp):
    out = {}
    for short in (False, True):
        label = "short_5ms" if short else "default_busy_timeout"
        db_path = Path(tmp) / f"s2_{label}.db"
        init_db(db_path)
        stop = threading.Event()
        bg_counts = [0] * 8

        def churn(idx):
            while not stop.is_set():
                r = timed_write(db_path, idx, short=False, hold_sec=0.008, timeout=3.0)
                if r["ok"]:
                    bg_counts[idx] += 1

        bg = [threading.Thread(target=churn, args=(i,), daemon=True) for i in range(8)]
        for th in bg:
            th.start()
        time.sleep(0.05)

        target_records = [timed_write(db_path, 99, short=short, hold_sec=0.002, timeout=3.0) for _ in range(15)]
        stop.set()
        for th in bg:
            th.join(5)

        summary = summarize(target_records)
        summary["bg_skew_max_min_ratio"] = round(max(bg_counts) / max(1, min(bg_counts)), 2)
        out[label] = summary
    return out


def run_s3_long_hold(tmp):
    out = {}
    for hold_sec in (1.5, 3.5):
        key = f"hold_{hold_sec}s"
        out[key] = {}
        for short in (False, True):
            label = "short_5ms" if short else "default_busy_timeout"
            db_path = Path(tmp) / f"s3_{key}_{label}.db"
            init_db(db_path)
            held = threading.Event()

            def holder():
                with closing(sqlite3.connect(db_path, timeout=3.0, isolation_level=None)) as db:
                    rt.lock_step(db, short=short)
                    held.set()
                    db.execute("INSERT INTO kv(w, ts) VALUES(?, ?)", (0, time.perf_counter()))
                    time.sleep(hold_sec)
                    db.execute("COMMIT")

            ht = threading.Thread(target=holder)
            ht.start()
            held.wait(5)
            time.sleep(0.05)

            waiter_recs = []
            lock = threading.Lock()

            def waiter(wid):
                rec = timed_write(db_path, wid, short=short, hold_sec=0.002, timeout=3.0)
                with lock:
                    waiter_recs.append(rec)

            ws = [threading.Thread(target=waiter, args=(i + 1,)) for i in range(4)]
            for w in ws:
                w.start()
            for w in ws:
                w.join()
            ht.join()
            with closing(sqlite3.connect(db_path)) as db:
                row_count = db.execute("SELECT count(*) FROM kv").fetchone()[0]
            s = summarize(waiter_recs)
            s["committed_rows"] = row_count
            out[key][label] = s
    return out


def run_s4_revoke_and_expiry(tmp):
    out = {}
    db_place = Path(tmp) / "s4_place.db"
    ledger = allowance.Ledger(db_place)
    w = replace(WEEK, tenant="t", contract="c")
    ledger.configure(w, allowance.Policy(cap=10))
    cand = option(w, task=TASK)
    held = threading.Event()
    clock_val = [cand.proof.expires_at - 10]

    def hold_ledger():
        with rt.transaction(db_place) as db:
            held.set()
            time.sleep(0.4)
            clock_val[0] = cand.proof.expires_at + 5

    ht = threading.Thread(target=hold_ledger)
    ht.start()
    held.wait(5)
    t0 = time.perf_counter()
    res_place = placement.place(ledger, TASK, [cand], lambda: clock_val[0], reserve=True)
    place_wait_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    ht.join()
    with closing(sqlite3.connect(db_place)) as db:
        portions = db.execute("SELECT count(*) FROM portions").fetchone()[0]
    out["place_expiry_during_wait"] = {
        "wait_ms": place_wait_ms,
        "result_route": res_place.get("route"),
        "portions_committed": portions,
    }

    revoke_cmp = {}
    for use_short in (False, True):
        label = "short_5ms_current" if use_short else "default_busy_timeout"
        db_rev = Path(tmp) / f"s4_rev_{label}.db"
        ctrl = rt.Control(db_rev)
        plan = {"plan": "p1"}
        snap = {"run": "r1", "plan": rt.revision(plan), "as_of": 1}
        tickets = []
        for i in range(10):
            t = rt.Ticket("t", "c", "p", "worker", f"op-{i}", "r1",
                          rt.revision(plan), "base", "test", "route", f"res-{i}", "pool")
            ctrl.register(t)
            if i == 0:
                ctrl.publish(t, plan, snap)
            ctrl.grant(t, enabled=True, expires=rt.now_ms() + 60000)
            tickets.append(t)
        ctrl.limit(tickets[0], 20)

        stop = threading.Event()

        def busy_writer():
            while not stop.is_set():
                try:
                    with rt.transaction(db_rev) as db:
                        db.execute("UPDATE budgets SET capacity=capacity WHERE ns=?", (tickets[0].namespace,))
                        time.sleep(0.01)
                except sqlite3.OperationalError:
                    pass

        bgs = [threading.Thread(target=busy_writer, daemon=True) for _ in range(6)]
        for b in bgs:
            b.start()
        time.sleep(0.05)

        latencies, errs = [], 0
        for t in tickets:
            t0 = time.perf_counter()
            try:
                with rt.transaction(db_rev, short=use_short) as db:
                    db.execute("UPDATE live SET enabled=0 WHERE ns=? AND run=? AND step=? AND binding=?",
                               (t.namespace, t.run, t.step, t.encode()))
                latencies.append((time.perf_counter() - t0) * 1000.0)
            except sqlite3.OperationalError:
                errs += 1
        stop.set()
        for b in bgs:
            b.join(5)
        revoke_cmp[label] = {
            "attempts": len(tickets), "ok": len(latencies), "errors": errs,
            "p50_ms": percentile(latencies, 50), "p95_ms": percentile(latencies, 95),
            "max_ms": percentile(latencies, 100),
        }
    out["revoke_under_contention"] = revoke_cmp
    return out


def run_s5_realistic_9_parallel(tmp):
    out = {}
    for ledger_short in (False, True):
        label = "all_short_5ms" if ledger_short else "current_mixed"
        db_path = Path(tmp) / f"s5_{label}.db"
        ledger = allowance.Ledger(db_path)
        w = replace(WEEK, tenant="t", contract="c")
        ledger.configure(w, allowance.Policy(cap=500))
        ctrl = rt.Control(db_path)
        plan = {"plan": "p-live"}
        snap = {"run": "r-live", "plan": rt.revision(plan), "as_of": 1}

        ops = []
        for wid in range(9):
            for seq in range(5):
                op_id = f"w{wid}-op{seq}"
                t = rt.Ticket("t", "c", "p", f"worker-{wid}", op_id, "r-live",
                              rt.revision(plan), "base", "test", "route", f"res-{op_id}", "pool")
                ctrl.register(t)
                if wid == 0 and seq == 0:
                    ctrl.publish(t, plan, snap)
                ctrl.grant(t, enabled=True, expires=rt.now_ms() + 60000)
                ops.append((wid, seq, t))
        ctrl.limit(ops[0][2], 500)

        orig_tx = rt.transaction

        def patched_tx(path, *, short=False):
            return orig_tx(path, short=True if ledger_short else short)

        worker_recs, monitor_recs = [], []
        lock = threading.Lock()
        stop_mon = threading.Event()

        def monitor_balance():
            while not stop_mon.is_set():
                t0 = time.perf_counter()
                try:
                    ledger.balance(w, 10)
                    ok = True
                except sqlite3.OperationalError:
                    ok = False
                ms = (time.perf_counter() - t0) * 1000.0
                with lock:
                    monitor_recs.append({"ok": ok, "kind": "balance", "wait_ms": ms, "hold_ms": 0.0,
                                         "commit_ms": 0.0, "total_ms": ms, "in_tx": False})
                time.sleep(0.08)

        def monitor_status():
            rx = rt.Receiver(db_path, "t", "c", "p", "worker-0", verify=lambda: "base")
            while not stop_mon.is_set():
                t0 = time.perf_counter()
                st = rx.status("w0-op0")
                ms = (time.perf_counter() - t0) * 1000.0
                with lock:
                    monitor_recs.append({"ok": st.get("state") != "reconcile", "kind": "status",
                                         "wait_ms": ms, "hold_ms": 0.0, "commit_ms": 0.0,
                                         "total_ms": ms, "in_tx": False})
                time.sleep(0.08)

        def run_worker(wid):
            rng = random.Random(1000 + wid)
            my_ops = [(seq, t) for w_i, seq, t in ops if w_i == wid]
            for seq, t in my_ops:
                time.sleep(rng.uniform(0.04, 0.14))
                task = replace(TASK, tenant="t", contract="c", project="p", operation=t.operation)
                cand = option(w, task=task)
                t0 = time.perf_counter()
                try:
                    p_res = placement.place(ledger, task, [cand], lambda: 10, reserve=True)
                    t1 = time.perf_counter()
                    time.sleep(rng.uniform(0.02, 0.06))
                    t2 = time.perf_counter()
                    if p_res.get("route"):
                        ledger.settle(task.key(), {w: 1}, 11)
                    t3 = time.perf_counter()
                    rec = {"ok": True, "in_tx": False, "worker": wid,
                           "wait_ms": (t1 - t0) * 1000.0, "hold_ms": (t3 - t2) * 1000.0,
                           "commit_ms": 0.0, "total_ms": ((t1 - t0) + (t3 - t2)) * 1000.0}
                except sqlite3.OperationalError:
                    ms = (time.perf_counter() - t0) * 1000.0
                    rec = {"ok": False, "in_tx": False, "worker": wid,
                           "wait_ms": ms, "hold_ms": 0.0, "commit_ms": 0.0, "total_ms": ms}
                with lock:
                    worker_recs.append(rec)

        with (patch.object(allowance, "transaction", side_effect=patched_tx),
              patch.object(placement, "transaction", side_effect=patched_tx)):
            m1 = threading.Thread(target=monitor_balance, daemon=True)
            m2 = threading.Thread(target=monitor_status, daemon=True)
            m1.start()
            m2.start()
            ws = [threading.Thread(target=run_worker, args=(i,)) for i in range(9)]
            t_start = time.perf_counter()
            for th in ws:
                th.start()
            for th in ws:
                th.join()
            wall_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
            stop_mon.set()
            m1.join(5)
            m2.join(5)

        bal_recs = [r for r in monitor_recs if r["kind"] == "balance"]
        st_recs = [r for r in monitor_recs if r["kind"] == "status"]
        with closing(sqlite3.connect(db_path)) as db:
            settled_n = db.execute("SELECT count(*) FROM portions WHERE settled IS NOT NULL").fetchone()[0]
            unsettled_n = db.execute("SELECT count(*) FROM portions WHERE settled IS NULL").fetchone()[0]
        out[label] = {
            "wall_ms": wall_ms,
            "workers": summarize(worker_recs),
            "monitor_balance": summarize(bal_recs),
            "monitor_status": summarize(st_recs),
            "settled_portions": settled_n,
            "unsettled_portions": unsettled_n,
        }
    return out


def run_s6_supervised_pair(tmp):
    """Scenario 6: supervised.py paired-ledger writes (main + .watch) under 6 concurrent writers + recover."""
    db_path = Path(tmp) / "s6_supervised.db"
    ctrl = rt.Control(db_path)
    tickets = []
    for i in range(12):
        run_id = f"r-sup-{i}"
        plan = {"plan": f"p-sup-{i}"}
        snap = {"run": run_id, "plan": rt.revision(plan), "as_of": 1}
        t = rt.Ticket("t", "c", "p", "worker", f"sup-op-{i}", run_id,
                      rt.revision(plan), "base", "test", "route", f"sup-res-{i}", "pool")
        ctrl.register(t)
        ctrl.publish(t, plan, snap)
        ctrl.grant(t, enabled=True, expires=rt.now_ms() + 60000)
        tickets.append(t)
    ctrl.limit(tickets[0], 50)

    watch = supervised.Watch(db_path, owner="supervisor", receiver=9876)
    # Initialize paired .watch ledger with the first claim before parallel writers contend on both files.
    with rt.transaction(db_path, short=True) as db:
        watch.claim(db, tickets[0])
        db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'running',100,NULL,NULL)",
                   (tickets[0].namespace, tickets[0].actor, tickets[0].operation,
                    tickets[0].pool, tickets[0].reservation))
        watch.write(db, tickets[0], "phase='exited',child=?,started=100,ended=110,code=0,outcome='finished'", 2000)

    recs = []
    lock = threading.Lock()
    barrier = threading.Barrier(6)

    def worker(wid):
        barrier.wait()
        local = []
        for idx in (wid * 2, wid * 2 + 1):
            if idx == 0:
                continue
            t = tickets[idx]
            t0 = time.perf_counter()
            try:
                with rt.transaction(db_path, short=True) as db:
                    watch.claim(db, t)
                    db.execute("INSERT INTO launches VALUES(?,?,?,?,?,'running',100,NULL,NULL)",
                               (t.namespace, t.actor, t.operation, t.pool, t.reservation))
                    watch.write(db, t, "phase='exited',child=?,started=100,ended=110,code=0,outcome='finished'",
                                2000 + idx)
                ms = (time.perf_counter() - t0) * 1000.0
                local.append({"ok": True, "in_tx": False, "wait_ms": ms, "hold_ms": 0.0,
                              "commit_ms": 0.0, "total_ms": ms})
            except sqlite3.OperationalError:
                ms = (time.perf_counter() - t0) * 1000.0
                local.append({"ok": False, "in_tx": False, "wait_ms": ms, "hold_ms": 0.0,
                              "commit_ms": 0.0, "total_ms": ms})
        with lock:
            recs.extend(local)

    ws = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
    for th in ws:
        th.start()
    for th in ws:
        th.join()

    proc = SimpleNamespace(pid=9876, wait=lambda: 75)
    t_rec0 = time.perf_counter()
    with (patch.object(supervised.signal, "SIGKILL", 9, create=True),
          patch.object(rt, "baseline", return_value="base"),
          patch.object(rt, "route", return_value={"steps": {"test": {"state": "unstarted", "action": "candidate"}}})):
        watch.recover(proc, set())
    recover_ms = round((time.perf_counter() - t_rec0) * 1000.0, 2)

    with closing(sqlite3.connect(db_path, timeout=3)) as db:
        finished = db.execute("SELECT count(*) FROM launches WHERE state='finished'").fetchone()[0]
        paired_ok = rt.check_pair(db)

    return {
        "pair_writes": summarize(recs),
        "recover_ms": recover_ms,
        "recovered_finished": finished,
        "pair_consistent": bool(paired_ok),
    }


def evaluate_criteria(run_data):
    s5 = run_data["s5_realistic_9_parallel"]["current_mixed"]
    w = s5["workers"]
    mb = s5["monitor_balance"]
    ms = s5["monitor_status"]
    s6 = run_data["s6_supervised_pair"]
    no_errors = (w["err_before_tx"] == 0 and w["err_in_tx"] == 0
                 and mb["err_before_tx"] == 0 and ms["err_before_tx"] == 0
                 and s6["pair_writes"]["err_before_tx"] == 0 and s6["pair_consistent"])
    place_p95_ok = (w["wait_ms"]["p95"] is not None and w["wait_ms"]["p95"] <= 300.0)
    no_leak = (s5["unsettled_portions"] == 0 and s5["settled_portions"] == 45
               and run_data["s4_revoke_and_expiry"]["place_expiry_during_wait"]["portions_committed"] == 0
               and s6["recovered_finished"] == 12)
    return {
        "s5_no_errors": no_errors,
        "s5_place_p95_le_300ms": place_p95_ok,
        "no_unsettled_or_double": no_leak,
        "keep_policy": bool(no_errors and place_p95_ok and no_leak),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()
    runs = []
    for idx in range(args.runs):
        t0 = time.perf_counter()
        with tempfile.TemporaryDirectory() as tmp:
            data = {
                "run": idx + 1,
                "s1_multi_writer_matrix": run_s1_matrix(tmp),
                "s2_short_lock_starvation": run_s2_short_lock_starvation(tmp),
                "s3_long_hold": run_s3_long_hold(tmp),
                "s4_revoke_and_expiry": run_s4_revoke_and_expiry(tmp),
                "s5_realistic_9_parallel": run_s5_realistic_9_parallel(tmp),
                "s6_supervised_pair": run_s6_supervised_pair(tmp),
            }
        data["criteria"] = evaluate_criteria(data)
        data["elapsed_s"] = round(time.perf_counter() - t0, 2)
        runs.append(data)

    report = {
        "env": {
            "os": sys.platform,
            "python": sys.version.split()[0],
            "sqlite": sqlite3.sqlite_version,
            "cpu_count": os.cpu_count(),
        },
        "criteria_spec": {
            "s5_no_errors": "0 errors across 9 workers + 2 monitors + supervised pair",
            "s5_place_p95_le_300ms": "place wait p95 <= 300ms (10% of 3000ms limit)",
            "no_unsettled_or_double": "0 unsettled portions, 45/45 settled, 0 portions on expiry, 12/12 recovered",
        },
        "runs": runs,
        "all_runs_keep_policy": all(r["criteria"]["keep_policy"] for r in runs),
    }
    print("JSON_BEGIN")
    print(json.dumps(report, ensure_ascii=True))
    print("JSON_END")


if __name__ == "__main__":
    main()
