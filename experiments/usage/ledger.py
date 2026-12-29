"""Adapter for synthetic reservations only. No production database or log reader."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "unharness"), str(ROOT / "experiments/independent")]
from gui_usage import reconcile_usage
from test_placement import TASK, WEEK, option, place, Ledger, Policy, Reading

JST = timezone(timedelta(hours=9))


def aggregate(data):
    ledger = Ledger(Path("synthetic.sqlite"))
    windows, costs = {}, {}
    bad, broken = set(), False
    for raw in data.splitlines():
        try:
            record = json.loads(raw, parse_float=Decimal)
        except json.JSONDecodeError:
            # No timestamp: any day may be incomplete. Read on to name them all.
            broken = True
            continue
        day = datetime.fromisoformat(record["timestamp"]).astimezone(JST).date().isoformat()
        message = record["message"]
        op = record["requestId"] + "/" + message["id"]
        task = replace(TASK, operation=op)
        if day not in windows:
            costs[day] = {}
            windows[day] = [replace(WEEK, kind=day, pool=u, unit=u) for u in ("tokens", "microUSD")]
            for w in windows[day]:
                ledger.configure(w, Policy(protect=True))
                ledger.observe(w, Reading(1, 650, 1000000))
        # Separate operations let a missing price leave a known token count intact.
        usage = message["usage"]
        counts = reconcile_usage(message["model"], usage, usage.copy())
        cost = record.get("costUSD")
        # NaN and Infinity arrive as float, other numbers as int or Decimal.
        cost = Fraction(cost) * 1000000 if counts and type(cost) in (int, Decimal) and cost >= 0 else None
        amounts = (sum(counts.values()) if counts else None, None if cost is None else int(cost))
        for w, n in zip(windows[day], amounts):
            unit_task = replace(task, operation=op + "/" + w.unit)
            route = option(w, 10000, task=unit_task)
            place(ledger, unit_task, [route], 10, reserve=True)
            if n is None:
                bad.add(w)
            else:
                ledger.settle(unit_task.key(), {w: n}, 11)
        # The ledger settles whole units. Keep the exact cost once per response for the daily total.
        if cost is not None and costs[day].setdefault(op, cost) != cost:
            raise ValueError("inconsistent settlement")
    return {day: [None if broken or tokens in bad else ledger.forecast(tokens, 1, 12)["observed"],
                  None if broken or money in bad else round(sum(costs[day].values()))]
            for day, (tokens, money) in windows.items()}


if __name__ == "__main__":
    print(json.dumps(aggregate(Path("synthetic/projects/demo/sample.jsonl").read_bytes())))
