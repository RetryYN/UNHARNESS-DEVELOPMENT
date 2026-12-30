"""Project approved, read-only quota responses. No credential, account ID or credit data is retained."""
from dataclasses import replace
from decimal import Decimal, ROUND_FLOOR

from allowance import count
from t3_limits import _milliseconds, _name, _remaining, window_reading


def _snapshot(checked, rows, blocked=False):
    if not count(checked) or len({r["id"] for r in rows}) != len(rows):
        raise ValueError("invalid observation or duplicate window")
    return dict(checked_ms=checked, windows=rows, status="ok" if rows else "missing", blocked=blocked)


def _row(name, minutes, remaining, end):
    if not count(minutes) or minutes == 0 or (end is not None and not count(end)):
        raise ValueError("invalid period")
    return dict(id=name, kind={300: "session", 10080: "weekly"}.get(minutes, "other"),
                duration_ms=minutes * 60000, remaining_bp=remaining, reset_ms=end)


def read_codex(result, limit, checked):
    """Use only the selected bucket from account/rateLimits/read, never add the legacy view."""
    if not _name(limit) or not isinstance(result, dict):
        raise ValueError("invalid Codex response")
    # This flag applies to the account, even if the selected bucket is missing.
    allowed = result.get("ordinaryUsageAllowed")
    invalid_flag = allowed is not None and type(allowed) is not bool
    try:
        snapshot = _codex_bucket(result, limit, checked, allowed)
    except ValueError:
        if invalid_flag:
            raise ValueError("invalid availability") from None
        if allowed is not False:
            raise
        # A malformed quota cannot invalidate an explicit account denial.
        return _snapshot(checked, [], blocked=True)
    if invalid_flag and not snapshot["blocked"]:
        raise ValueError("invalid availability")
    return snapshot


def _codex_bucket(result, limit, checked, allowed):
    by_limit = result.get("rateLimitsByLimitId")
    if by_limit is None:
        item = result.get("rateLimits")
    elif isinstance(by_limit, dict):
        item = by_limit.get(limit)
    else:
        raise ValueError("invalid limits")
    if not isinstance(item, dict) or item.get("limitId") != limit:
        return _snapshot(checked, [], allowed is False)
    reached = item.get("rateLimitReachedType")
    if reached is not None and not _name(reached):
        raise ValueError("invalid availability")
    try:
        rows = _codex_windows(item)
    except ValueError:
        if reached is None:
            raise
        return _snapshot(checked, [], blocked=True)
    return _snapshot(checked, rows, allowed is False or reached is not None)


def _codex_windows(item):
    rows = []
    for label in ("primary", "secondary"):
        window = item.get(label)
        if window is None:
            continue
        if not isinstance(window, dict):
            raise ValueError("invalid quota window")
        end = window.get("resetsAt")
        if end is not None and not count(end):
            raise ValueError("invalid reset")
        rows.append(_row(label, window.get("windowDurationMins"), _remaining(window.get("usedPercent")),
                         None if end is None else end * 1000))
    return rows


def read_ag(result, group, checked):
    """The host selects an observed group by name. Never combine groups or infer a model family."""
    if not isinstance(result, dict) or not _name(group):
        raise ValueError("invalid AG response")
    command = result.get("command")
    if (result.get("status") != "SUCCESS" or not isinstance(command, dict) or command.get("name") != "usage"
            or not isinstance(command.get("data"), dict)):
        raise ValueError("expected AG usage response")
    items = command["data"].get("groups")
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise ValueError("invalid groups")
    found = [g for g in items if g.get("name") == group]
    if not found:
        return _snapshot(checked, [])
    if len(found) != 1 or not isinstance(found[0].get("buckets"), list):
        raise ValueError("ambiguous group")
    rows = []
    for b in found[0]["buckets"]:
        if not isinstance(b, dict) or b.get("window") not in ("5h", "weekly"):
            raise ValueError("unknown quota window")
        value, end = b.get("remaining_fraction"), b.get("reset_time")
        if type(value) not in (int, float) or not 0 <= value <= 1:
            raise ValueError("invalid remaining fraction")
        bp = (Decimal(str(value)) * 10000).to_integral_value(rounding=ROUND_FLOOR)
        rows.append(_row(b["window"], 300 if b["window"] == "5h" else 10080,
                         int(bp), None if end is None else _milliseconds(end)))
    return _snapshot(checked, rows)


def reading(snapshot, label, window, fresh_until):
    """The trusted caller binds the account, group, projects, interval and permitted freshness."""
    if snapshot["blocked"] is True:
        for row in snapshot["windows"]:
            if row["id"] == label and (row["kind"], row["reset_ms"], row["duration_ms"]) != (
                    window.kind, window.end, window.end - window.start):
                snapshot = _snapshot(snapshot["checked_ms"], [], blocked=True)
                break
    value = window_reading(snapshot, label, window, fresh_until)
    if value.remaining is not None:
        row, = [r for r in snapshot["windows"] if r["id"] == label]
        if row["duration_ms"] != window.end - window.start:
            raise ValueError("wrong duration")
    return replace(value, blocked=snapshot["blocked"])
