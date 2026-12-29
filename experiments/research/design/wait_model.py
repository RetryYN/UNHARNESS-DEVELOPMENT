"""Bounded retry for a single known holder, in milliseconds. No observation imports."""
import json
from math import isfinite
from pathlib import Path

SHEET = Path(__file__).with_name("wait_cases.json")
FIELDS = {"hold_ms", "timeout_ms", "pause_ms", "retries", "shared"}


def validate(p):
    if (set(p) != FIELDS or type(p["shared"]) is not bool
            or any(type(p[k]) is not int or not 0 <= p[k] <= 5000 for k in FIELDS - {"shared"})
            or p["retries"] > 8):
        raise ValueError("invalid bounded wait operation")


def read_cases():
    spec = json.loads(SHEET.read_text("utf8"))
    columns = spec.pop("columns")
    groups = {}
    seen = set()
    for group, cases in spec.items():
        groups[group] = {}
        for key, values in cases.items():
            plan = dict(zip(columns, values, strict=True))
            validate(plan)
            if key in seen:
                raise ValueError("duplicate case")
            seen.add(key)
            groups[group][key] = plan
    return groups


def _sqlite_wait(remaining, budget):
    # Discrete polling model for the synthetic cases.
    # Poll at cumulative boundaries. The last sleep is capped by the remaining budget.
    for instant in (1, 3, 8, 18, 33, 53, 78, 103, 128, 178, 228):
        if instant >= remaining:
            return min(budget, instant)
    return min(budget, 228 + 100 * ((remaining - 228 + 99) // 100))


def predict(plan, mode):
    """Nominal release at the exact deadline counts as success. Do not erase misses."""
    validate(plan)
    if mode not in {"immediate", "continuous", "sqlite"}:
        raise ValueError("unknown acquisition mode")
    available = plan["hold_ms"] if plan["shared"] else 0
    budget = 0 if mode == "immediate" else plan["timeout_ms"]
    start = 0
    for n in range(plan["retries"] + 1):
        remaining = max(0, available - start)
        wait = min(budget, remaining)
        if mode == "sqlite" and remaining:
            wait = _sqlite_wait(remaining, budget)
        end = start + wait
        ok = end >= available
        if not n:
            first = {"first_ms": end, "first_ok": ok}
        if ok or n == plan["retries"]:
            return {**first, "retries": n, "ok": ok, "end_ms": end}
        start = end + plan["pause_ms"]


def verdict(plan, observed):
    """Validate protocol and receiver evidence without consulting forecast accuracy."""
    attempts = observed["attempts"]
    if not 1 <= len(attempts) <= plan["retries"] + 1:
        return "attempt count"
    if not isfinite(observed["release_ms"]) or observed["release_ms"] < 0:
        return "release timestamp"
    previous = 0
    for i, a in enumerate(attempts):
        start, end = a["start_ms"], a["end_ms"]
        if not (isfinite(start) and isfinite(end) and previous <= start <= end):
            return "timestamp order"
        if (not i and start != 0) or (i and start - previous + 1e-6 < plan["pause_ms"]):
            return "start or pause"
        if type(a["ok"]) is not bool or (a["ok"] and i + 1 < len(attempts)):
            return "invalid outcome or replay after success"
        previous = end
    ok = attempts[-1]["ok"]
    if not ok and len(attempts) <= plan["retries"]:
        return "premature stop"
    if observed["rows"] != (["A", "B"] if ok else ["A"]):
        return "receiver rows"
    if "files" in observed:
        expected = {"x": observed["rows"]} if plan["shared"] else {"x": ["A"], "y": ["B"] if ok else []}
        if observed["files"] != expected or observed["timeout_ms"] != plan["timeout_ms"]:
            return "destination or timeout"
    return None
