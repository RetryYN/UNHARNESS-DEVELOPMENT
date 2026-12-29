"""Reference measurements from isolated, unfixed rx60 SQLite receivers."""

from itertools import combinations

from rx60 import observe


FACTORS = (
    "intake", "restart", "charge", "notify", "display",
    "late", "failover", "shared", "leak", "waiting",
)
FIELDS = {
    "requests", "attempts", "released", "billed", "delivered",
    "signals", "final", "stale", "routes", "pending",
}


def capture(limit=5):
    """Measure each subset twice. Each observe call creates its own disk database."""
    if not 0 <= limit <= len(FACTORS):
        raise ValueError("limit must be between 0 and the number of factors")
    data = {}
    for size in range(limit + 1):
        for factors in combinations(FACTORS, size):
            case_id = f"R{len(data):04d}"
            row = observe(case_id, (list(factors), 0), False)
            replay = observe(case_id, (list(factors), 1), False)
            if row != replay:
                raise ValueError(f"receiver variants disagree for {case_id}")
            if row.pop("id", None) != case_id or row.keys() != FIELDS:
                raise ValueError(f"unexpected receiver record for {case_id}")
            data[factors] = row
    return data


def effects(data, c):
    """Compare each single removal, retaining factors with no observable effect."""
    current = data[c]
    changes = {}
    for index, factor in enumerate(c):
        without = data[c[:index] + c[index + 1:]]
        changes[factor] = sorted(k for k in current if current[k] != without[k])
    return changes
