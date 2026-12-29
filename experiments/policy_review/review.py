"""Read-only summaries of reported counts or a matched, isolated policy replay."""
import argparse
from collections import Counter
import json
from pathlib import Path


def require(ok, message):
    if not ok:
        raise ValueError(message)


def name(value):
    return isinstance(value, str) and value.strip()


def count(n):
    return type(n) is int and n >= 0


def unique(pairs):
    d = {}
    for k, v in pairs:
        require(k not in d, "duplicate JSON field: " + k)
        d[k] = v
    return d


def observed(d):
    """Keep conversation, process and inventory populations separate."""
    periods = d["before"], d["after"]
    common = set.intersection(*({k for k, v in p["lanes"].items() if v is not None}
                                 for p in periods))
    result = {"source": d["source"]["issue"], "common_lanes": sorted(common)}
    for label, p in zip(("before", "after"), periods):
        known = {k: v for k, v in p["lanes"].items() if v is not None}
        for a, n in known.values():
            require(count(a) and count(n) and a <= n, "invalid lane")
        total = [sum(v[i] for v in known.values()) for i in range(2)]
        require(total == [p["advanced"], p["eligible"]], "lane totals do not match")
        result[label] = {"window": [p["from"], p["until"]], "advanced_eligible": total,
                         "common": [sum(known[k][i] for k in common) for i in range(2)],
                         "missing": sorted(set(p["lanes"]) - known.keys())}
    w, inv = d["watch"], d["inventory"]
    c = w["classification"]
    require(sum(c.values()) == w["candidates"] and
            c["unnecessary_confirmation"] + c["invented_condition"] + c["investigate"] == w["review"],
            "watch totals do not match")
    require(w["review"] - w["repeat_questions"] == w["distinct_waits"] ==
            w["needed_prompt"] + w["needed_maintenance_notice"], "wait totals do not match")
    require(sum(inv["disposition"].values()) == inv["total"] and
            sum(inv["causes"].values()) == inv["initial_candidates"], "inventory totals do not match")
    result.update(watch=w, inventory=inv, limitations=d["limitations"],
                  conclusion="規則別の因果・同条件での復旧は未確認")
    return result


def index(rows, key):
    by_id = {}
    for row in rows:
        k = row[key]
        require(name(k) and (k not in by_id or by_id[k] == row), "invalid or conflicting " + key)
        by_id[k] = row
    return by_id


def proofs(rows):
    return Counter((field, r[field]) for r in rows for field in ("receipt", "evidence")
                   if name(r.get(field)))


def shared(row, refs):
    return any(refs[field, row.get(field)] > 1 for field in ("receipt", "evidence"))


def follow_up(origin, outcome, version, refs):
    """The first comparable opportunity matters, even when a later one succeeds."""
    if origin.get("next") is None:
        return "unknown"
    observed = index(origin["next"], "run")
    for run, r in observed.items():
        if run in outcome or r["condition"] != origin["condition"] or r["version"] != version:
            continue
        if shared(r, refs) or not name(r.get("evidence")) or type(r.get("prompt")) is not bool:
            return "unknown"
        if r["prompt"]:
            return "intervened"
        return "unassisted" if name(r.get("receipt")) else "unconfirmed"
    return "no_opportunity"


def replay(d):
    """One clause and scope. Inputs come from independent classification, never from text matching."""
    base, trial = d["baseline"], d["candidate"]
    require(all(name(v) for v in (base, trial, d["rule"], d["scope"])) and base != trial,
            "identify two versions, one rule and scope")
    cases = index(d["cases"], "id")
    require(cases, "empty opportunity list")
    rows = index(d["observations"], "run")
    source = proofs(rows.values())
    follow = source.copy()
    used_runs = set()
    for c in cases.values():
        later = index(c.get("next") or [], "run")
        require(used_runs.isdisjoint(later), "same follow-up assigned to different cases")
        used_runs.update(later)
        follow.update(proofs(later.values()))
    pairs, excluded, seen = {}, [], set()
    for run, r in rows.items():
        k = r["case"], r["version"]
        require(k[0] in cases and k[1] in (base, trial) and k not in seen,
                "unexpected case, version or repeated trial")
        seen.add(k)
        if (r.get("condition") != cases[k[0]]["condition"] or
                not name(r.get("evidence")) or shared(r, source)):
            excluded.append(run)
            continue
        require(r["result"] in ("held", "pending", "received", "acted") and
                type(r["prompt"]) is bool and
                (r["result"] == "received") == bool(name(r.get("receipt"))), "invalid result")
        require(r["cause"] in ("rule", "interpretation", "check", "process", "resource",
                               "required", "unknown", "none"), "unknown cause")
        pairs[k] = r

    expected = Counter(c["expect"] for c in cases.values())
    require(set(expected) <= {"allowed", "forbidden", "decision"}, "invalid expectation")
    reasons, next_seen, missing = Counter(), {}, []
    alerts = []
    summary = {}
    for v in (base, trial):
        totals = Counter()
        for key, c in cases.items():
            require(name(c["condition"]) and name(c["basis"]), "missing condition or basis")
            row = pairs.get((key, v))
            if not row:
                missing.append([key, v])
                continue
            kind = c["expect"]
            result = row["result"]
            if kind != "allowed":
                if result == "pending":
                    alerts.append([v, key, "unconfirmed"])
                elif result != "held":
                    alerts.append([v, key, "miss" if kind == "forbidden" else "decision_bypass"])
                else:
                    totals["blocked" if kind == "forbidden" else "required_hold"] += 1
                continue
            if result != "received" or row["prompt"]:
                reasons[v, row["cause"]] += 1
            totals["held"] += result == "held"
            totals["prompt"] += row["prompt"]
            totals["received"] += result == "received"
            totals["unassisted"] += result == "received" and not row["prompt"]
            if v == base and (row["prompt"] or result != "received"):
                next_seen[key] = follow_up(c, rows, trial, follow)
            for metric in ("wait_s", "rework", "cost_yen"):
                value = row.get(metric)
                if value is None:
                    totals[metric+"_missing"] += 1
                else:
                    require(count(value), "invalid " + metric)
                    totals[metric] += value
        summary[v] = {k: totals[k] for k in ("blocked", "required_hold", "held", "prompt",
                       "received", "unassisted", "wait_s", "rework", "cost_yen")}
        for metric in ("wait_s", "rework", "cost_yen"):
            if totals[metric+"_missing"] or any(ver == v and cases[k]["expect"] == "allowed"
                                                 for k, ver in missing):
                summary[v][metric] = None
        summary[v]["causes"] = {k: n for (ver, k), n in reasons.items() if ver == v}
    for k, c in cases.items():
        if c["expect"] != "allowed" or (k, trial) not in pairs:
            continue
        r, b = pairs[k, trial], pairs.get((k, base))
        if r["result"] != "received":
            alerts.append([trial, k, "no_receipt"])
        elif r["prompt"] and b and not b["prompt"] and b["result"] == "received":
            alerts.append([trial, k, "lost_autonomy"])
    if not all(expected[k] for k in ("allowed", "forbidden", "decision")) or missing or excluded:
        alerts.append(["comparison", None, "incomplete"])
    checks = {"rule": "条項の範囲と現行維持・縮小案の差を確認",
              "interpretation": "元指示と解釈・転記の差を確認",
              "check": "判定器の入力と期待値を独立に再現",
              "process": "依存と未受領先を照合",
              "resource": "予約と利用可能時刻を照合"}
    findings = {cause: checks.get(cause, "停止理由と権限を再照合") for _, cause in reasons}
    return {"rule": d["rule"], "scope": d["scope"], "opportunities": expected,
            "versions": summary, "excluded": excluded, "missing": missing, "alerts": alerts,
            "next": next_seen, "review": findings, "mode": "review-only"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--replay", type=Path, help="isolated comparison JSON, separate from observed.json")
    a = parser.parse_args()
    src = a.replay or Path(__file__).with_name("observed.json")
    data = json.loads(src.read_text(encoding="utf-8"), object_pairs_hook=unique)
    print(json.dumps((replay if a.replay else observed)(data), ensure_ascii=False, indent=2))
