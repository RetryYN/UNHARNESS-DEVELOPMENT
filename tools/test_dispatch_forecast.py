"""Tests for advisory review-concurrency forecasting (synthetic data only)."""
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
for sub in ("experiments/lead_time", "tools", "unharness"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

import allowance  # noqa: E402
import dispatch_forecast as df  # noqa: E402


def _make_allowance_db(path, *, remaining=10, blocked=False, protect=False, fresh_until=8_000_000_000_000):
    ledger = allowance.Ledger(path)
    w = allowance.Window("t", "c", "s", "p", "weekly", 1000, 9_000_000_000_000, "units")
    ledger.configure(w, allowance.Policy(cap=200, protect=protect))
    ledger.observe(w, allowance.Reading(checked=2000, fresh_until=fresh_until,
                                        remaining=remaining, blocked=blocked))
    return {
        "db_path": str(path),
        "window": {
            "tenant": w.tenant, "contract": w.contract, "source": w.source,
            "pool": w.pool, "kind": w.kind, "start": w.start, "end": w.end, "unit": w.unit,
        },
    }


def _write_receipt(root, name, pr_file, rows, md_name=None, md_text=""):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / pr_file).write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    if md_name:
        (d / md_name).write_text(md_text, encoding="utf-8")
    return d


def _base_board():
    return {
        "workers": ["beta"], "observed": {},
        "tasks": [{"id": "T-1", "title": "Review", "state": "open", "priority": 1,
                   "registered": "2027-02-01T08:00:00+00:00", "owners": ["beta"]}],
    }


def _base_receipts(root, *, count=2, at="2027-02-01T09:30:00Z", duration_sec=1500, result="pass"):
    dirs = []
    # 1500s = 25m -> 09:05:00Z to 09:30:00Z
    start_m = 30 - duration_sec // 60
    start_iso = f"2027-02-01T09:{start_m:02d}:00Z" if 0 <= start_m < 60 else "2027-02-01T09:00:00Z"
    end_iso = "2027-02-01T09:30:00Z" if 0 <= start_m < 60 else "2027-02-01T09:25:00Z"
    for i in range(1, count + 1):
        md_name = f"r{i}.md"
        d = _write_receipt(
            root, f"r{i}-r1", f"{100 + i}.jsonl",
            [{"kind": "external", "pr": 100 + i, "head": f"h{i}", "at": at, "family": "Claude",
              "verified": True, "revoked": False, "result": result, "source": md_name, "id": f"e{i}"}],
            md_name, f"開始時刻: {start_iso}\n判定時刻: {end_iso}\n",
        )
        dirs.append(d)
    return dirs


def _base_control(allow_cfg, *, tolerance=None, **overrides):
    cfg = {
        "thresholds": {
            "min_samples": 2,
            "min_duration_samples": 2,
            "max_age_seconds": 3600,
            "tolerance": tolerance if tolerance is not None else {"review_pending": 0.1, "merged": 0.1},
        },
        "evidence_context": {"environment": "env-a", "revision": "rev-1"},
        "allowance": allow_cfg,
        "terms": {
            "target": "cohort-a",
            "revision": "rev-1",
            "environment": "env-a",
            "window": ["2027-02-01T10:00:00Z", "2027-02-01T11:00:00Z"],
            "review_seconds": 1500,
            "work": [
                {"arrival": 0, "authors": ["alpha"], "merge_ready": 1500},
                {"arrival": 0, "authors": ["alpha"], "merge_ready": 1500},
                {"arrival": 0, "authors": ["alpha"], "merge_ready": 1500},
            ],
        },
        "candidates": [
            {"beta": 0},
            {"beta": 1},
            {"beta": 2},
        ],
    }
    cfg.update(overrides)
    return cfg


def _snapshot(paths):
    return {str(p): p.read_bytes() for p in paths}


class DispatchForecastTest(unittest.TestCase):
    FIXED = "2027-02-01T09:45:00Z"

    def _fixture(self, tmp):
        root = Path(tmp)
        allow = _make_allowance_db(root / "quota.db", remaining=10)
        dirs = _base_receipts(root / "receipts")
        ctrl = _base_control(allow)
        return root, ctrl, dirs, _base_board()

    def test_recommend_scope_assumptions_ranking_and_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, ctrl, dirs, board = self._fixture(tmp)
            out = df.advise(ctrl, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out["mode"], "advisory")
            self.assertEqual(out["scope"], "review_concurrency_only")
            self.assertIn("authoring", out["note"].lower())
            self.assertEqual(out["assumptions"]["reference"], "experiments/lead_time/README.md")
            self.assertTrue(out["assumptions"]["first_review_only"])
            self.assertEqual(out["status"], "recommend")
            self.assertEqual(out["recommended_slots"], {"beta": 2})
            self.assertEqual(out["thresholds"], ctrl["thresholds"])
            self.assertEqual(len(out["candidates"]), 3)
            self.assertEqual([c["total_slots"] for c in out["candidates"]], [2, 1, 0])
            self.assertIn("prediction", out["candidates"][1])
            self.assertEqual(out["evidence"]["receipt_dirs"], ["r1-r1", "r2-r1"])
            self.assertEqual(len(out["evidence"]["counted_records"]), 2)
            self.assertEqual(out["evidence"]["counted_records"][0]["pr"], 101)
            self.assertEqual(out["evidence"]["by_family"]["claude"]["counted"], 2)
            self.assertEqual(out["duration_check"]["source"], "terms_matched_receipts_median")
            self.assertEqual(out["duration_check"]["diff_seconds"], 0.0)
            self.assertEqual(out["next_work"]["assigned"], {"beta": "T-1"})

    def test_m1_freshness_boundaries_and_future_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            allow = _make_allowance_db(root / "quota.db", remaining=10)
            board = _base_board()

            # 99 stale (2020) + 1 fresh with min_samples=50 -> hold.
            stale_rows = [
                {"kind": "external", "pr": i, "head": f"h{i}", "at": "2020-01-01T00:00:00Z", "family": "Claude",
                 "verified": True, "revoked": False, "result": "pass", "source": "a.md", "id": f"s{i}"}
                for i in range(1, 100)
            ]
            d_stale = _write_receipt(root / "m1a", "r-old", "old.jsonl", stale_rows,
                                     "a.md", "開始時刻: 2027-02-01T09:05:00Z\n判定時刻: 2027-02-01T09:30:00Z\n")
            d_fresh = _write_receipt(root / "m1a", "r-new", "new.jsonl", [
                {"kind": "external", "pr": 200, "head": "hn", "at": "2027-02-01T09:30:00Z", "family": "Claude",
                 "verified": True, "revoked": False, "result": "pass", "source": "b.md", "id": "sn"},
            ], "b.md", "開始時刻: 2027-02-01T09:05:00Z\n判定時刻: 2027-02-01T09:30:00Z\n")
            ctrl = _base_control(allow)
            ctrl["thresholds"]["min_samples"] = 50
            out = df.advise(ctrl, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=[d_stale, d_fresh])
            self.assertEqual(out["status"], "hold")
            self.assertEqual(out["evidence"]["counted"], 100)
            self.assertEqual(out["evidence"]["fresh_counted"], 1)
            self.assertIn("insufficient_fresh_samples", out["hold_reasons"])

            # Future timestamp (4 years ahead) -> hold with future_evidence.
            d_fut = _base_receipts(root / "m1b", count=2, at="2031-02-01T09:30:00Z")
            ctrl2 = _base_control(allow)
            out_fut = df.advise(ctrl2, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=d_fut)
            self.assertEqual(out_fut["status"], "hold")
            self.assertIn("future_evidence", out_fut["hold_reasons"])

            # Exact age boundary (now - at == max_age_seconds) -> recommend; 1s older -> hold.
            d_exact = _base_receipts(root / "m1c", count=2, at="2027-02-01T08:45:00Z")
            out_ok = df.advise(ctrl2, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=d_exact)
            self.assertEqual(out_ok["status"], "recommend")

            # Exact sample count boundary (fresh_counted == min_samples - 1) -> hold.
            ctrl_s3 = _base_control(allow)
            ctrl_s3["thresholds"]["min_samples"] = 3
            out_s3 = df.advise(ctrl_s3, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=d_exact)
            self.assertEqual(out_s3["status"], "hold")
            self.assertIn("insufficient_fresh_samples", out_s3["hold_reasons"])

            d_over = _base_receipts(root / "m1d", count=2, at="2027-02-01T08:44:59Z")
            out_over = df.advise(ctrl2, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=d_over)
            self.assertEqual(out_over["status"], "hold")
            self.assertIn("insufficient_fresh_samples", out_over["hold_reasons"])

            # Missing receipts -> missing_observed_at + insufficient_fresh_samples.
            out_empty = df.advise(ctrl2, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=[])
            self.assertEqual(out_empty["status"], "hold")
            self.assertIn("missing_observed_at", out_empty["hold_reasons"])
            self.assertIn("insufficient_fresh_samples", out_empty["hold_reasons"])

    def test_m2_duration_samples_mismatch_median_and_invalid_seconds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, ctrl, dirs, board = self._fixture(tmp)

            # 0 duration samples -> hold.
            d_nodur = _write_receipt(root / "nodur", "r1", "1.jsonl", [
                {"kind": "external", "pr": 1, "head": "h1", "at": "2027-02-01T09:30:00Z", "family": "Claude",
                 "verified": True, "revoked": False, "result": "pass", "source": "x.md", "id": "e1"},
                {"kind": "external", "pr": 2, "head": "h2", "at": "2027-02-01T09:31:00Z", "family": "Claude",
                 "verified": True, "revoked": False, "result": "pass", "source": "x.md", "id": "e2"},
            ], "x.md", "no timestamps\n")
            out0 = df.advise(ctrl, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=[d_nodur])
            self.assertEqual(out0["status"], "hold")
            self.assertIn("insufficient_duration_samples", out0["hold_reasons"])
            self.assertIn("missing_duration_evidence", out0["hold_reasons"])

            # Mismatched review_seconds -> hold with diff.
            ctrl_mis = _base_control(ctrl["allowance"])
            ctrl_mis["terms"]["review_seconds"] = 60
            out_mis = df.advise(ctrl_mis, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out_mis["status"], "hold")
            self.assertIn("duration_mismatch", out_mis["hold_reasons"])
            self.assertEqual(out_mis["duration_check"]["diff_seconds"], -1440.0)

            # Omitted review_seconds uses measured median and recommends.
            ctrl_omit = _base_control(ctrl["allowance"])
            del ctrl_omit["terms"]["review_seconds"]
            out_omit = df.advise(ctrl_omit, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out_omit["status"], "recommend")
            self.assertEqual(out_omit["duration_check"]["source"], "receipts_median")
            self.assertEqual(out_omit["duration_check"]["used_seconds"], 1500.0)

            # Invalid review_seconds -> hold (not exception).
            for bad in (0, -10, True, float("nan")):
                ctrl_bad = _base_control(ctrl["allowance"])
                ctrl_bad["terms"]["review_seconds"] = bad
                out_bad = df.advise(ctrl_bad, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
                self.assertEqual(out_bad["status"], "hold")
                self.assertIn("invalid_review_seconds", out_bad["hold_reasons"])

            # Median (not mean): [600, 600, 3000] -> median=600, mean=1400.
            d_med = []
            for idx, mins in enumerate((10, 10, 50), start=1):
                d_med.append(_write_receipt(
                    root / "med", f"dur{idx}", f"{idx}.jsonl",
                    [{"kind": "external", "pr": idx, "head": f"h{idx}", "at": "2027-02-01T09:30:00Z",
                      "family": "Codex", "verified": True, "revoked": False, "result": "pass",
                      "source": f"dur{idx}.md", "id": f"dur{idx}"}],
                    f"dur{idx}.md", f"開始時刻: 2027-02-01T08:00:00Z\n判定時刻: 2027-02-01T08:{mins:02d}:00Z\n",
                ))
            summary = df.summarize_receipts(d_med)
            self.assertEqual(summary["duration_summary"]["value_seconds"], 600.0)

    def test_m3_m7_allowance_unverified_exhausted_capacity_and_wal_no_sidecars(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, ctrl, dirs, board = self._fixture(tmp)

            # Missing or empty allowance -> hold.
            for val in (None, {}):
                c = _base_control(val)
                out = df.advise(c, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
                self.assertEqual(out["status"], "hold")
                self.assertIn("allowance_unverified", out["hold_reasons"])

            # Exhausted (remaining == 0, tests <= 0 vs < 0).
            allow0 = _make_allowance_db(root / "zero.db", remaining=0)
            out0 = df.advise(_base_control(allow0), fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out0["status"], "hold")
            self.assertIn("allowance_exhausted", out0["hold_reasons"])

            # Blocked & stale.
            allow_blk = _make_allowance_db(root / "blk.db", remaining=10, blocked=True)
            out_blk = df.advise(_base_control(allow_blk), fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertIn("allowance_blocked", out_blk["hold_reasons"])

            allow_st = _make_allowance_db(root / "st.db", remaining=10, fresh_until=3000)
            out_st = df.advise(_base_control(allow_st), fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertIn("allowance_not_fresh:stale", out_st["hold_reasons"])

            # Available == 1 < top candidate 2 slots -> allowance_insufficient (and 9999 slots too).
            allow1 = _make_allowance_db(root / "one.db", remaining=1)
            out1 = df.advise(_base_control(allow1), fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out1["status"], "hold")
            self.assertIn("allowance_insufficient", out1["hold_reasons"])

            c9999 = _base_control(allow1, candidates=[{"beta": 1}, {"beta": 9999}])
            out9999 = df.advise(c9999, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out9999["status"], "hold")
            self.assertIn("allowance_insufficient", out9999["hold_reasons"])

            # Available == 2 == top candidate 2 slots -> recommend.
            allow2 = _make_allowance_db(root / "two.db", remaining=2)
            out2 = df.advise(_base_control(allow2), fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out2["status"], "recommend")

            # Corrupt DB -> allowance_unreadable.
            bad_db = root / "bad.db"
            bad_db.write_bytes(b"not a sqlite database file at all")
            allow_bad = dict(allow2, db_path=str(bad_db))
            out_bad = df.advise(_base_control(allow_bad), fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out_bad["status"], "hold")
            self.assertIn("allowance_unreadable", out_bad["hold_reasons"])

            # M7: WAL-mode SQLite DB must hold without creating -wal or -shm sidecars.
            wal_dir = root / "wal_case"
            wal_dir.mkdir()
            wal_db = wal_dir / "wal.db"
            allow_wal = _make_allowance_db(wal_db, remaining=10)
            conn = sqlite3.connect(wal_db)
            try:
                conn.execute("PRAGMA journal_mode=WAL").fetchone()
            finally:
                conn.close()
            # Ensure only main DB file exists before advise.
            for side in (wal_dir / "wal.db-wal", wal_dir / "wal.db-shm"):
                if side.exists():
                    side.unlink()
            before_names = sorted(p.name for p in wal_dir.iterdir())
            before_bytes = wal_db.read_bytes()
            out_wal = df.advise(_base_control(allow_wal), fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out_wal["status"], "hold")
            self.assertIn("allowance_wal_unsupported", out_wal["hold_reasons"])
            self.assertEqual(sorted(p.name for p in wal_dir.iterdir()), before_names)
            self.assertEqual(wal_db.read_bytes(), before_bytes)

    def test_m4_m5_m6_candidates_dominance_ranking_and_family_normalization(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, ctrl, dirs, board = self._fixture(tmp)

            # M4: Single candidate -> hold.
            out_one = df.advise(_base_control(ctrl["allowance"], candidates=[{"beta": 2}]),
                                fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out_one["status"], "hold")
            self.assertIn("insufficient_candidates", out_one["hold_reasons"])

            # M4: Empty / zero-slot candidate -> hold.
            out_zero = df.advise(_base_control(ctrl["allowance"], candidates=[{}, {"beta": 0}]),
                                 fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out_zero["status"], "hold")
            self.assertIn("zero_slot_candidate", out_zero["hold_reasons"])

            # M4/M6: Negative, non-int, duplicate normalized family -> invalid_candidate.
            for bad_cands in ([[{"beta": -1}, {"beta": 2}], [{"beta": 1.5}, {"beta": 2}],
                               [{"Claude": 1, "Claude Code": 1}, {"beta": 2}]]):
                out_inv = df.advise(_base_control(ctrl["allowance"], candidates=bad_cands),
                                    fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
                self.assertEqual(out_inv["status"], "hold")
                self.assertIn("invalid_candidate", out_inv["hold_reasons"])

            # M5 Repro 1: Tradeoff (merged better vs pending better) -> hold.
            d600 = _base_receipts(root / "r600", count=2, duration_sec=600)
            c_trade = _base_control(ctrl["allowance"], candidates=[{"a": 1}, {"b": 1}])
            c_trade["terms"]["review_seconds"] = 600
            c_trade["terms"]["work"] = (
                [{"arrival": 0, "authors": ["b"], "merge_ready": 0}] * 2
                + [{"arrival": 0, "authors": ["a"], "merge_ready": None}] * 5
            )
            out_trade = df.advise(c_trade, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=d600)
            self.assertEqual(out_trade["status"], "hold")
            self.assertIn("indistinguishable_or_tradeoff", out_trade["hold_reasons"])
            # Ranking key 1 (-merged): {"a": 1} (merged=2, pending=5) ranks above {"b": 1} (merged=0, pending=2).
            self.assertEqual(out_trade["candidates"][0]["slots"], {"a": 1})

            # M5 Repro 2: 3rd candidate beats top on pending while merged intervals overlap -> hold.
            # merged/pending: c1=(1.0, 3), c2=(1.0, 4), c3=(0.5, 2) with tolerance pending=0, merged=0.5.
            d_half = _write_receipt(root / "r50", "r1", "1.jsonl", [
                {"kind": "external", "pr": 1, "head": "h1", "at": "2027-02-01T09:30:00Z", "family": "Claude",
                 "verified": True, "revoked": False, "result": "pass", "source": "a.md", "id": "p1"},
                {"kind": "external", "pr": 2, "head": "h2", "at": "2027-02-01T09:31:00Z", "family": "Claude",
                 "verified": True, "revoked": False, "result": "reject", "source": "a.md", "id": "p2"},
            ], "a.md", "開始時刻: 2027-02-01T09:10:00Z\n判定時刻: 2027-02-01T09:20:00Z\n")
            c_3rd = _base_control(ctrl["allowance"], tolerance={"review_pending": 0, "merged": 0.5},
                                  candidates=[{"a": 1, "b": 0}, {"a": 1, "c": 0}, {"b": 1}])
            c_3rd["thresholds"]["min_duration_samples"] = 1
            c_3rd["terms"]["review_seconds"] = 600
            # With a=1: finishes 2 of b's PRs (merge_ready=0 -> merged=1.0), leaves 3 of a's PRs pending -> (1.0, 3).
            # With b=1: finishes 3 of a's PRs (1 merge_ready=0 -> merged=0.5), leaves 2 of b's PRs pending -> (0.5, 2).
            c_3rd["terms"]["work"] = [
                {"arrival": 0, "authors": ["b"], "merge_ready": 0},
                {"arrival": 0, "authors": ["b"], "merge_ready": 0},
                {"arrival": 0, "authors": ["a"], "merge_ready": 0},
                {"arrival": 0, "authors": ["a"], "merge_ready": None},
                {"arrival": 0, "authors": ["a"], "merge_ready": None},
            ]
            # Add a 2nd candidate with (1.0, 4) by using a slower/partial mix: actually {"a":1,"b":0} vs {"a":1,"b":1} isn't (1,4),
            # so use 3 distinct candidates where c1=(1.0, 3), c2=(0.0, 5), c3=(0.5, 2).
            c_3rd["candidates"] = [{"a": 1}, {"c": 0}, {"b": 1}]
            out_3rd = df.advise(c_3rd, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=[d_half])
            self.assertEqual(out_3rd["status"], "hold")
            self.assertIn("indistinguishable_or_tradeoff", out_3rd["hold_reasons"])

            # M12: Merged-only separation (pending equal & overlapping) -> recommend.
            c_m_only = _base_control(ctrl["allowance"], tolerance={"review_pending": 5, "merged": 0.1},
                                     candidates=[{"beta": 1}, {"beta": 2}])
            out_m_only = df.advise(c_m_only, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out_m_only["status"], "recommend")

            # M12: Pending-only separation (merged both 0 & overlapping) -> recommend.
            c_p_only = _base_control(ctrl["allowance"], tolerance={"review_pending": 0.1, "merged": 5},
                                     candidates=[{"beta": 1}, {"beta": 2}])
            c_p_only["terms"]["work"] = [{"arrival": 0, "authors": ["alpha"], "merge_ready": None}] * 3
            out_p_only = df.advise(c_p_only, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out_p_only["status"], "recommend")
            # Ranking key 2 (pending asc): beta=2 (m=0, p=0, slots=2) ranks above beta=1 (m=0, p=1, slots=1).
            self.assertEqual(out_p_only["candidates"][0]["slots"], {"beta": 2})

            # M12: Exact interval endpoint touch (low == high on both metrics) -> hold.
            # beta=2: merged=3, pending=0; beta=1: merged=2, pending=1. With tol=0.5, intervals touch at 2.5 and 0.5.
            c_touch = _base_control(ctrl["allowance"], tolerance={"review_pending": 0.5, "merged": 0.5},
                                    candidates=[{"beta": 1}, {"beta": 2}])
            out_touch = df.advise(c_touch, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out_touch["status"], "hold")
            self.assertIn("indistinguishable_or_tradeoff", out_touch["hold_reasons"])

            # M12: Ranking key 3 (total_slots asc): tie on merged=0 & pending=0, {"zeta": 1} beats {"beta": 2} despite lex order.
            c_rank = _base_control(ctrl["allowance"], tolerance={"review_pending": 0, "merged": 0},
                                   candidates=[{"beta": 2}, {"zeta": 1}])
            c_rank["terms"]["work"] = [
                {"arrival": 0, "authors": ["alpha"], "merge_ready": None},
                {"arrival": 2400, "authors": ["alpha"], "merge_ready": None},
            ]
            out_rank = df.advise(c_rank, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual([c["slots"] for c in out_rank["candidates"]], [{"zeta": 1}, {"beta": 2}])

            # M6: Family alias normalization prevents self-review recommendation.
            c_self = _base_control(ctrl["allowance"], candidates=[{"Claude Code": 0}, {"Claude Code": 3}])
            c_self["terms"]["work"] = [{"arrival": 0, "authors": ["Claude"], "merge_ready": 1500}] * 3
            out_self = df.advise(c_self, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out_self["status"], "hold")
            self.assertIsNone(out_self["recommended_slots"])
            self.assertEqual(out_self["candidates"][0]["forecast"]["merged"]["value"], 0.0)
            self.assertEqual(out_self["candidates"][0]["forecast"]["review_pending"]["value"], 3.0)

    def test_m10_context_and_l5_board_and_thresholds_and_resources(self):
        with tempfile.TemporaryDirectory() as tmp:
            _, ctrl, dirs, board = self._fixture(tmp)

            # M10: Unverified context.
            c_noctx = dict(ctrl)
            del c_noctx["evidence_context"]
            out_noctx = df.advise(c_noctx, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertEqual(out_noctx["status"], "hold")
            self.assertIn("context_unverified", out_noctx["hold_reasons"])

            # M10 / M12: Environment-only mismatch.
            c_env = _base_control(ctrl["allowance"], evidence_context={"environment": "env-other", "revision": "rev-1"})
            out_env = df.advise(c_env, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertIn("context_mismatch", out_env["hold_reasons"])

            # M10 / M12: Revision-only mismatch.
            c_rev = _base_control(ctrl["allowance"], evidence_context={"environment": "env-a", "revision": "rev-other"})
            out_rev = df.advise(c_rev, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertIn("context_mismatch", out_rev["hold_reasons"])

            # L5: Missing board or tasks=None -> board_unavailable.
            out_nb = df.advise(ctrl, fixed_at=self.FIXED, now=self.FIXED, board=None, receipt_dirs=dirs)
            self.assertEqual(out_nb["status"], "hold")
            self.assertIn("board_unavailable", out_nb["hold_reasons"])

            out_nt = df.advise(ctrl, fixed_at=self.FIXED, now=self.FIXED,
                               board={"workers": ["beta"], "observed": {}, "tasks": None}, receipt_dirs=dirs)
            self.assertEqual(out_nt["status"], "hold")
            self.assertIn("board_unavailable", out_nt["hold_reasons"])

            # Missing / invalid required thresholds.
            for key in ("min_samples", "min_duration_samples", "max_age_seconds", "tolerance"):
                c = _base_control(ctrl["allowance"])
                del c["thresholds"][key]
                o = df.advise(c, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
                self.assertEqual(o["status"], "hold")
                self.assertIn(f"missing_threshold:{key}", o["hold_reasons"])

            # Optional resource thresholds.
            c_res = _base_control(ctrl["allowance"])
            c_res["thresholds"]["min_free_memory_mb"] = 1024
            c_res["thresholds"]["max_cpu_pct"] = 80
            o_unv = df.advise(c_res, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertIn("memory_unverified", o_unv["hold_reasons"])
            self.assertIn("cpu_unverified", o_unv["hold_reasons"])
            c_res["resources"] = {"free_memory_mb": 512, "cpu_pct": 95}
            o_bad = df.advise(c_res, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            self.assertIn("memory_below_min", o_bad["hold_reasons"])
            self.assertIn("cpu_above_max", o_bad["hold_reasons"])

    def test_l2_l3_l4_withdrawals_no_promotion_sort_order_and_bad_date(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # PR 10: earlier timestamp is in folder "z-dir" (reject), later in "a-dir" (pass) -> tests timestamp sort!
            d_a = _write_receipt(root, "a-dir", "10.jsonl", [
                {"kind": "external", "pr": 10, "head": "h2", "at": "2027-02-01T09:20:00Z", "family": "Claude",
                 "verified": True, "revoked": False, "result": "pass", "source": "a.md", "id": "e10-2"},
            ], "a.md", "開始時刻: 2027-02-01T09:00:00Z\n判定時刻: 2027-02-01T09:50:00Z\n")
            d_z = _write_receipt(root, "z-dir", "10.jsonl", [
                {"kind": "external", "pr": 10, "head": "h1", "at": "2027-02-01T09:05:00Z", "family": "Claude Code",
                 "verified": True, "revoked": False, "result": "reject", "source": "z.md", "id": "e10-1"},
            ], "z.md", "開始時刻: 2027-02-01T09:00:00Z\n判定時刻: 2027-02-01T09:10:00Z\n")
            # PR 11: pass withdrawn by later withdrawn row -> excluded, not counted.
            # PR 12: first is revoked, second is pass -> second must NOT be promoted to first!
            # PR 13: valid pass, but .md has invalid month 13 -> does not crash, missing_duration += 1.
            d_w = _write_receipt(root, "w-dir", "11.jsonl", [
                {"kind": "external", "pr": 11, "head": "h11", "at": "2027-02-01T09:06:00Z", "family": "Codex",
                 "verified": True, "revoked": False, "result": "pass", "source": "w11.md", "id": "e11-1"},
                {"kind": "external", "pr": 11, "head": "h11", "at": "2027-02-01T09:07:00Z", "family": "Codex",
                 "verified": True, "revoked": False, "result": "withdrawn", "withdraws": "e11-1", "source": "w11.md", "id": "e11-w"},
                {"kind": "external", "pr": 12, "head": "h12-1", "at": "2027-02-01T09:08:00Z", "family": "Codex",
                 "verified": True, "revoked": True, "result": "pass", "source": "w12.md", "id": "e12-1"},
                {"kind": "external", "pr": 12, "head": "h12-2", "at": "2027-02-01T09:09:00Z", "family": "Codex",
                 "verified": True, "revoked": False, "result": "pass", "source": "w12.md", "id": "e12-2"},
                {"kind": "external", "pr": 13, "head": "h13", "at": "2027-02-01T09:10:00Z", "family": "AG",
                 "verified": True, "revoked": False, "result": "pass", "source": "bad.md", "id": "e13-1"},
            ], "bad.md", "開始時刻: 2027-13-01T09:00:00Z\n判定時刻: 2027-13-01T09:10:00Z\n")
            # Recheck -m1 folder must be excluded from both counts and duration summary.
            d_m = _write_receipt(root, "r99-m1", "99.jsonl", [
                {"kind": "external", "pr": 99, "head": "h99", "at": "2027-02-01T09:11:00Z", "family": "Claude",
                 "verified": True, "revoked": False, "result": "pass", "source": "m.md", "id": "e99"},
            ], "m.md", "開始時刻: 2027-02-01T09:00:00Z\n判定時刻: 2027-02-01T09:05:00Z\n")

            s = df.summarize_receipts([d_a, d_z, d_w, d_m])
            self.assertEqual(s["counted"], 2)  # PR 10 (reject from z-dir) + PR 13 (pass)
            self.assertEqual(s["pass"], 1)
            self.assertEqual(s["reject"], 1)
            self.assertEqual([r["pr"] for r in s["counted_records"]], [10, 13])
            self.assertEqual(s["counted_records"][0]["result"], "reject")
            self.assertEqual(s["by_family"]["claude"]["rejection_rate"], 1.0)
            self.assertEqual(s["by_family"]["antigravity"]["rejection_rate"], 0.0)
            self.assertEqual(s["duration_summary"]["samples"], 1)  # only z.md (600s); a.md and m.md excluded!
            self.assertEqual(s["duration_summary"]["missing_duration"], 1)  # bad.md
            self.assertEqual(s["duration_summary"]["value_seconds"], 600.0)
            self.assertEqual(s["excluded_reasons"]["withdrawn_or_revoked"], 3)  # e11-w, e11-1, e12-1
            self.assertEqual(s["excluded_reasons"]["later_round"], 2)  # e10-2, e12-2
            self.assertEqual(s["excluded_reasons"]["recheck_import"], 1)

    def test_l1_m8_m9_atomic_save_feedback_roundtrip_and_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, ctrl, dirs, board = self._fixture(tmp)

            # L1: Failed save (NaN or lone surrogate) leaves NO 0-byte file, so retry succeeds.
            target = root / "forecast.json"
            for bad_payload in ({"x": float("nan")}, {"x": "\ud800"}):
                with self.assertRaises((ValueError, UnicodeEncodeError)):
                    df.save_forecast(target, bad_payload)
                self.assertFalse(target.exists())

            out = df.advise(ctrl, fixed_at=self.FIXED, now=self.FIXED, board=board, receipt_dirs=dirs)
            df.save_forecast(target, out)
            with self.assertRaises(FileExistsError):
                df.save_forecast(target, {"overwrite": True})

            # M8: reconcile accepts full saved advise output for any candidate index, plus legacy frozen_forecast.
            obs = {
                "as_of": "2027-02-01T11:30:00Z", "target": "cohort-a", "revision": "rev-1",
                "environment": "env-a", "window": ctrl["terms"]["window"],
                "metrics": {"review_pending": 0, "merged": 3}, "phases": {},
            }
            self.assertEqual(df.reconcile(out, obs)["metrics"]["merged"]["status"], "within")
            # Candidate index 1 is {"beta": 1} (merged=2, pending=1) -> actual merged=3 is miss.
            self.assertEqual(df.reconcile(out, obs, candidate_index=1)["metrics"]["merged"]["status"], "miss")
            self.assertEqual(df.reconcile(out["frozen_forecast"], obs)["metrics"]["merged"]["status"], "within")

            # CLI: --fixed-at is removed (exit 2).
            ctrl_p, board_p, out_p, obs_p = root / "c.json", root / "b.json", root / "cli_out.json", root / "obs.json"
            ctrl_p.write_text(json.dumps(ctrl), encoding="utf-8")
            board_p.write_text(json.dumps(board), encoding="utf-8")
            obs_p.write_text(json.dumps(obs), encoding="utf-8")
            cli = [sys.executable, "-B", str(ROOT / "tools" / "dispatch_forecast.py")]

            p_fix = subprocess.run([*cli, "advise", str(ctrl_p), str(out_p), "--fixed-at", self.FIXED],
                                   capture_output=True, text=True, check=False)
            self.assertEqual(p_fix.returncode, 2)

            # M9: Past window without --replay is rejected by CLI (uses real wall clock, exit 2).
            past_ctrl = _base_control(ctrl["allowance"])
            past_ctrl["terms"]["window"] = ["2020-02-01T10:00:00Z", "2020-02-01T11:00:00Z"]
            past_p = root / "past.json"
            past_p.write_text(json.dumps(past_ctrl), encoding="utf-8")
            p_past = subprocess.run([*cli, "advise", str(past_p), str(root / "past_out.json"),
                                     "--board", str(board_p), "--receipt", str(dirs[0]), "--receipt", str(dirs[1])],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(p_past.returncode, 2)
            self.assertNotIn("Traceback", p_past.stderr)

            # CLI: advise (--replay for past/present window) -> feedback roundtrip for candidate 0 and 1.
            cmd_adv = [*cli, "advise", str(ctrl_p), str(out_p), "--board", str(board_p), "--replay"]
            for d in dirs:
                cmd_adv += ["--receipt", str(d)]
            p_adv = subprocess.run(cmd_adv, capture_output=True, text=True, check=False)
            self.assertEqual(p_adv.returncode, 0, p_adv.stderr)

            p_fb0 = subprocess.run([*cli, "feedback", str(out_p), str(obs_p)],
                                   capture_output=True, text=True, check=False)
            self.assertEqual(p_fb0.returncode, 0, p_fb0.stderr)
            self.assertEqual(json.loads(p_fb0.stdout)["metrics"]["merged"]["status"], "within")

            p_fb1 = subprocess.run([*cli, "feedback", str(out_p), str(obs_p), "--candidate", "1"],
                                   capture_output=True, text=True, check=False)
            self.assertEqual(p_fb1.returncode, 0, p_fb1.stderr)
            self.assertEqual(json.loads(p_fb1.stdout)["metrics"]["merged"]["status"], "miss")

            # L5: Missing DB, bad timestamp, out-of-range candidate -> exit code 2 with short stderr.
            bad_db_ctrl = _base_control(dict(ctrl["allowance"], db_path=str(root / "missing.db")))
            bad_db_p = root / "bad_db.json"
            bad_db_p.write_text(json.dumps(bad_db_ctrl), encoding="utf-8")
            p_db = subprocess.run([*cli, "advise", str(bad_db_p), str(root / "o1.json"), "--replay"],
                                  capture_output=True, text=True, check=False)
            self.assertEqual(p_db.returncode, 2)
            self.assertNotIn("Traceback", p_db.stderr)

            bad_ts_ctrl = _base_control(ctrl["allowance"])
            bad_ts_ctrl["terms"]["window"] = ["not-a-timestamp", "2027-02-01T11:00:00Z"]
            bad_ts_p = root / "bad_ts.json"
            bad_ts_p.write_text(json.dumps(bad_ts_ctrl), encoding="utf-8")
            p_ts = subprocess.run([*cli, "advise", str(bad_ts_p), str(root / "o2.json"), "--receipt", str(dirs[0]), "--replay"],
                                  capture_output=True, text=True, check=False)
            self.assertEqual(p_ts.returncode, 2)
            self.assertNotIn("Traceback", p_ts.stderr)

            p_bad_cand = subprocess.run([*cli, "feedback", str(out_p), str(obs_p), "--candidate", "99"],
                                        capture_output=True, text=True, check=False)
            self.assertEqual(p_bad_cand.returncode, 2)
            self.assertNotIn("Traceback", p_bad_cand.stderr)


if __name__ == "__main__":
    unittest.main()
