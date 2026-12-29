"""Summarize recorded results only. No credentials, API clients, routing or permission effects.

providers.json beside this module is a synthetic example, not the usage or quality of any provider.
"""
from argparse import ArgumentParser
from collections import Counter, defaultdict
import json
from math import isfinite
from pathlib import Path
import re


def history(path=Path(__file__).with_name("providers.json")):
    facts = json.loads(path.read_text(encoding="utf-8"))
    grouped = facts["ag_trial"]
    paired = facts["paired"]
    if len({v["source"] for v in paired}) != len(paired):
        raise ValueError("duplicate maintenance entry")
    labels = grouped["labels"]
    calls = sum(x["calls"] for x in labels.values())
    tokens = sum(x["tokens"] for x in labels.values())
    if tokens != grouped["input"] + grouped["output"] or calls != grouped["partial_reviewed"] + grouped["unapproved"]:
        raise ValueError("inconsistent consumption totals")
    later = facts["ag_resume"]
    resumed = sum(later[k] for k in ("Hydrogen", "Neon", "Carbon"))
    if not resumed == later["conversations"] + later["continuations"] == later["accepted"] + later["partial"]:
        raise ValueError("inconsistent resumed counts")
    visual = facts["visual"]
    screen = facts["subscription"]
    return {
        "maintenance": {"items": len(paired), "sol_finding_fixed": sum(x["sol_finding_fixed"] for x in paired),
                        "rechecked": sum(x["final_recheck_pass"] for x in paired)},
        "handoff_aligned": {p: sum(x[p]["aligned"] for x in facts["handoff"]) for p in ("codex", "claude", "ag")},
        "handoff_rounds": len(facts["handoff"]),
        "child_operations_passed": {p: sum(row.values()) for p, row in facts["child_verification"]["parent"].items()},
        "ag_calls": calls, "ag_tokens": tokens, "ag_resumed_calls": resumed,
        "ag_mixed_work_per_call": {
            name: {"tokens": round(x["tokens"] / x["calls"], 2),
                   "seconds": round(x["seconds"] / x["calls"], 3)} for name, x in labels.items()},
        "visual": {"same_score": sum(a == b for a,b in zip(visual["helium"], visual["neon"], strict=True)),
                   "total": len(visual["helium"]), "received": visual["received"], "planned": visual["planned"]},
        "unmatched_scope_gap_pp": round(screen["account_used_pct"] - screen["project_estimate_pct"], 4)
    }


# A host-projected feed, one scope per invocation. Do not read prompts, filenames or raw tool responses.
DIMENSIONS = ("unit", "stage", "case", "revision", "owner", "caller", "caller_model",
              "provider", "requested_model", "actual_model")
METRICS = ("call_tokens", "seconds", "prompt_chars", "files", "files_bytes", "rereads", "redos")
FIELDS = {*DIMENSIONS, *METRICS, "call_id", "parent_run", "rating", "matched"}
TAG = re.compile(r"[a-zA-Z0-9._-]{1,100}")


def _tag(x):
    if not isinstance(x, str) or not TAG.fullmatch(x):
        raise ValueError("non-opaque identifier")
    return x


def calls_report(rows):
    """Use call deltas only. Unknown values reduce coverage, never become zero-use or a pass."""
    groups, seen = defaultdict(list), {}
    unit = None
    for r in rows:
        if not isinstance(r, dict) or r.keys() - FIELDS:
            raise ValueError("use projected events only")
        current = r.get("unit", "call")
        if current not in ("call", "turn") or (unit is not None and unit != current):
            raise ValueError("separate calls from turns to avoid double counting")
        unit = current
        key = _tag(r.get("call_id"))
        if key == "unknown":
            raise ValueError("call_id missing")
        for field in DIMENSIONS + ("parent_run",):
            if r.get(field) is not None:
                _tag(r[field])
        for field in ("provider", "stage"):
            _tag(r.get(field))
        for field in METRICS:
            v = r.get(field)
            if v is None:
                continue
            if not (type(v) is int or (field == "seconds" and type(v) is float and isfinite(v))) or v < 0:
                raise ValueError("invalid measurement")
        if r.get("rating") not in (None, "hit", "half", "miss", "unrated"):
            raise ValueError("unknown adoption value")
        if r.get("matched") is not None and type(r["matched"]) is not bool:
            raise ValueError("invalid external check")
        if key in seen:
            if seen[key] != r:
                raise ValueError("inconsistent duplicate")
            continue
        seen[key] = r
        # A model requested from a CLI is never evidence of the model selected by the provider.
        dims = {k: r.get(k) or "unknown" for k in DIMENSIONS}
        dims["unit"] = unit
        if r.get("parent_run") in (None, "unknown") or dims["caller"] == "unknown":
            dims["caller"] = dims["caller_model"] = "unknown"
        groups[tuple(dims.values())].append(r)
    result = []
    for group, items in sorted(groups.items()):
        measures = {}
        for name in METRICS:
            values = [x[name] for x in items if x.get(name) is not None]
            measures[name] = {"measured": len(values), "known_sum": sum(values) if values else None}
        checks = [x["matched"] for x in items if x.get("matched") is not None]
        adoption = Counter(x.get("rating") or "unrated" for x in items)
        by_rating = {}
        for state in sorted(adoption):
            values = [r["call_tokens"] for r in items if (r.get("rating") or "unrated") == state
                      and r.get("call_tokens") is not None]
            by_rating[state] = dict(calls=adoption[state], measured=len(values),
                                    known_tokens=sum(values) if values else None)
        result.append(dict(zip(DIMENSIONS, group), calls=len(items), adoption=by_rating, measured=measures,
                           checked=len(checks), matched=sum(checks) if checks else None))
    return result


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--events", type=Path, help="local JSON list of anonymized per-call deltas, one scope only")
    opts = parser.parse_args()
    result = calls_report(json.loads(opts.events.read_text(encoding="utf-8"))) if opts.events else history()
    print(json.dumps(result, indent=2))
