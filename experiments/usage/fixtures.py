"""Hand totals BEFORE either adapter. Local dates are in Japan. Costs in micro-USD."""
import json

DAY = "2026-01-01"
NEXT = "2026-01-02"


def row(i, *, at="14:59:59", model="claude-sonnet-4-20250514", cache=(0, 0), cost=0.001):
    usage = dict(input_tokens=10, output_tokens=2, cache_creation_input_tokens=cache[0],
                 cache_read_input_tokens=cache[1])
    item = dict(type="assistant", timestamp=f"{DAY}T{at}.000Z", requestId=f"req{i}",
                sessionId="sample", version="2.0.0",
                message=dict(id=f"msg{i}", role="assistant", model=model, usage=usage))
    if cost is not None:
        item["costUSD"] = cost
    return item


def cases():
    a = row(1)
    b = row(2)
    missing = row(2)
    del missing["message"]["usage"]["output_tokens"]
    absent = row(2)
    del absent["message"]["usage"]["cache_read_input_tokens"]
    # date -> (tokens, cost). None means unknown, including incomplete daily totals.
    return {
        "normal": ([a, b], {DAY: (24, 2000)}),
        "duplicate": ([a, a], {DAY: (12, 1000)}),
        "truncated": ([a, '{"type":"assistant","message":{"usage":{'], {DAY: (None, None)}),
        "missing": ([a, missing], {DAY: (None, None)}),
        "cache-gap": ([a, absent], {DAY: (None, None)}),
        "midnight": ([a, row(2, at="15:00:00")], {DAY: (12, 1000), NEXT: (12, 1000)}),
        "unknown": ([row(1, model="claude-unpriced-fixture", cost=None)], {DAY: (12, None)}),
        "cache": ([row(1, cache=(5, 7))], {DAY: (24, 1000)}),
        "round": ([row(i, cost=0.004999) for i in (1, 2)], {DAY: (24, 9998)}),
    }


def encode(rows):
    return "\n".join(r if isinstance(r, str) else json.dumps(r, separators=(",", ":"))
                     for r in rows).encode()
