"""Read-only projection of T3 Code v0.1.17 ServerProviderUsageLimits.

Source: pingdotgg/t3code revision 7d83e0cad934e53da313b1e4e410695d9706669d
packages/contracts/src/providerUsageLimits.ts. A trusted host binds account,
window ID and period, checks freshness and decides whether a route is allowed.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_CEILING
import re


def _name(value):
    return isinstance(value, str) and bool(value) and value == value.strip()


def _milliseconds(value):
    if not isinstance(value, str) or "T" not in value:
        raise ValueError("missing timestamp")
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("invalid timestamp") from None
    if dt.tzinfo is None:
        raise ValueError("missing UTC offset")
    delta = dt - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return delta // timedelta(milliseconds=1)


def _matches(window, key, target):
    if key not in window:
        return True
    values = window[key]
    if not isinstance(values, list) or not all(map(_name, values)):
        raise ValueError("invalid scope")
    return target in values


def _remaining(used):
    if type(used) not in (int, float) or not 0 <= used <= 100:
        raise ValueError("invalid usage percentage")
    # Round the consumption up, so rounding cannot create spendable capacity.
    consumed = (Decimal(str(used)) * 100).to_integral_value(rounding=ROUND_CEILING)
    return 10000 - int(consumed)


def read_limits(payload, model, provider):
    """Read a full decoded snapshot. Sparse updates have no observation time.

    Only window IDs are exported as identifiers. No reset credits are redeemed.
    A missing zero-spend flag conveys no permission to bill.
    """
    if not isinstance(payload, dict) or not _name(model) or not _name(provider):
        raise ValueError("invalid snapshot or route")
    checked = _milliseconds(payload.get("checkedAt"))
    windows = payload.get("windows")
    cap = payload.get("zeroSpendCap", False)
    if not isinstance(windows, list) or type(cap) is not bool:
        raise ValueError("invalid usage snapshot")
    result = dict(checked_ms=checked, status="missing", zero_spend_cap=cap, windows=[])
    if "needsUsageAccess" in payload:
        if payload["needsUsageAccess"] is not True:
            raise ValueError("invalid access indicator")
        return dict(result, status="needsUsageAccess")
    if "unavailable" in payload:
        reason = payload["unavailable"]
        if not isinstance(reason, dict) or reason.get("reason") not in ("unsupported", "probeFailed"):
            raise ValueError("invalid unavailability indicator")
        # T3 may display the previous bars after a failed probe.
        return dict(result, status=reason["reason"])

    seen = set()
    for window in windows:
        if not isinstance(window, dict):
            raise ValueError("invalid window")
        key, kind = window.get("id"), window.get("kind")
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]+", key) or key in seen:
            raise ValueError("invalid or repeated window ID")
        seen.add(key)
        if not _matches(window, "modelIds", model) or not _matches(window, "providerIds", provider):
            continue
        if kind not in ("session", "weekly", "monthly", "other"):
            raise ValueError("invalid window kind")
        reset = _milliseconds(window["resetsAt"]) if "resetsAt" in window else None
        result["windows"].append(dict(id=key, kind=kind, remaining_bp=_remaining(window.get("usedPercent")),
                                      reset_ms=reset))
    if result["windows"]:
        result["status"] = "ok"
    return result


def window_reading(snapshot, window_id, window, fresh_until):
    """Host supplies the trusted account mapping and freshness bound, not the UI or the model."""
    from allowance import Reading
    if window.unit != "bp":
        raise ValueError("usage percentage is not an absolute count")
    checked = snapshot["checked_ms"]
    if not window.start <= checked < fresh_until <= window.end:
        raise ValueError("wrong period")
    found = [r for r in snapshot["windows"] if r["id"] == window_id]
    if snapshot["status"] != "ok" or not found:
        return Reading(checked, fresh_until, None)
    row, = found
    if (row["kind"], row["reset_ms"]) != (window.kind, window.end):
        raise ValueError("unconfirmed interval")
    return Reading(checked, fresh_until, row["remaining_bp"])
