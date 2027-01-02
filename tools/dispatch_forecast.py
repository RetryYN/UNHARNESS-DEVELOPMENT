"""Advisory forecast for review concurrency per family only (read-only)."""
import argparse, json, re, sqlite3, sys
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent.parent
for sub in ("experiments/lead_time", "tools", "unharness"):
    if str(ROOT / sub) not in sys.path: sys.path.insert(0, str(ROOT / sub))

import allowance, next_work, review_forecast, review_records  # noqa: E402
from measure import timestamp  # noqa: E402

NOTE = "Advises review concurrency per family only; does not recommend authoring concurrency or full team staffing."
ASSUMPTIONS = {
    "uniform_review_seconds": True,
    "first_review_only": True,
    "shared_rejection_rate_across_families": True,
    "reference": "experiments/lead_time/README.md",
}
_M_RE = re.compile(r"(?:^|[-_])m\d+$", re.I)
_TS = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})"
_START_RE = re.compile(rf"(?:査読開始|開始時刻|開始|started_at|start_time)[^\n\d]{{0,24}}({_TS})", re.I)
_END_RE = re.compile(rf"(?:判定時刻|終了時刻|decided_at|finished_at|end_time)[^\n\d]{{0,24}}({_TS})", re.I)


def _num(v, *, integer=False, zero=False):
    ok_type = (type(v) is int) if integer else (type(v) in (int, float))
    return ok_type and isfinite(v) and (v >= 0 if zero else v > 0)


def _check_thresholds(raw, reasons):
    out = {}
    req = (("min_samples", True), ("min_duration_samples", True), ("max_age_seconds", False))
    if not isinstance(raw, dict):
        reasons += [f"missing_threshold:{k}" for k, _ in req] + ["missing_threshold:tolerance"]
        return out
    for key, integer in req:
        if key not in raw: reasons.append(f"missing_threshold:{key}")
        elif not _num(raw[key], integer=integer): reasons.append(f"invalid_threshold:{key}")
        else: out[key] = raw[key]
    tol = raw.get("tolerance")
    if "tolerance" not in raw: reasons.append("missing_threshold:tolerance")
    elif not isinstance(tol, dict) or set(tol) != {"review_pending", "merged"} or not all(_num(tol[k], zero=True) for k in tol):
        reasons.append("invalid_threshold:tolerance")
    else: out["tolerance"] = dict(tol)
    for opt in ("min_free_memory_mb", "max_cpu_pct"):
        if opt in raw:
            if _num(raw[opt], zero=True): out[opt] = raw[opt]
            else: reasons.append(f"invalid_threshold:{opt}")
    return out


def summarize_receipts(receipt_dirs):
    """Read receipt directories (<pr>.jsonl + *.md) without modifying them."""
    dirs = []
    for p in receipt_dirs:
        path = Path(p)
        if not path.is_dir(): raise FileNotFoundError(f"receipt directory not found: {p}")
        dirs.append(path)
    dirs.sort(key=lambda p: (p.name, str(p)))
    excluded, raw_rows, withdrawn_ids = {}, [], set()
    drop = lambda r: excluded.__setitem__(r, excluded.get(r, 0) + 1)
    for item in dirs:
        is_m = bool(_M_RE.search(item.name))
        for path in sorted(item.glob("*.jsonl")):
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip(): continue
                try: row = json.loads(line)
                except ValueError: drop("bad_record"); continue
                if not isinstance(row, dict) or row.get("kind") != "external": continue
                if is_m or any(_M_RE.search(t) for t in f"{row.get('source', '')} {row.get('id', '')}".split()):
                    drop("recheck_import"); continue
                if row.get("result") == "withdrawn":
                    if row.get("verified") is True and isinstance(row.get("withdraws"), str):
                        withdrawn_ids.add(row["withdraws"])
                    drop("withdrawn_or_revoked"); continue
                try: ts = timestamp(row["at"])
                except (KeyError, TypeError, ValueError): drop("pending_or_unverified"); continue
                raw_rows.append((ts, item.name, str(row.get("pr")), str(row.get("id", "")), row, item))
    seen_head, seen_pr, counted_records, by_fam = set(), set(), [], {}
    passed, rejected, latest = 0, 0, None
    md_targets, first_dirs = set(), set()
    for _, dir_name, _, _, row, item in sorted(raw_rows, key=lambda r: (r[0], r[1], r[2], r[3])):
        if row.get("verified") is not True or row.get("result") not in ("pass", "reject"):
            drop("pending_or_unverified"); continue
        pr, head, rid = row.get("pr"), str(row.get("head", "")), row.get("id")
        if row.get("revoked") is True or (isinstance(rid, str) and rid in withdrawn_ids):
            drop("withdrawn_or_revoked")
            seen_pr.add(pr); seen_head.add((pr, head)); continue
        if (pr, head) in seen_head: drop("duplicate_head"); continue
        seen_head.add((pr, head))
        if pr in seen_pr: drop("later_round"); continue
        seen_pr.add(pr)
        try: fam = review_records.family(row.get("family"))
        except ValueError: fam = "unknown"
        res = row["result"]
        passed += res == "pass"; rejected += res == "reject"; latest = row["at"]
        counted_records.append({"dir": dir_name, "pr": pr, "head": head, "family": fam, "result": res, "at": row["at"]})
        stat = by_fam.setdefault(fam, {"counted": 0, "pass": 0, "reject": 0})
        stat["counted"] += 1; stat[res] += 1
        src = row.get("source")
        if isinstance(src, str) and src.lower().endswith(".md") and (item / src).is_file():
            md_targets.add(item / src)
        else:
            first_dirs.add(item)
    for d in sorted(first_dirs, key=lambda p: (p.name, str(p))):
        for md in sorted(d.glob("*.md")): md_targets.add(md)
    durations, missing_dur = [], 0
    for md in sorted(md_targets, key=lambda p: (p.parent.name, p.name)):
        text = md.read_text(encoding="utf-8", errors="replace")
        sm, em = _START_RE.search(text), _END_RE.search(text)
        if not (sm and em): missing_dur += 1; continue
        try: delta = timestamp(em.group(1)) - timestamp(sm.group(1))
        except ValueError: missing_dur += 1; continue
        if delta < 0: missing_dur += 1
        else: durations.append(delta)
    by_family = {k: {**v, "rejection_rate": v["reject"] / v["counted"]} for k, v in sorted(by_fam.items())}
    counted = passed + rejected
    return {"source": "receipts", "receipt_dirs": [d.name for d in dirs], "counted": counted,
            "pass": passed, "reject": rejected, "rejection_rate": (rejected / counted) if counted else None,
            "observed_at": latest, "by_family": by_family, "counted_records": counted_records,
            "excluded_count": sum(excluded.values()), "excluded_reasons": excluded,
            "duration_summary": {"stat": "median", "samples": len(durations), "missing_duration": missing_dur,
                                 "value_seconds": median(durations) if durations else None}}


def _is_wal_sqlite(db_path):
    if Path(f"{db_path}-wal").exists(): return True
    with db_path.open("rb") as f: hdr = f.read(20)
    return len(hdr) >= 20 and hdr[:16] == b"SQLite format 3\x00" and (hdr[18] == 2 or hdr[19] == 2)


def _check_allowance(cfg, now_ms, reasons):
    if not isinstance(cfg, dict) or not cfg or "db_path" not in cfg or "window" not in cfg:
        reasons.append("allowance_unverified"); return "unverified"
    db_path = Path(cfg["db_path"])
    if not db_path.is_file(): raise FileNotFoundError(f"allowance database not found: {db_path}")
    if _is_wal_sqlite(db_path):
        reasons.append("allowance_wal_unsupported")
        return {"state": "wal_unsupported", "available": None, "blocked": None, "refused": None}
    try:
        win = allowance.Window(**cfg["window"])
        db = sqlite3.connect(f"file:{db_path.resolve().as_posix()}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        try: bal = allowance.inspect(db, win, now_ms, "review")
        finally: db.close()
    except (sqlite3.Error, ValueError, TypeError) as exc:
        reasons.append("allowance_unreadable")
        return {"state": "unreadable", "error": str(exc), "available": None, "blocked": None, "refused": None}
    if bal.refused or bal.blocked: reasons.append("allowance_blocked")
    elif bal.state != "fresh": reasons.append(f"allowance_not_fresh:{bal.state}")
    elif bal.available is None or bal.available <= 0: reasons.append("allowance_exhausted")
    return {"state": bal.state, "available": bal.available, "blocked": bal.blocked, "refused": bal.refused}


def _check_resources(res, thresholds, reasons):
    res = res if isinstance(res, dict) else {}
    out = {k: res[k] if k in res and _num(res[k], zero=True) else "unverified" for k in ("free_memory_mb", "cpu_pct")}
    for opt, key, bad, tag, suffix in (("min_free_memory_mb", "free_memory_mb", lambda a, b: a < b, "memory", "below_min"),
                                       ("max_cpu_pct", "cpu_pct", lambda a, b: a > b, "cpu", "above_max")):
        if opt in thresholds:
            if out[key] == "unverified": reasons.append(f"{tag}_unverified")
            elif bad(out[key], thresholds[opt]): reasons.append(f"{tag}_{suffix}")
    return out


def _normalize_candidate(slots):
    if not isinstance(slots, dict): return None
    out = {}
    for k, v in slots.items():
        if type(v) is not int or v < 0: return None
        try: fam = review_records.family(k)
        except ValueError: return None
        if fam in out: return None
        out[fam] = v
    return out


def _normalize_work(work):
    if not isinstance(work, list): raise ValueError("work must be an array of PRs")
    out = []
    for item in work:
        if not isinstance(item, dict) or not isinstance(item.get("authors"), list) or not item["authors"]:
            raise ValueError("each PR needs authors")
        out.append(dict(item, authors=[review_records.family(a) for a in item["authors"]]))
    return out


def advise(control, *, fixed_at=None, now=None, board=None, receipt_dirs=None, replay=False):
    """Compare review_slots candidates via review_forecast in advisory mode."""
    if not isinstance(control, dict) or not isinstance(control.get("terms"), dict):
        raise ValueError("control must be an object containing terms")
    reasons = []
    thresholds = _check_thresholds(control.get("thresholds"), reasons)
    now_iso = now or fixed_at or datetime.now(timezone.utc).isoformat()
    fixed_iso = fixed_at or now_iso
    now_ts = timestamp(now_iso)
    ev = summarize_receipts(receipt_dirs or [])
    recs = ev["counted_records"]
    if any(timestamp(r["at"]) > now_ts for r in recs): reasons.append("future_evidence")
    if not recs: reasons.append("missing_observed_at")
    fresh_counted = (sum(1 for r in recs if 0 <= now_ts - timestamp(r["at"]) <= thresholds["max_age_seconds"])
                     if "max_age_seconds" in thresholds else 0)
    ev["fresh_counted"] = fresh_counted
    if "min_samples" in thresholds and fresh_counted < thresholds["min_samples"]:
        reasons.append("insufficient_fresh_samples")
    dur = ev["duration_summary"]
    if "min_duration_samples" in thresholds and dur["samples"] < thresholds["min_duration_samples"]:
        reasons.append("insufficient_duration_samples")
    base = control["terms"]
    obs_sec = dur["value_seconds"]
    has_spec = "review_seconds" in base and base["review_seconds"] is not None
    spec_sec = base.get("review_seconds") if has_spec else None
    used_sec, dur_src, dur_diff = None, None, None
    if has_spec and not _num(spec_sec):
        reasons.append("invalid_review_seconds"); dur_src = "invalid_terms"
    elif obs_sec is None or not _num(obs_sec):
        reasons.append("missing_duration_evidence"); dur_src = "missing_receipts_duration"
    elif has_spec:
        dur_diff = spec_sec - obs_sec
        if abs(dur_diff) > 1e-9: reasons.append("duration_mismatch"); dur_src = "terms_mismatch"
        else: dur_src = "terms_matched_receipts_median"
        used_sec = spec_sec
    else:
        used_sec, dur_src, dur_diff = obs_sec, "receipts_median", 0.0
    duration_check = {"used_seconds": used_sec, "source": dur_src, "measured_median_seconds": obs_sec,
                      "specified_seconds": spec_sec, "diff_seconds": dur_diff}
    ctx = control.get("evidence_context")
    ctx_env = ctx.get("environment") if isinstance(ctx, dict) else None
    ctx_rev = ctx.get("revision") if isinstance(ctx, dict) else None
    if not (isinstance(ctx_env, str) and ctx_env.strip() and isinstance(ctx_rev, str) and ctx_rev.strip()):
        reasons.append("context_unverified")
        ev["context"] = {"status": "unverified", "environment": ctx_env, "revision": ctx_rev}
    elif ctx_env != base.get("environment") or ctx_rev != base.get("revision"):
        reasons.append("context_mismatch")
        ev["context"] = {"status": "mismatch", "environment": ctx_env, "revision": ctx_rev}
    else:
        ev["context"] = {"status": "matched", "environment": ctx_env, "revision": ctx_rev}
    resources = _check_resources(control.get("resources"), thresholds, reasons)
    quota = _check_allowance(control.get("allowance"), int(now_ts * 1000), reasons)
    if not isinstance(board, dict) or not isinstance(board.get("tasks"), list):
        reasons.append("board_unavailable")
        nw = next_work.select(board) if isinstance(board, dict) and board.get("tasks") is None else None
    else:
        nw = next_work.select(board)
    raw_cands = control.get("candidates")
    valid_cands = []
    if not isinstance(raw_cands, list):
        reasons.append("invalid_candidate")
    else:
        for slots in raw_cands:
            norm = _normalize_candidate(slots)
            if norm is None: reasons.append("invalid_candidate")
            else: valid_cands.append(norm)
    candidates, frozen = [], None
    if "tolerance" in thresholds and ev["rejection_rate"] is not None and used_sec is not None:
        norm_work = _normalize_work(base.get("work"))
        for slots in valid_cands:
            terms = dict(base, work=norm_work, review_slots=slots, review_seconds=used_sec,
                         rejection_rate=ev["rejection_rate"], tolerance=thresholds["tolerance"])
            pred = review_forecast.predict(terms, fixed_iso, replay=replay)
            candidates.append({"slots": dict(slots), "total_slots": sum(slots.values()), "forecast": pred["forecast"],
                               "model": pred["model"], "fixed_at": pred["fixed_at"], "prediction": pred})
        candidates.sort(key=lambda c: (-c["forecast"]["merged"]["value"], c["forecast"]["review_pending"]["value"],
                                       c["total_slots"], tuple(sorted(c["slots"].items()))))
        if candidates: frozen = candidates[0]["prediction"]
        if len(candidates) < 2: reasons.append("insufficient_candidates")
        if candidates and (not candidates[0]["slots"] or candidates[0]["total_slots"] <= 0):
            reasons.append("zero_slot_candidate")
        if candidates and isinstance(quota, dict) and type(quota.get("available")) is int and candidates[0]["total_slots"] > quota["available"]:
            reasons.append("allowance_insufficient")
        if len(candidates) >= 2:
            bm, bp = candidates[0]["forecast"]["merged"], candidates[0]["forecast"]["review_pending"]
            for other in candidates[1:]:
                om, op = other["forecast"]["merged"], other["forecast"]["review_pending"]
                not_worse = (bm["value"] >= om["value"] and bp["value"] <= op["value"]
                             and bm["high"] >= om["low"] and bp["low"] <= op["high"])
                strictly_better = (bm["low"] > om["high"]) or (bp["high"] < op["low"])
                if not (not_worse and strictly_better):
                    reasons.append("indistinguishable_or_tradeoff"); break
    if not candidates: reasons.append("forecast_unavailable")
    status = "hold" if (reasons or not candidates) else "recommend"
    return {"mode": "advisory", "scope": "review_concurrency_only", "note": NOTE, "assumptions": dict(ASSUMPTIONS),
            "status": status, "recommended_slots": None if status == "hold" else dict(candidates[0]["slots"]),
            "hold_reasons": sorted(set(reasons)), "thresholds": thresholds, "duration_check": duration_check,
            "evidence": ev, "candidates": candidates, "resources": resources, "allowance": quota,
            "next_work": nw, "frozen_forecast": frozen}


def save_forecast(path, payload):
    data = (json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
    with Path(path).open("xb") as h: h.write(data)


def reconcile(saved_or_frozen, observed, *, candidate_index=0):
    if isinstance(saved_or_frozen, dict) and "candidates" in saved_or_frozen and "model" not in saved_or_frozen:
        cands = saved_or_frozen["candidates"]
        if (not isinstance(cands, list) or type(candidate_index) is not int
                or not (0 <= candidate_index < len(cands)) or "prediction" not in cands[candidate_index]):
            raise ValueError("invalid candidate index")
        frozen = cands[candidate_index]["prediction"]
    else:
        frozen = saved_or_frozen
    return review_forecast.feedback(frozen, observed)


def _read_json(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict): raise ValueError(f"expected a JSON object: {path}")
    return data


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    a = sub.add_parser("advise"); a.add_argument("control", type=Path); a.add_argument("output", type=Path)
    a.add_argument("--receipt", action="append", type=Path); a.add_argument("--board", type=Path)
    a.add_argument("--replay", action="store_true")
    f = sub.add_parser("feedback"); f.add_argument("forecast", type=Path); f.add_argument("observation", type=Path)
    f.add_argument("--candidate", type=int, default=0)
    args = p.parse_args()
    try:
        if args.command == "advise":
            now_iso = datetime.now(timezone.utc).isoformat()
            out = advise(_read_json(args.control), fixed_at=now_iso, now=now_iso,
                         board=_read_json(args.board) if args.board else None,
                         receipt_dirs=args.receipt, replay=args.replay)
            save_forecast(args.output, out)
        else:
            res = reconcile(_read_json(args.forecast), _read_json(args.observation), candidate_index=args.candidate)
            print(json.dumps(res, ensure_ascii=False, allow_nan=False, indent=2))
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError, OSError, sqlite3.Error) as err:
        p.exit(2, f"{err}\n")


if __name__ == "__main__": main()
