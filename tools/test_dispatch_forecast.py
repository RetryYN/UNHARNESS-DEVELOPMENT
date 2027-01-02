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


def _base_control(tolerance=None, **overrides):
    cfg = {
        "thresholds": {
            "min_samples": 2,
            "max_age_seconds": 3600,
            "tolerance": tolerance if tolerance is not None else {"review_pending": 0.1, "merged": 0.1},
        },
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


def _evidence(**overrides):
    ev = {
        "samples": 4,
        "rejection_rate": 0.0,
        "observed_at": "2027-02-01T09:30:00Z",
        "environment": "env-a",
        "revision": "rev-1",
    }
    ev.update(overrides)
    return ev


def _write_receipt(root, name, pr_file, rows, md_name=None, md_text=""):
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / pr_file).write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    if md_name:
        (d / md_name).write_text(md_text, encoding="utf-8")
    return d


def _make_allowance_db(path, *, remaining=100, blocked=False, protect=False, fresh_until=8_000_000_000_000):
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


def _snapshot(paths):
    return {str(p): p.read_bytes() for p in paths}


class DispatchForecastTest(unittest.TestCase):
    FIXED = "2027-02-01T09:45:00Z"

    def test_scope_note_and_fixed_ranking_keeps_all_candidates(self):
        out = df.advise(_base_control(), fixed_at=self.FIXED, now=self.FIXED, evidence=_evidence())
        self.assertEqual(out["mode"], "advisory")
        self.assertEqual(out["scope"], "review_concurrency_only")
        self.assertIn("authoring", out["note"].lower())
        self.assertEqual(out["status"], "recommend")
        self.assertEqual(out["recommended_slots"], {"beta": 2})
        self.assertEqual(len(out["candidates"]), 3)
        self.assertEqual([c["total_slots"] for c in out["candidates"]], [2, 1, 0])
        self.assertEqual(out["resources"], {"free_memory_mb": "unverified", "cpu_pct": "unverified"})
        self.assertEqual(out["allowance"], "unverified")

    def test_indistinguishable_candidates_hold(self):
        ctrl = _base_control(tolerance={"review_pending": 5, "merged": 5})
        out = df.advise(ctrl, fixed_at=self.FIXED, now=self.FIXED, evidence=_evidence())
        self.assertEqual(out["status"], "hold")
        self.assertIsNone(out["recommended_slots"])
        self.assertIn("indistinguishable_candidates", out["hold_reasons"])
        self.assertEqual(len(out["candidates"]), 3)

    def test_tie_break_by_pending_then_total_slots(self):
        ctrl = _base_control(candidates=[{"beta": 2}, {"beta": 1}, {"beta": 3}])
        ctrl["terms"]["work"] = [
            {"arrival": 0, "authors": ["alpha"], "merge_ready": None},
            {"arrival": 2400, "authors": ["alpha"], "merge_ready": None},
        ]
        # beta=1 finishes both within window (pending=0, merged=0) with fewer slots than beta=2/3.
        ctrl["thresholds"]["tolerance"] = {"review_pending": 0, "merged": 0}
        out = df.advise(ctrl, fixed_at=self.FIXED, now=self.FIXED, evidence=_evidence())
        self.assertEqual(out["candidates"][0]["slots"], {"beta": 1})
        self.assertEqual(out["candidates"][1]["slots"], {"beta": 2})

    def test_missing_or_invalid_thresholds_hold_without_defaults(self):
        for key in ("min_samples", "max_age_seconds", "tolerance"):
            ctrl = _base_control()
            del ctrl["thresholds"][key]
            out = df.advise(ctrl, fixed_at=self.FIXED, now=self.FIXED, evidence=_evidence())
            self.assertEqual(out["status"], "hold")
            self.assertIsNone(out["recommended_slots"])
            self.assertIn(f"missing_threshold:{key}", out["hold_reasons"])
        ctrl = _base_control()
        ctrl["thresholds"]["min_samples"] = True
        ctrl["thresholds"]["max_age_seconds"] = 0
        ctrl["thresholds"]["tolerance"] = {"review_pending": -1, "merged": 0}
        out = df.advise(ctrl, fixed_at=self.FIXED, now=self.FIXED, evidence=_evidence())
        self.assertIn("invalid_threshold:min_samples", out["hold_reasons"])
        self.assertIn("invalid_threshold:max_age_seconds", out["hold_reasons"])
        self.assertIn("invalid_threshold:tolerance", out["hold_reasons"])

    def test_summarize_receipts_filters_and_durations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            d1 = _write_receipt(root, "r1-r1", "10.jsonl", [
                {"kind": "writers", "pr": 10, "head": "h1", "at": "2027-02-01T09:00:00Z"},
                {"kind": "external", "pr": 10, "head": "h1", "at": "2027-02-01T09:05:00Z",
                 "verified": True, "revoked": False, "result": "reject", "source": True, "id": "e1"},
                {"kind": "external", "pr": 10, "head": "h1", "at": "2027-02-01T09:06:00Z",
                 "verified": True, "revoked": False, "result": "pass", "source": True, "id": "e2"},
            ], "r1.md", "開始時刻: 2027-02-01T09:00:00Z\n判定時刻: 2027-02-01T09:10:00Z\n")
            d2 = _write_receipt(root, "r1-r2", "10.jsonl", [
                {"kind": "external", "pr": 10, "head": "h2", "at": "2027-02-01T09:20:00Z",
                 "verified": True, "revoked": False, "result": "pass", "source": True, "id": "e3"},
            ], "r2.md", "no timestamps here\n")
            d3 = _write_receipt(root, "r2-m1", "11.jsonl", [
                {"kind": "external", "pr": 11, "head": "h3", "at": "2027-02-01T09:22:00Z",
                 "verified": True, "revoked": False, "result": "pass", "source": True, "id": "e4"},
            ], "m1.md", "開始時刻: 2027-02-01T09:20:00Z\n判定時刻: 2027-02-01T09:15:00Z\n")
            d4 = _write_receipt(root, "r3-r1", "12.jsonl", [
                {"kind": "external", "pr": 12, "head": "h4", "at": "2027-02-01T09:25:00Z",
                 "verified": True, "revoked": False, "result": "pass", "source": True, "id": "e5"},
                {"kind": "external", "pr": 13, "head": "h5", "at": "2027-02-01T09:26:00Z",
                 "verified": False, "revoked": False, "result": "pass", "source": True, "id": "e6"},
                {"kind": "external", "pr": 14, "head": "h6", "at": "2027-02-01T09:27:00Z",
                 "verified": True, "revoked": True, "result": "pass", "source": True, "id": "e7"},
                {"kind": "external", "pr": 15, "head": "h7", "at": "2027-02-01T09:28:00Z",
                 "verified": True, "revoked": False, "result": "withdrawn", "source": True, "id": "e8"},
                {"kind": "external", "pr": 16, "head": "h8", "at": "2027-02-01T09:29:00Z",
                 "verified": True, "revoked": False, "result": "pass", "source": "x-m2", "id": "e9"},
            ], "r3.md", "started_at: 2027-02-01T09:20:00Z\ndecided_at: 2027-02-01T09:40:00Z\n")
            tracked = [f for d in (d1, d2, d3, d4) for f in sorted(d.iterdir())]
            before = _snapshot(tracked)
            summary = df.summarize_receipts([d1, d2, d3, d4])
            self.assertEqual(before, _snapshot(tracked))
            self.assertEqual(summary["counted"], 2)
            self.assertEqual(summary["pass"], 1)
            self.assertEqual(summary["reject"], 1)
            self.assertEqual(summary["rejection_rate"], 0.5)
            self.assertEqual(summary["excluded_reasons"], {
                "duplicate_head": 1, "later_round": 1, "recheck_import": 2, "pending_or_unverified": 3,
            })
            self.assertEqual(summary["excluded_count"], 7)
            self.assertEqual(summary["duration_summary"]["samples"], 2)
            self.assertEqual(summary["duration_summary"]["missing_duration"], 2)
            self.assertEqual(summary["duration_summary"]["value_seconds"], 900.0)

    def test_evidence_checks_samples_age_and_context(self):
        out = df.advise(_base_control(), fixed_at=self.FIXED, now=self.FIXED,
                        evidence=_evidence(samples=1, observed_at="2027-02-01T07:00:00Z",
                                           environment="other", revision="rev-x"))
        self.assertEqual(out["status"], "hold")
        for r in ("insufficient_samples", "stale_evidence", "context_mismatch"):
            self.assertIn(r, out["hold_reasons"])

    def test_optional_resources_hold_only_when_thresholds_given(self):
        ctrl = _base_control()
        ctrl["thresholds"]["min_free_memory_mb"] = 1024
        ctrl["thresholds"]["max_cpu_pct"] = 80
        unv = df.advise(ctrl, fixed_at=self.FIXED, now=self.FIXED, evidence=_evidence())
        self.assertIn("memory_unverified", unv["hold_reasons"])
        self.assertIn("cpu_unverified", unv["hold_reasons"])
        ctrl["resources"] = {"free_memory_mb": 512, "cpu_pct": 95}
        low = df.advise(ctrl, fixed_at=self.FIXED, now=self.FIXED, evidence=_evidence())
        self.assertIn("memory_below_min", low["hold_reasons"])
        self.assertIn("cpu_above_max", low["hold_reasons"])

    def test_allowance_ro_and_input_bytes_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db_path = root / "quota.db"
            allow_cfg = _make_allowance_db(db_path, remaining=10, blocked=False)
            ctrl = _base_control(allowance=allow_cfg)
            ctrl_path = root / "control.json"
            ev_path = root / "evidence.json"
            ctrl_path.write_text(json.dumps(ctrl), encoding="utf-8")
            ev_path.write_text(json.dumps(_evidence()), encoding="utf-8")
            files = [db_path, ctrl_path, ev_path]
            before = _snapshot(files)
            names_before = sorted(p.name for p in root.iterdir())
            out = df.advise(json.loads(ctrl_path.read_text(encoding="utf-8")),
                            fixed_at=self.FIXED, now=self.FIXED,
                            evidence=json.loads(ev_path.read_text(encoding="utf-8")))
            self.assertEqual(out["status"], "recommend")
            self.assertEqual(out["allowance"]["available"], 10)
            self.assertEqual(before, _snapshot(files))
            self.assertEqual(names_before, sorted(p.name for p in root.iterdir()))

            # Blocked allowance forces hold.
            db2 = root / "blocked.db"
            ctrl2 = _base_control(allowance=_make_allowance_db(db2, remaining=0, blocked=True))
            out2 = df.advise(ctrl2, fixed_at=self.FIXED, now=self.FIXED, evidence=_evidence())
            self.assertEqual(out2["status"], "hold")
            self.assertIn("allowance_blocked", out2["hold_reasons"])

            # Stale allowance forces hold even when remaining > 0.
            db3 = root / "stale.db"
            ctrl3 = _base_control(allowance=_make_allowance_db(db3, remaining=50, fresh_until=3000))
            out3 = df.advise(ctrl3, fixed_at=self.FIXED, now=self.FIXED, evidence=_evidence())
            self.assertEqual(out3["status"], "hold")
            self.assertIn("allowance_not_fresh:stale", out3["hold_reasons"])

    def test_exclusive_save_and_feedback_statuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "forecast.json"
            out = df.advise(_base_control(), fixed_at=self.FIXED, now=self.FIXED, evidence=_evidence())
            df.save_forecast(target, out)
            orig = target.read_bytes()
            with self.assertRaises(FileExistsError):
                df.save_forecast(target, {"overwrite": True})
            self.assertEqual(orig, target.read_bytes())

            frozen = out["frozen_forecast"]
            base_obs = {
                "as_of": "2027-02-01T11:30:00Z", "target": "cohort-a", "revision": "rev-1",
                "environment": "env-a", "window": frozen["terms"]["window"],
                "metrics": {"review_pending": 0, "merged": 3}, "phases": {},
            }
            within = df.reconcile(frozen, base_obs)
            self.assertEqual(within["metrics"]["merged"]["status"], "within")
            miss = df.reconcile(frozen, dict(base_obs, metrics={"review_pending": 3, "merged": 0}))
            self.assertEqual(miss["metrics"]["merged"]["status"], "miss")
            missing = df.reconcile(frozen, dict(base_obs, metrics={"review_pending": None, "merged": None}))
            self.assertEqual(missing["metrics"]["merged"]["status"], "missing")
            env_diff = df.reconcile(frozen, dict(base_obs, environment="env-b"))
            self.assertEqual(env_diff["metrics"]["merged"]["status"], "environment_difference")

    def test_next_work_integration_and_cli(self):
        board = {
            "workers": ["beta"], "observed": {},
            "tasks": [{"id": "T-1", "title": "Review", "state": "open", "priority": 1,
                       "registered": "2027-02-01T08:00:00+00:00", "owners": ["beta"]}],
        }
        out = df.advise(_base_control(), fixed_at=self.FIXED, now=self.FIXED, evidence=_evidence(), board=board)
        self.assertEqual(out["next_work"]["assigned"], {"beta": "T-1"})

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ctrl = root / "c.json"
            ev = root / "e.json"
            res = root / "out.json"
            ctrl.write_text(json.dumps(_base_control()), encoding="utf-8")
            ev.write_text(json.dumps(_evidence()), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, "-B", str(ROOT / "tools" / "dispatch_forecast.py"),
                 "advise", str(ctrl), str(res), "--evidence", str(ev), "--fixed-at", self.FIXED],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(res.read_text(encoding="utf-8"))["status"], "recommend")


if __name__ == "__main__":
    unittest.main()
