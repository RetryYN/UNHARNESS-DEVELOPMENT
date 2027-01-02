"""Advisory forecast for review concurrency per family only (read-only)."""
import argparse, json, re, sqlite3, sys
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parent.parent
for sub in ("experiments/lead_time", "tools", "unharness"):
    if str(ROOT / sub) not in sys.path: sys.path.insert(0, str(ROOT / sub))

import allowance, next_work, review_forecast  # noqa: E402
from measure import timestamp  # noqa: E402

NOTE = "Advises review concurrency per family only; does not recommend authoring concurrency or full team staffing."
_M_RE = re.compile(r"(?:^|[-_])m\d+$", re.I)
_TS = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})"
_START_RE = re.compile(rf"(?:査読開始|開始時刻|開始|started_at|start_time)[^\n\d]{{0,24}}({_TS})", re.I)
_END_RE = re.compile(rf"(?:判定時刻|終了時刻|decided_at|finished_at|end_time)[^\n\d]{{0,24}}({_TS})", re.I)


def _num(v, *, integer=False, zero=False):
    ok_type = (type(v) is int) if integer else (type(v) in (int, float))
    return ok_type and isfinite(v) and (v >= 0 if zero else v > 0)


def _check_thresholds(raw, reasons):
    out = {}
    if not isinstance(raw, dict):
        reasons += [f"missing_threshold:{k}" for k in ("min_samples", "max_age_seconds", "tolerance")]
        return out
    for key, integer in (("min_samples", True), ("max_age_seconds", False)):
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
    excluded, records, durations, missing_dur = {}, [], [], 0
    drop = lambda r: excluded.__setitem__(r, excluded.get(r, 0) + 1)
    for item in sorted((Path(p) for p in receipt_dirs), key=lambda p: p.name):
        is_m = bool(_M_RE.search(item.name))
        for path in sorted(item.glob("*.jsonl")):
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                if not line.strip(): continue
                try: row = json.loads(line)
                except ValueError: drop("bad_record"); continue
                if not isinstance(row, dict) or row.get("kind") != "external": continue
                if is_m or any(_M_RE.search(t) for t in f"{row.get('source', '')} {row.get('id', '')}".split()):
                    drop("recheck_import"); continue
                if row.get("verified") is not True or row.get("revoked") is not False or row.get("result") not in ("pass", "reject"):
                    drop("pending_or_unverified"); continue
                try: ts = timestamp(row["at"])
                except (KeyError, TypeError, ValueError): drop("pending_or_unverified"); continue
                records.append((row.get("pr"), str(row.get("head", "")), ts, row["at"], row["result"], item.name))
        for md in sorted(item.glob("*.md")):
            text = md.read_text(encoding="utf-8", errors="replace")
            sm, em = _START_RE.search(text), _END_RE.search(text)
            delta = (timestamp(em.group(1)) - timestamp(sm.group(1))) if (sm and em) else -1
            if delta < 0: missing_dur += 1
            else: durations.append(delta)
    seen_head, seen_pr, passed, rejected, latest = set(), set(), 0, 0, None
    for pr, head, _, at_iso, result, _ in sorted(records, key=lambda r: (r[2], r[5], str(r[0]))):
        if (pr, head) in seen_head: drop("duplicate_head"); continue
        seen_head.add((pr, head))
        if pr in seen_pr: drop("later_round"); continue
        seen_pr.add(pr)
        passed += result == "pass"; rejected += result == "reject"; latest = at_iso
    counted = passed + rejected
    return {"source": "receipts", "counted": counted, "pass": passed, "reject": rejected,
            "rejection_rate": (rejected / counted) if counted else None, "observed_at": latest,
            "excluded_count": sum(excluded.values()), "excluded_reasons": excluded,
            "duration_summary": {"stat": "median", "samples": len(durations), "missing_duration": missing_dur,
                                 "value_seconds": median(durations) if durations else None}}


def _check_allowance(cfg, now_ms, reasons):
    if not cfg: return "unverified"
    db = sqlite3.connect(f"file:{Path(cfg['db_path']).resolve().as_posix()}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try: bal = allowance.inspect(db, allowance.Window(**cfg["window"]), now_ms, "review")
    finally: db.close()
    if bal.refused or bal.blocked: reasons.append("allowance_blocked")
    elif bal.state != "fresh": reasons.append(f"allowance_not_fresh:{bal.state}")
    elif bal.available is not None and bal.available <= 0: reasons.append("allowance_exhausted")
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


def advise(control, *, fixed_at=None, now=None, board=None, receipt_dirs=None, evidence=None, replay=False):
    """Compare review_slots candidates via review_forecast in advisory mode."""
    reasons = []
    thresholds = _check_thresholds(control.get("thresholds"), reasons)
    now_iso = now or fixed_at or datetime.now(timezone.utc).isoformat()
    fixed_iso = fixed_at or now_iso
    ev = summarize_receipts(receipt_dirs) if receipt_dirs is not None else dict(evidence or {})
    count = ev.get("counted", ev.get("samples"))
    if not _num(count, integer=True, zero=True) or ("min_samples" in thresholds and count < thresholds["min_samples"]):
        reasons.append("insufficient_samples")
    obs = ev.get("observed_at")
    if not isinstance(obs, str): reasons.append("missing_observed_at")
    elif "max_age_seconds" in thresholds and timestamp(now_iso) - timestamp(obs) > thresholds["max_age_seconds"]:
        reasons.append("stale_evidence")
    base = control["terms"]
    if ev.get("source") != "receipts" and (ev.get("environment") != base["environment"] or ev.get("revision") != base["revision"]):
        reasons.append("context_mismatch")
    resources = _check_resources(control.get("resources"), thresholds, reasons)
    quota = _check_allowance(control.get("allowance"), int(timestamp(now_iso) * 1000), reasons)
    nw = next_work.select(board) if board is not None else None
    candidates, frozen = [], None
    if "tolerance" in thresholds and ev.get("rejection_rate") is not None and _num(base.get("review_seconds")):
        for slots in control.get("candidates", []):
            terms = dict(base, review_slots=slots, rejection_rate=ev["rejection_rate"], tolerance=thresholds["tolerance"])
            pred = review_forecast.predict(terms, fixed_iso, replay=replay)
            candidates.append({"slots": dict(slots), "total_slots": sum(slots.values()), "forecast": pred["forecast"],
                               "model": pred["model"], "fixed_at": pred["fixed_at"], "_pred": pred})
        candidates.sort(key=lambda c: (-c["forecast"]["merged"]["value"], c["forecast"]["review_pending"]["value"],
                                       c["total_slots"], tuple(sorted(c["slots"].items()))))
        if candidates: frozen = candidates[0]["_pred"]
        if len(candidates) >= 2:
            bm, bp = candidates[0]["forecast"]["merged"], candidates[0]["forecast"]["review_pending"]
            sm, sp = candidates[1]["forecast"]["merged"], candidates[1]["forecast"]["review_pending"]
            if bm["low"] <= sm["high"] and bp["high"] >= sp["low"]:
                reasons.append("indistinguishable_candidates")
        for c in candidates: c.pop("_pred", None)
    if not candidates: reasons.append("forecast_unavailable")
    status = "hold" if (reasons or not candidates) else "recommend"
    return {"mode": "advisory", "scope": "review_concurrency_only", "note": NOTE, "status": status,
            "recommended_slots": None if status == "hold" else dict(candidates[0]["slots"]),
            "hold_reasons": sorted(set(reasons)), "thresholds": thresholds, "evidence": ev,
            "candidates": candidates, "resources": resources, "allowance": quota,
            "next_work": nw, "frozen_forecast": frozen}


def save_forecast(path, payload):
    with Path(path).open("x", encoding="utf-8") as h: h.write(json.dumps(payload, ensure_ascii=False, allow_nan=False, indent=2) + "\n")

def reconcile(frozen, observed): return review_forecast.feedback(frozen, observed)

def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)
    a = sub.add_parser("advise"); a.add_argument("control", type=Path); a.add_argument("output", type=Path)
    a.add_argument("--receipt", action="append", type=Path); a.add_argument("--evidence", type=Path)
    a.add_argument("--board", type=Path); a.add_argument("--fixed-at"); a.add_argument("--replay", action="store_true")
    f = sub.add_parser("feedback"); f.add_argument("forecast", type=Path); f.add_argument("observation", type=Path)
    args = p.parse_args(); read = lambda path: json.loads(Path(path).read_text(encoding="utf-8"))
    if args.command == "advise":
        save_forecast(args.output, advise(read(args.control), fixed_at=args.fixed_at,
                      board=read(args.board) if args.board else None, receipt_dirs=args.receipt,
                      evidence=read(args.evidence) if args.evidence else None, replay=args.replay))
    else: print(json.dumps(reconcile(read(args.forecast), read(args.observation)), ensure_ascii=False, indent=2))

if __name__ == "__main__": main()
