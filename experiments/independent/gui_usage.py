"""Read-only reconciliation of bounded GUI replies. Never infer a subscription charge."""
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from gui_delivery import digest
from allowance import count


_CLAUDE = ("input_tokens", "output_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
_GEMINI = ("input_tokens", "output_tokens", "cache_read_tokens")


def _counts(data, fields):
    if isinstance(data, dict) and all(count(data.get(k)) for k in fields):
        return {k: data[k] for k in fields}
    return None


def reconcile_usage(model, reported, observed):
    """Use both the saved reply and its independently reopened transcript turn."""
    if not isinstance(model, str):
        return None
    if model.startswith("claude-"):
        first, second = _counts(reported, _CLAUDE), _counts(observed, _CLAUDE)
        return second if second and first == second else None
    if model.startswith("gemini-"):
        # Native AG events report the transcript fields directly. ACP reports a
        # total instead. Never fill holes in one format from the other.
        acp = ("inputTokens", "outputTokens", "totalTokens")
        second = _counts(observed, _GEMINI)
        if not isinstance(reported, dict) or not second:
            return None
        if any(k in reported for k in _GEMINI):
            if _counts(reported, _GEMINI) != second:
                return None
            if not any(k in reported for k in acp):
                return second
        first = _counts(reported, acp)
        if (first and second and first["inputTokens"] == second["input_tokens"]
                and first["outputTokens"] == second["output_tokens"]
                and first["totalTokens"] == sum(second.values())):
            return second
    return None


def audit(path, scope, lookup):
    """One project snapshot. lookup returns a private artifact by its response digest.

    Work windows are compared individually, never summed across overlapping pools.
    No recorded response means *unknown* token use, including for failed invitations.
    """
    with closing(sqlite3.connect(Path(path).resolve(strict=True).as_uri() + "?mode=ro",
                                 uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        deliveries = db.execute("""SELECT * FROM gui_delivery WHERE scope=?
            ORDER BY operation,generation,issued""", (scope,)).fetchall()
        jobs = db.execute("SELECT * FROM gui_jobs WHERE scope=?", (scope,)).fetchall()
        windows = {row["booking"]: db.execute("""SELECT k,estimate,actual,settled
            FROM portions WHERE op=?""", (row["booking"],)).fetchall() for row in jobs}
    counts = Counter()
    details = {}
    for row in jobs:
        job = json.loads(row["data"])
        key = (row["operation"], row["generation"])
        if key != (job["operation"], job["generation"]) or job["booking"] != row["booking"]:
            raise ValueError("job does not match its booking")
        details[key] = dict(windows=[], transfers=[], phase=job["phase"])
    duplicate = Counter(d["response"] for d in deliveries if d["response"])
    for row in deliveries:
        key = row["operation"], row["generation"]
        if key not in details:
            raise ValueError("orphan delivery")
        item = dict(purpose=row["purpose"], recipient=None, courier=None)
        details[key]["transfers"].append(item)
        counts["attempts"] += 1
        proof = row["response"]
        if not proof or row["answered"] is None:
            counts["unanswered"] += 1
            continue
        record = lookup(proof)
        if (duplicate[proof] != 1 or not isinstance(record, dict) or not row["model"]
                or record.get("model") != row["model"]
                or not isinstance(record.get("text"), str) or digest(record["text"]) != proof
                or record["text"].split("\n")[0].strip() != "UH-" + row["challenge"]):
            counts["unverified"] += 1
            continue
        counts["verified_replies"] += 1
        item["recipient"] = reconcile_usage(row["model"], record.get("usage"), record.get("observed"))
        counts["recipient_matched" if item["recipient"] else "recipient_unknown"] += 1
        if row["model"].startswith("claude-"):
            item["courier"] = _counts(record.get("courier"), _CLAUDE)
            counts["courier_reported" if item["courier"] else "courier_unknown"] += 1
    for row in jobs:
        key = row["operation"], row["generation"]
        result = details[key]
        work = [item for item in result["transfers"] if item["purpose"] == "task"]
        counts["work_attempts"] += len(work)
        if not windows[row["booking"]]:
            counts["missing_booking"] += 1
        for part in windows[row["booking"]]:
            unit = json.loads(part["k"])[-1]
            actual = part["actual"] if part["settled"] is not None else None
            matched = None
            if unit in ("work-replies", "review-replies") and count(actual) and count(part["estimate"]):
                if len(work) == 1 and work[0]["recipient"] and result["phase"] in ("stopped", "received"):
                    matched = actual == 1
                elif not work and result["phase"] in ("transferred", "expired"):
                    matched = actual == 0
                if actual > part["estimate"]:
                    counts["above_reservation"] += 1
            counts[{None: "window_unverified", True: "window_matched", False: "window_mismatch"}[matched]] += 1
            result["windows"].append(dict(unit=unit, reserved=part["estimate"], actual=actual, matched=matched))
    return dict(counts), details
